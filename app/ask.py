"""Ask your ledger: local Q&A over imported data only.

Deterministic query layer first — common money questions are parsed
and answered from journal entries, budgets and goals with exact
figures. Optionally, if OLLAMA_HOST is configured, a local Ollama
model (default qwen3.5:4b, known slow) may rephrase the deterministic
answer; it receives only the aggregated figures, never raw entries,
and any timeout/failure falls back to the deterministic answer.
No cloud AI. No data leaves the machine.
"""
import json
import os
import re
import urllib.request
from datetime import date

from sqlalchemy.orm import Session

from . import analytics, planning
from .ledger import balance_cents
from .models import Account, AccountType, Budget, Goal, JournalEntry

MONTH_NAMES = {name: i + 1 for i, name in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}
MONTH_NAMES.update({name[:3]: num for name, num in list(MONTH_NAMES.items())})

BASIS = "Based on imported/local ledger data only — no cloud AI, nothing left this machine."


def money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


def _month_from_question(q: str, today: date) -> str | None:
    m = re.search(r"\b(20\d{2})-(0[1-9]|1[0-2])\b", q)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    if "last month" in q:
        y, mo = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
        return f"{y:04d}-{mo:02d}"
    if "this month" in q:
        return today.strftime("%Y-%m")
    for name, num in MONTH_NAMES.items():
        if re.search(rf"\b{name}\b", q):
            year_match = re.search(r"\b(20\d{2})\b", q)
            year = int(year_match.group(1)) if year_match else today.year
            # A named future month almost certainly means last year's data.
            if not year_match and num > today.month:
                year -= 1
            return f"{year:04d}-{num:02d}"
    return None


def _month_label(month: str) -> str:
    names = ["January", "February", "March", "April", "May", "June", "July",
             "August", "September", "October", "November", "December"]
    return f"{names[int(month[5:7]) - 1]} {month[:4]}"


def _cashflow_month(db: Session, month: str | None) -> dict | None:
    months = analytics.cashflow(db)["months"]
    if not months:
        return None
    if month:
        return next((m for m in months if m["month"] == month), None)
    return months[-1]  # most recent month with data


def _deterministic(db: Session, question: str, today: date) -> dict:
    q = question.lower().strip()
    summary = analytics.summary(db)
    entries = db.query(JournalEntry).count()
    month = _month_from_question(q, today)

    def reply(answer, figures, source_entries=None):
        return {"answer": answer, "figures": figures,
                "source_entries": entries if source_entries is None else source_entries}

    if entries == 0:
        return reply("The ledger is empty — import a CommBank CSV first, "
                     "then ask me about balances, spending, budgets or goals.",
                     {}, 0)

    # Goals -------------------------------------------------------------
    if re.search(r"goal|tuition|save|savings target", q) and \
            not re.search(r"savings rate", q):
        goals = [planning.goal_progress(db, g, today)
                 for g in db.query(Goal).order_by(Goal.id).all()]
        if not goals:
            return reply("No goals set yet. Add one in the Goals section "
                         "and I can track progress and per-fortnight needs.", {})
        parts, figures = [], {}
        for g in goals:
            label = g["name"] + (" (example)" if g["is_example"] else "")
            part = (f"{label}: {money(g['saved_cents'])} of "
                    f"{money(g['target_cents'])} ({g['pct_bps'] / 100:.1f}%), "
                    f"{money(g['remaining_cents'])} to go")
            if g["required_per_fortnight_cents"] and not g["reached"]:
                part += (f", needs {money(g['required_per_fortnight_cents'])} "
                         f"per fortnight")
            if g["days_left"] is not None:
                part += f", {g['days_left']} days left"
            parts.append(part + ".")
            figures[g["name"]] = {"saved_cents": g["saved_cents"],
                                  "target_cents": g["target_cents"],
                                  "remaining_cents": g["remaining_cents"],
                                  "pct_bps": g["pct_bps"]}
        return reply(" ".join(parts), figures)

    # Budgets -----------------------------------------------------------
    if re.search(r"budget|over ?spend|overshoot|limit", q):
        budgets = [planning.budget_progress(db, b, today)
                   for b in db.query(Budget).order_by(Budget.month, Budget.category).all()]
        if month:
            budgets = [b for b in budgets if b["month"] == month]
        if not budgets:
            return reply("No budgets set for that period. Set one in the "
                         "Budgets section and I will measure actual spend "
                         "against it.", {})
        parts = [f"{b['category']} ({_month_label(b['month'])}): "
                 f"{money(b['actual_cents'])} of {money(b['limit_cents'])} "
                 f"({b['pct_bps'] / 100:.1f}%, {b['status']})"
                 + (f", {money(-b['remaining_cents'])} over"
                    if b["remaining_cents"] < 0 else
                    f", {money(b['remaining_cents'])} remaining")
                 for b in budgets]
        return reply("; ".join(parts) + ".",
                     {"budgets": [{k: b[k] for k in
                                   ("category", "month", "limit_cents",
                                    "actual_cents", "remaining_cents",
                                    "pct_bps", "status")} for b in budgets]},
                     sum(b["entry_count"] for b in budgets))

    # Largest -----------------------------------------------------------
    if re.search(r"largest|biggest|most expensive", q):
        top = summary["largest_transactions"][:3]
        parts = [f"{t['description']} — {money(t['amount_cents'])} on {t['date']}"
                 for t in top]
        return reply("Largest transactions: " + "; ".join(parts) + ".",
                     {"largest": top})

    # Category spending ---------------------------------------------------
    expense_accounts = (db.query(Account)
                        .filter_by(type=AccountType.expense).all())
    matched = next((a for a in expense_accounts
                    if a.name.lower() in q or
                    any(word in q for word in a.name.lower().split()
                        if len(word) > 3)), None)
    if matched and re.search(r"spend|spent|spending|cost|how much", q):
        use_month = month or (_cashflow_month(db, None) or {}).get("month")
        cents, count = planning.category_spend_cents(db, matched.name, use_month)
        return reply(f"You spent {money(cents)} on {matched.name} in "
                     f"{_month_label(use_month)} across {count} "
                     f"transaction{'s' if count != 1 else ''}.",
                     {"category": matched.name, "month": use_month,
                      "spent_cents": cents}, count)

    # Income --------------------------------------------------------------
    if re.search(r"income|earn|wages|salary|paid", q):
        bucket = _cashflow_month(db, month)
        if not bucket:
            return reply(f"No income recorded in {_month_label(month)}.",
                         {"month": month, "income_cents": 0}, 0)
        return reply(f"Income in {_month_label(bucket['month'])} was "
                     f"{money(bucket['income_cents'])} (net credits to "
                     f"revenue accounts).",
                     {"month": bucket["month"],
                      "income_cents": bucket["income_cents"]},
                     bucket["entry_count"])

    # Total spending --------------------------------------------------------
    if re.search(r"spend|spent|spending|expenses|outgoing", q):
        bucket = _cashflow_month(db, month)
        if not bucket:
            return reply(f"No spending recorded in {_month_label(month)}.",
                         {"month": month, "out_cents": 0}, 0)
        return reply(f"Total spending in {_month_label(bucket['month'])} was "
                     f"{money(bucket['out_cents'])} against income of "
                     f"{money(bucket['income_cents'])} — net "
                     f"{money(bucket['net_cents'])}.",
                     {"month": bucket["month"], "out_cents": bucket["out_cents"],
                      "income_cents": bucket["income_cents"],
                      "net_cents": bucket["net_cents"]},
                     bucket["entry_count"])

    # Forecast --------------------------------------------------------------
    if re.search(r"forecast|project|will i|on track|future", q):
        months = analytics.cashflow(db)["months"]
        recent = months[-3:]
        avg_net = (sum(m["net_cents"] for m in recent) // len(recent)
                   if recent else 0)
        projected = summary["net_position_cents"] + avg_net * 3
        return reply(f"Simple forecast: average monthly net over the last "
                     f"{len(recent)} month(s) with data is {money(avg_net)}. "
                     f"At that pace, net position in 3 months would be about "
                     f"{money(projected)} (from {money(summary['net_position_cents'])} now). "
                     f"This is a straight-line projection of imported data, "
                     f"not financial advice.",
                     {"avg_monthly_net_cents": avg_net,
                      "net_position_cents": summary["net_position_cents"],
                      "projected_3_months_cents": projected})

    # Savings rate ------------------------------------------------------------
    if re.search(r"savings rate|save rate", q):
        return reply(f"Savings rate is {summary['savings_rate_bps'] / 100:.1f}% "
                     f"(net {money(summary['net_cents'])} of income "
                     f"{money(summary['total_income_cents'])}).",
                     {"savings_rate_bps": summary["savings_rate_bps"]})

    # Balance -------------------------------------------------------------------
    if re.search(r"balance|how much (do i|have i)|net position|worth|money", q):
        assets = [(a.name, balance_cents(db, a)) for a in
                  db.query(Account).filter_by(type=AccountType.asset).all()]
        detail = ", ".join(f"{name} {money(c)}" for name, c in assets)
        return reply(f"Net position is {money(summary['net_position_cents'])}"
                     + (f" ({detail})" if detail else "") + ".",
                     {"net_position_cents": summary["net_position_cents"],
                      "asset_accounts": dict(assets)})

    # Fallback ---------------------------------------------------------------------
    return reply(
        f"I answer from your ledger data: balance/net position "
        f"({money(summary['net_position_cents'])}), income "
        f"({money(summary['total_income_cents'])} total), spending by "
        f"category or month, largest transactions, budget status, goal "
        f"progress and simple forecasts. Try: 'How much did I spend on "
        f"groceries last month?'",
        {"net_position_cents": summary["net_position_cents"],
         "total_income_cents": summary["total_income_cents"],
         "total_out_cents": summary["total_out_cents"]})


def _ollama_rephrase(answer: str, figures: dict) -> str | None:
    """Optional local-model rephrase. Aggregated figures only, short
    timeout, any failure returns None and the deterministic answer
    stands. qwen3.5:4b is slow — never block on it."""
    host = os.environ.get("OLLAMA_HOST")
    if not host:
        return None
    model = os.environ.get("OLLAMA_MODEL", "qwen3.5:4b")
    timeout = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "8"))
    prompt = ("Rephrase this personal-finance answer in one or two friendly "
              "sentences. Keep every figure exactly as given, add nothing.\n"
              f"Answer: {answer}\nFigures: {json.dumps(figures)}")
    try:
        req = urllib.request.Request(
            host.rstrip("/") + "/api/generate",
            data=json.dumps({"model": model, "prompt": prompt,
                             "stream": False}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = json.loads(resp.read()).get("response", "").strip()
        return text or None
    except Exception:
        return None


def ask(db: Session, question: str, today: date | None = None) -> dict:
    result = _deterministic(db, question, today or date.today())
    rephrased = _ollama_rephrase(result["answer"], result["figures"])
    return {"question": question,
            "answer": rephrased or result["answer"],
            "figures": result["figures"],
            "source_entries": result["source_entries"],
            "basis": BASIS,
            "engine": "ollama-local+deterministic" if rephrased else "deterministic-local",
            "ollama_used": bool(rephrased)}

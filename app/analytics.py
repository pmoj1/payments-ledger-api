"""Analytics derived from journal lines. Integer cents throughout.

Definitions (kept honest and accounting-shaped):
- income  = net credits to revenue accounts (credits - debits)
- out     = net debits to expense accounts (debits - credits)
- internal transfers = value moved between two asset accounts, or
  entries posted as kind="transfer". Moving money between your own
  accounts is neither income nor spending, so it is reported as its
  own series instead of inflating either side.
- net     = income - out
- savings rate = net / income (basis points), i.e. the share of
  income not consumed by expense postings. With no expense accounts
  in the data it is 100% — the dashboard says so rather than hiding it.

Entries are grouped by value_date (when the transaction happened),
falling back to the posting date for legacy rows.
"""
from collections import defaultdict
from datetime import date
from sqlalchemy.orm import Session
from .ledger import balance_cents
from .models import Account, AccountType, DEBIT_NORMAL, JournalEntry


def entry_date(entry: JournalEntry) -> date:
    if entry.value_date:
        return entry.value_date
    return entry.created_at.date() if entry.created_at else date.today()


def _accounts_by_id(db: Session) -> dict[int, Account]:
    return {a.id: a for a in db.query(Account).all()}


def _entries(db: Session) -> list[JournalEntry]:
    rows = db.query(JournalEntry).all()
    return sorted(rows, key=lambda e: (entry_date(e), e.id))


def _classify(entry: JournalEntry, accounts: dict[int, Account]) -> dict:
    """Split one entry into income / out / internal-transfer amounts."""
    income = out = 0
    asset_debits = asset_credits = 0
    for line in entry.lines:
        acct = accounts.get(line.account_id)
        if acct is None:
            continue
        if acct.type == AccountType.revenue:
            income += line.credit_cents - line.debit_cents
        elif acct.type == AccountType.expense:
            out += line.debit_cents - line.credit_cents
        elif acct.type == AccountType.asset:
            asset_debits += line.debit_cents
            asset_credits += line.credit_cents
    # Internal transfer: assets on both sides and no revenue/expense leg,
    # or explicitly posted as a transfer between same-type accounts.
    internal = 0
    if income == 0 and out == 0 and asset_debits and asset_credits:
        internal = min(asset_debits, asset_credits)
    elif entry.kind == "transfer" and income == 0 and out == 0:
        internal = sum(l.debit_cents for l in entry.lines)
    return {"income": income, "out": out, "internal": internal,
            "amount": sum(l.debit_cents for l in entry.lines)}


def cashflow(db: Session) -> dict:
    """Monthly income vs out, internal transfers, and net."""
    accounts = _accounts_by_id(db)
    months: dict[str, dict] = {}
    for entry in _entries(db):
        key = entry_date(entry).strftime("%Y-%m")
        bucket = months.setdefault(key, {
            "month": key, "income_cents": 0, "out_cents": 0,
            "internal_transfers_cents": 0, "total_debits_cents": 0,
            "total_credits_cents": 0, "entry_count": 0})
        parts = _classify(entry, accounts)
        bucket["income_cents"] += parts["income"]
        bucket["out_cents"] += parts["out"]
        bucket["internal_transfers_cents"] += parts["internal"]
        bucket["total_debits_cents"] += sum(l.debit_cents for l in entry.lines)
        bucket["total_credits_cents"] += sum(l.credit_cents for l in entry.lines)
        bucket["entry_count"] += 1
    series = []
    for key in sorted(months):
        bucket = months[key]
        bucket["net_cents"] = bucket["income_cents"] - bucket["out_cents"]
        series.append(bucket)
    return {"months": series,
            "definitions": {
                "income_cents": "net credits to revenue accounts",
                "out_cents": "net debits to expense accounts",
                "internal_transfers_cents": "value moved between own asset accounts (neither income nor spending)",
                "net_cents": "income - out"}}


def balance_history(db: Session, account_id: int | None = None) -> dict:
    """Running balance per account after each entry, in value-date order."""
    accounts = _accounts_by_id(db)
    running: dict[int, int] = defaultdict(int)
    series: dict[int, list[dict]] = defaultdict(list)
    for entry in _entries(db):
        touched = set()
        for line in entry.lines:
            acct = accounts.get(line.account_id)
            if acct is None:
                continue
            delta = (line.debit_cents - line.credit_cents
                     if acct.type in DEBIT_NORMAL
                     else line.credit_cents - line.debit_cents)
            running[acct.id] += delta
            touched.add(acct.id)
        for acct_id in touched:
            series[acct_id].append({
                "date": entry_date(entry).isoformat(),
                "entry_id": entry.id,
                "balance_cents": running[acct_id]})
    out = []
    for acct_id in sorted(accounts):
        if account_id is not None and acct_id != account_id:
            continue
        acct = accounts[acct_id]
        out.append({"account_id": acct.id, "name": acct.name,
                    "type": acct.type.value,
                    "current_balance_cents": balance_cents(db, acct),
                    "points": series.get(acct_id, [])})
    return {"accounts": out}


def summary(db: Session) -> dict:
    """Headline fintech numbers: income, out, savings rate, extremes."""
    accounts = _accounts_by_id(db)
    entries = _entries(db)
    total_income = total_out = total_internal = 0
    transfer_amounts: list[int] = []
    ranked = []
    for entry in entries:
        parts = _classify(entry, accounts)
        total_income += parts["income"]
        total_out += parts["out"]
        total_internal += parts["internal"]
        if parts["internal"]:
            transfer_amounts.append(parts["internal"])
        ranked.append({"entry_id": entry.id,
                       "date": entry_date(entry).isoformat(),
                       "description": entry.description,
                       "kind": entry.kind,
                       "amount_cents": parts["amount"]})
    net = total_income - total_out
    net_position = sum(balance_cents(db, a) for a in accounts.values()
                       if a.type == AccountType.asset)
    return {
        "total_income_cents": total_income,
        "total_out_cents": total_out,
        "net_cents": net,
        # Basis points keep the rate exact without float money.
        "savings_rate_bps": round(net * 10000 / total_income) if total_income else 0,
        "net_position_cents": net_position,
        "internal_transfers_cents": total_internal,
        "transaction_count": len(entries),
        "account_count": len(accounts),
        "average_transfer_cents": (sum(transfer_amounts) // len(transfer_amounts)
                                   if transfer_amounts else 0),
        "average_entry_cents": (sum(r["amount_cents"] for r in ranked) // len(ranked)
                                if ranked else 0),
        "largest_transactions": sorted(ranked, key=lambda r: -r["amount_cents"])[:5],
        "period": ({"from": entry_date(entries[0]).isoformat(),
                    "to": entry_date(entries[-1]).isoformat()} if entries else None),
    }

"""Budgets and goals, measured against journal entries.

Budget actuals come from expense-account lines grouped by value_date
month — the same source analytics uses, so a CSV import immediately
moves budget progress. Goal progress is manual savings plus an
optional linked account balance. Integer cents throughout.
"""
import calendar
import math
from datetime import date

from sqlalchemy.orm import Session

from .analytics import entry_date
from .ledger import balance_cents
from .models import Account, AccountType, Budget, Goal, JournalEntry


def category_spend_cents(db: Session, category: str, month: str) -> tuple[int, int]:
    """Net spend (debits - credits) on the named expense account in a
    YYYY-MM month. Returns (cents, entry_count)."""
    acct = (db.query(Account)
            .filter_by(name=category, type=AccountType.expense).first())
    if not acct:
        return 0, 0
    total, count = 0, 0
    for entry in db.query(JournalEntry).all():
        if entry_date(entry).strftime("%Y-%m") != month:
            continue
        delta = sum(l.debit_cents - l.credit_cents for l in entry.lines
                    if l.account_id == acct.id)
        if delta:
            total += delta
            count += 1
    return total, count


def budget_progress(db: Session, budget: Budget, today: date | None = None) -> dict:
    today = today or date.today()
    actual, count = category_spend_cents(db, budget.category, budget.month)
    limit = budget.limit_cents
    pct_bps = round(actual * 10000 / limit) if limit else 0
    status = ("overshoot" if actual > limit
              else "near" if pct_bps >= 8000 else "under")
    # Pace: only meaningful inside the budget month itself.
    pace = None
    if today.strftime("%Y-%m") == budget.month:
        days_in_month = calendar.monthrange(today.year, today.month)[1]
        elapsed_fraction = today.day / days_in_month
        projected = round(actual / elapsed_fraction) if elapsed_fraction else actual
        pace = {"day_of_month": today.day, "days_in_month": days_in_month,
                "expected_by_now_cents": round(limit * elapsed_fraction),
                "projected_month_end_cents": projected,
                "on_pace": projected <= limit}
    return {"id": budget.id, "category": budget.category, "month": budget.month,
            "limit_cents": limit, "actual_cents": actual,
            "remaining_cents": limit - actual, "pct_bps": pct_bps,
            "status": status, "entry_count": count, "pace": pace}


def goal_progress(db: Session, goal: Goal, today: date | None = None) -> dict:
    today = today or date.today()
    linked = 0
    if goal.account_id:
        acct = db.get(Account, goal.account_id)
        linked = balance_cents(db, acct) if acct else 0
    saved = goal.saved_cents + linked
    remaining = max(goal.target_cents - saved, 0)
    pct_bps = (round(saved * 10000 / goal.target_cents)
               if goal.target_cents else 0)
    per_fortnight = None
    days_left = None
    if goal.deadline:
        days_left = (goal.deadline - today).days
        if remaining == 0:
            per_fortnight = 0
        elif days_left <= 0:
            per_fortnight = remaining  # due now
        else:
            fortnights = max(math.ceil(days_left / 14), 1)
            per_fortnight = math.ceil(remaining / fortnights)
    return {"id": goal.id, "name": goal.name,
            "target_cents": goal.target_cents, "saved_cents": saved,
            "manual_saved_cents": goal.saved_cents,
            "linked_account_id": goal.account_id,
            "linked_balance_cents": linked,
            "remaining_cents": remaining, "pct_bps": pct_bps,
            "deadline": goal.deadline.isoformat() if goal.deadline else None,
            "days_left": days_left,
            "required_per_fortnight_cents": per_fortnight,
            "is_example": bool(goal.is_example),
            "reached": remaining == 0 and goal.target_cents > 0}

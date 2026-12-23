"""Double-entry core. Money is integer cents. Entries are immutable."""
from datetime import date
from sqlalchemy import func
from sqlalchemy.orm import Session
from .models import Account, AccountType, DEBIT_NORMAL, JournalEntry, JournalLine

class LedgerError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message

def account_totals(db: Session, account_id: int) -> tuple[int, int]:
    debits, credits = db.query(
        func.coalesce(func.sum(JournalLine.debit_cents), 0),
        func.coalesce(func.sum(JournalLine.credit_cents), 0),
    ).filter(JournalLine.account_id == account_id).one()
    return int(debits), int(credits)

def balance_cents(db: Session, account: Account) -> int:
    debits, credits = account_totals(db, account.id)
    return debits - credits if account.type in DEBIT_NORMAL else credits - debits

def post_entry(db: Session, description: str, kind: str,
               lines: list[tuple[int, int, int]], reversal_of_id=None,
               value_date: date | None = None) -> JournalEntry:
    """lines: (account_id, debit_cents, credit_cents). Enforces balance."""
    total_debits = sum(d for _, d, _ in lines)
    total_credits = sum(c for _, _, c in lines)
    if total_debits != total_credits:
        raise LedgerError(422, "unbalanced_entry",
            f"Debits ({total_debits}) must equal credits ({total_credits}).")
    if total_debits == 0:
        raise LedgerError(422, "empty_entry", "Entry total must be greater than zero.")
    for account_id, debit, credit in lines:
        if debit and credit:
            raise LedgerError(422, "ambiguous_line",
                "A line is either a debit or a credit, never both.")
        if not db.get(Account, account_id):
            raise LedgerError(404, "account_not_found", f"Account {account_id} not found.")
    entry = JournalEntry(description=description, kind=kind, reversal_of_id=reversal_of_id,
                         value_date=value_date or date.today())
    entry.lines = [JournalLine(account_id=a, debit_cents=d, credit_cents=c)
                   for a, d, c in lines]
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry

def get_or_create_system_account(db: Session, name: str, type_: AccountType) -> Account:
    acct = db.query(Account).filter_by(name=name).first()
    if not acct:
        acct = Account(name=name, type=type_)
        db.add(acct); db.commit(); db.refresh(acct)
    return acct

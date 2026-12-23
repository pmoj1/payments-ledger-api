"""Payments Ledger API — ECU Finance portfolio project.

Double-entry accounting + idempotent transfers. Synthetic data only;
not a real payments product and no real money moves.
"""
import hashlib, json
from pathlib import Path
from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session
from .database import Base, engine, get_db
from .ledger import LedgerError, account_totals, balance_cents, get_or_create_system_account, post_entry
from .models import Account, AccountType, IdempotencyKey, JournalEntry, JournalLine
from .schemas import (AccountCreate, AccountOut, BalanceOut, DepositCreate,
                      EntryOut, JournalEntryCreate, TransferCreate)

Base.metadata.create_all(bind=engine)
app = FastAPI(title="Payments Ledger API", version="1.0.0",
              description="Double-entry ledger with idempotent transfers. Portfolio project, synthetic data only.")

@app.exception_handler(LedgerError)
async def ledger_error_handler(request: Request, exc: LedgerError):
    return JSONResponse(status_code=exc.status,
                        content={"error": {"code": exc.code, "message": exc.message}})

@app.get("/health")
def health():
    return {"status": "ok"}

@app.get("/dashboard", include_in_schema=False)
def dashboard():
    """Read-only dashboard: one static HTML file, fetches the API below."""
    return FileResponse(Path(__file__).with_name("dashboard.html"),
                        media_type="text/html")

@app.post("/accounts", response_model=AccountOut, status_code=201)
def create_account(payload: AccountCreate, db: Session = Depends(get_db)):
    acct = Account(name=payload.name, type=payload.type, currency=payload.currency)
    db.add(acct); db.commit(); db.refresh(acct)
    return acct

@app.get("/accounts", response_model=list[AccountOut])
def list_accounts(db: Session = Depends(get_db)):
    return db.query(Account).order_by(Account.id).all()

def _get_account(db: Session, account_id: int) -> Account:
    acct = db.get(Account, account_id)
    if not acct:
        raise LedgerError(404, "account_not_found", f"Account {account_id} not found.")
    return acct

@app.get("/accounts/{account_id}/balance", response_model=BalanceOut)
def get_balance(account_id: int, db: Session = Depends(get_db)):
    acct = _get_account(db, account_id)
    debits, credits = account_totals(db, acct.id)
    return BalanceOut(account_id=acct.id, name=acct.name, type=acct.type,
                      currency=acct.currency, balance_cents=balance_cents(db, acct),
                      total_debits_cents=debits, total_credits_cents=credits)

@app.get("/accounts/{account_id}/transactions")
def account_transactions(account_id: int, db: Session = Depends(get_db)):
    acct = _get_account(db, account_id)
    rows = (db.query(JournalLine, JournalEntry)
            .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
            .filter(JournalLine.account_id == acct.id)
            .order_by(JournalEntry.id).all())
    return [{"entry_id": e.id, "kind": e.kind, "description": e.description,
             "debit_cents": l.debit_cents, "credit_cents": l.credit_cents,
             "created_at": e.created_at.isoformat() if e.created_at else None}
            for l, e in rows]

@app.get("/journal-entries", response_model=list[EntryOut])
def list_journal_entries(limit: int = 20, db: Session = Depends(get_db)):
    """Most recent entries, newest last (dashboard reverses for display)."""
    rows = (db.query(JournalEntry).order_by(JournalEntry.id.desc())
            .limit(max(1, min(limit, 100))).all())
    return list(reversed(rows))

@app.post("/journal-entries", response_model=EntryOut, status_code=201)
def create_journal_entry(payload: JournalEntryCreate, db: Session = Depends(get_db)):
    return post_entry(db, payload.description, "journal",
                      [(l.account_id, l.debit_cents, l.credit_cents) for l in payload.lines])

@app.post("/journal-entries/{entry_id}/reverse", response_model=EntryOut, status_code=201)
def reverse_entry(entry_id: int, db: Session = Depends(get_db)):
    original = db.get(JournalEntry, entry_id)
    if not original:
        raise LedgerError(404, "entry_not_found", f"Journal entry {entry_id} not found.")
    if db.query(JournalEntry).filter_by(reversal_of_id=entry_id).first():
        raise LedgerError(409, "already_reversed", f"Entry {entry_id} is already reversed.")
    # Mirror image: every debit becomes a credit and vice versa.
    return post_entry(db, f"Reversal of entry {entry_id}", "reversal",
                      [(l.account_id, l.credit_cents, l.debit_cents) for l in original.lines],
                      reversal_of_id=entry_id)

@app.post("/deposits", response_model=EntryOut, status_code=201)
def deposit(payload: DepositCreate, db: Session = Depends(get_db)):
    """Deposit = debit the customer account, credit the external clearing account."""
    acct = _get_account(db, payload.account_id)
    clearing = get_or_create_system_account(db, "External Clearing", AccountType.liability)
    if acct.id == clearing.id:
        raise LedgerError(422, "invalid_deposit", "Cannot deposit into the clearing account.")
    # Liability-normal customer accounts (e.g. wallet balances owed to users)
    # increase with credits; asset accounts increase with debits.
    if acct.type in (AccountType.liability, AccountType.equity, AccountType.revenue):
        lines = [(clearing.id, payload.amount_cents, 0), (acct.id, 0, payload.amount_cents)]
    else:
        lines = [(acct.id, payload.amount_cents, 0), (clearing.id, 0, payload.amount_cents)]
    return post_entry(db, payload.description, "deposit", lines)

@app.post("/transfers", response_model=EntryOut, status_code=201)
def transfer(payload: TransferCreate, db: Session = Depends(get_db),
             idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    """Idempotent transfer: same key + same payload replays the original
    entry; same key + different payload is a 409 conflict. This is what
    stops a retried payment request from paying twice."""
    request_hash = hashlib.sha256(
        json.dumps(payload.model_dump(), sort_keys=True).encode()).hexdigest()
    if idempotency_key:
        existing = db.query(IdempotencyKey).filter_by(key=idempotency_key).first()
        if existing:
            if existing.request_hash != request_hash:
                raise LedgerError(409, "idempotency_conflict",
                    "Idempotency-Key was already used with a different payload.")
            return db.get(JournalEntry, existing.entry_id)
    if payload.from_account_id == payload.to_account_id:
        raise LedgerError(422, "same_account", "Source and destination must differ.")
    source = _get_account(db, payload.from_account_id)
    dest = _get_account(db, payload.to_account_id)
    if source.type != dest.type:
        raise LedgerError(422, "account_type_mismatch",
            "Transfers move value between accounts of the same type "
            "(e.g. wallet to wallet). Use a journal entry for cross-type postings.")
    if balance_cents(db, source) < payload.amount_cents:
        raise LedgerError(422, "insufficient_funds",
            f"Account {source.id} balance is below {payload.amount_cents} cents.")
    # Move value respecting each account's normal balance side.
    def debit_line(acct, amount):  # increases debit-normal, decreases credit-normal
        return (acct.id, amount, 0)
    def credit_line(acct, amount):
        return (acct.id, 0, amount)
    # Source decreases, destination increases.
    source_line = debit_line(source, payload.amount_cents) \
        if source.type not in (AccountType.asset, AccountType.expense) \
        else credit_line(source, payload.amount_cents)
    dest_line = credit_line(dest, payload.amount_cents) \
        if dest.type not in (AccountType.asset, AccountType.expense) \
        else debit_line(dest, payload.amount_cents)
    entry = post_entry(db, payload.description, "transfer", [source_line, dest_line])
    if idempotency_key:
        db.add(IdempotencyKey(key=idempotency_key, request_hash=request_hash, entry_id=entry.id))
        db.commit()
    return entry

@app.get("/trial-balance")
def trial_balance(db: Session = Depends(get_db)):
    """Every account's debits and credits. In a correct ledger the
    totals are equal and the net is exactly zero — the accountant's proof."""
    accounts, total_debits, total_credits = [], 0, 0
    for acct in db.query(Account).order_by(Account.id).all():
        debits, credits = account_totals(db, acct.id)
        total_debits += debits; total_credits += credits
        accounts.append({"account_id": acct.id, "name": acct.name, "type": acct.type.value,
                         "debits_cents": debits, "credits_cents": credits,
                         "balance_cents": balance_cents(db, acct)})
    return {"accounts": accounts, "total_debits_cents": total_debits,
            "total_credits_cents": total_credits,
            "net_cents": total_debits - total_credits,
            "balanced": total_debits == total_credits}

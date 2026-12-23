"""Payments Ledger API — ECU Finance portfolio project.

Double-entry accounting + idempotent transfers. Synthetic data only;
not a real payments product and no real money moves.
"""
import hashlib, json
from pathlib import Path
from fastapi import Depends, FastAPI, File, Form, Header, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session
from .database import Base, engine, get_db
from . import analytics, ask as ask_module, auth, csv_import, planning
from .ledger import LedgerError, account_totals, balance_cents, get_or_create_system_account, post_entry
from .models import (Account, AccountType, Budget, Goal, IdempotencyKey,
                     JournalEntry, JournalLine)
from .schemas import (AccountCreate, AccountOut, BalanceOut, BudgetCreate,
                      AskCreate, ContributionCreate, DepositCreate, EntryOut, GoalCreate,
                      JournalEntryCreate, TransferCreate)

Base.metadata.create_all(bind=engine)

def _migrate_value_date():
    """Add value_date to databases created before analytics existed."""
    columns = {c["name"] for c in inspect(engine).get_columns("journal_entries")}
    if "value_date" not in columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE journal_entries ADD COLUMN value_date DATE"))
    with engine.begin() as conn:
        conn.execute(text(
            "UPDATE journal_entries SET value_date = DATE(created_at) "
            "WHERE value_date IS NULL AND created_at IS NOT NULL"))

_migrate_value_date()
app = FastAPI(title="Payments Ledger API", version="1.0.0",
              description="Double-entry ledger with idempotent transfers. Portfolio project, synthetic data only.")

@app.middleware("http")
async def require_auth(request: Request, call_next):
    """Protect everything except health/login/PWA shell when a
    password hash is configured. Dashboard redirects to /login;
    API routes return 401 JSON."""
    if not auth.auth_enabled() or auth.is_public(request.url.path):
        return await call_next(request)
    if auth.valid_session(request.cookies.get(auth.COOKIE_NAME)):
        return await call_next(request)
    if request.url.path in ("/dashboard", "/"):
        return RedirectResponse("/login", status_code=303)
    return JSONResponse(status_code=401, content={"error": {
        "code": "unauthenticated", "message": "Sign in required."}})

_login_attempts: dict[str, list[float]] = {}

@app.get("/login", include_in_schema=False)
def login_page():
    return FileResponse(Path(__file__).with_name("login.html"),
                        media_type="text/html")

@app.post("/login", include_in_schema=False)
def login(request: Request, password: str = Form(...)):
    import time as _time
    ip = request.client.host if request.client else "unknown"
    now = _time.time()
    attempts = [t for t in _login_attempts.get(ip, []) if now - t < 300]
    if len(attempts) >= 10:
        return RedirectResponse("/login?error=locked", status_code=303)
    if not auth.auth_enabled() or not auth.verify_password(password):
        attempts.append(now); _login_attempts[ip] = attempts
        return RedirectResponse("/login?error=1", status_code=303)
    _login_attempts.pop(ip, None)
    response = RedirectResponse("/dashboard", status_code=303)
    secure = (request.headers.get("x-forwarded-proto") == "https"
              or request.url.scheme == "https")
    response.set_cookie(auth.COOKIE_NAME, auth.make_session_token(),
                        max_age=auth.SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=secure, path="/")
    return response

@app.post("/logout", include_in_schema=False)
def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return response

@app.exception_handler(LedgerError)
async def ledger_error_handler(request: Request, exc: LedgerError):
    return JSONResponse(status_code=exc.status,
                        content={"error": {"code": exc.code, "message": exc.message}})

@app.get("/health")
def health():
    return {"status": "ok"}

_STATIC = Path(__file__).with_name("static")

@app.get("/manifest.json", include_in_schema=False)
def manifest():
    return FileResponse(_STATIC / "manifest.json",
                        media_type="application/manifest+json")

@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return FileResponse(_STATIC / "sw.js", media_type="text/javascript",
                        headers={"Service-Worker-Allowed": "/"})

@app.get("/icons/{name}", include_in_schema=False)
def icon(name: str):
    path = (_STATIC / "icons" / name).resolve()
    if path.parent != (_STATIC / "icons").resolve() or not path.is_file():
        raise LedgerError(404, "not_found", "Icon not found.")
    return FileResponse(path, media_type="image/png")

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
                      [(l.account_id, l.debit_cents, l.credit_cents) for l in payload.lines],
                      value_date=payload.value_date)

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
    return post_entry(db, payload.description, "deposit", lines, value_date=payload.value_date)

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
    entry = post_entry(db, payload.description, "transfer", [source_line, dest_line],
                       value_date=payload.value_date)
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


MAX_IMPORT_BYTES = 5 * 1024 * 1024  # a NetBank export is kilobytes

@app.post("/import/csv")
async def import_csv(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Import a CommBank NetBank CSV export (Date, Amount, Description,
    Balance; header variants accepted). Each row becomes a balanced
    journal entry, categorised by keyword. Re-importing the same file
    imports 0 new rows — row fingerprints dedupe. The file is parsed
    in memory and stored only in this local database."""
    raw = await file.read(MAX_IMPORT_BYTES + 1)
    if len(raw) > MAX_IMPORT_BYTES:
        raise LedgerError(413, "file_too_large",
                          "CSV import is limited to 5 MB per file.")
    if not raw.strip():
        raise LedgerError(422, "empty_file", "The uploaded file is empty.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    return csv_import.import_csv(db, text)

@app.get("/analytics/cashflow")
def analytics_cashflow(db: Session = Depends(get_db)):
    """Monthly income vs out, internal transfers and net, from journal lines."""
    return analytics.cashflow(db)

@app.get("/analytics/balance-history")
def analytics_balance_history(account_id: int | None = None,
                              db: Session = Depends(get_db)):
    """Running balance per account over time (value-date order)."""
    if account_id is not None:
        _get_account(db, account_id)
    return analytics.balance_history(db, account_id)

@app.get("/analytics/summary")
def analytics_summary(db: Session = Depends(get_db)):
    """Headline numbers: income, out, savings rate, largest transactions."""
    return analytics.summary(db)

# --- Budgets & goals -------------------------------------------------------

@app.post("/budgets", status_code=201)
def create_budget(payload: BudgetCreate, db: Session = Depends(get_db)):
    """Create or update the budget for a category + month (upsert)."""
    budget = (db.query(Budget)
              .filter_by(category=payload.category, month=payload.month).first())
    if budget:
        budget.limit_cents = payload.limit_cents
    else:
        budget = Budget(category=payload.category, month=payload.month,
                        limit_cents=payload.limit_cents)
        db.add(budget)
    db.commit(); db.refresh(budget)
    return planning.budget_progress(db, budget)

@app.get("/budgets")
def list_budgets(month: str | None = None, db: Session = Depends(get_db)):
    """Budgets with progress vs actual spend from journal entries."""
    q = db.query(Budget).order_by(Budget.month, Budget.category)
    if month:
        q = q.filter_by(month=month)
    return [planning.budget_progress(db, b) for b in q.all()]

@app.delete("/budgets/{budget_id}", status_code=204)
def delete_budget(budget_id: int, db: Session = Depends(get_db)):
    budget = db.get(Budget, budget_id)
    if not budget:
        raise LedgerError(404, "budget_not_found", f"Budget {budget_id} not found.")
    db.delete(budget); db.commit()
    return JSONResponse(status_code=204, content=None)

@app.post("/goals", status_code=201)
def create_goal(payload: GoalCreate, db: Session = Depends(get_db)):
    if payload.account_id is not None:
        _get_account(db, payload.account_id)
    goal = Goal(**payload.model_dump())
    db.add(goal); db.commit(); db.refresh(goal)
    return planning.goal_progress(db, goal)

@app.post("/goals/example", status_code=201)
def create_example_goal(db: Session = Depends(get_db)):
    """Seed the labelled example goal (local/sample context only)."""
    from datetime import date as _date
    existing = db.query(Goal).filter_by(is_example=True).first()
    if existing:
        return planning.goal_progress(db, existing)
    goal = Goal(name="Tuition (example)", target_cents=13_000_00,
                saved_cents=0, deadline=_date(2027, 2, 28), is_example=True)
    db.add(goal); db.commit(); db.refresh(goal)
    return planning.goal_progress(db, goal)

@app.get("/goals")
def list_goals(db: Session = Depends(get_db)):
    """Goals with progress %, deadline countdown, per-fortnight needed."""
    return [planning.goal_progress(db, g)
            for g in db.query(Goal).order_by(Goal.id).all()]

@app.post("/goals/{goal_id}/contributions")
def contribute_goal(goal_id: int, payload: ContributionCreate,
                    db: Session = Depends(get_db)):
    goal = db.get(Goal, goal_id)
    if not goal:
        raise LedgerError(404, "goal_not_found", f"Goal {goal_id} not found.")
    goal.saved_cents += payload.amount_cents
    db.commit(); db.refresh(goal)
    return planning.goal_progress(db, goal)

@app.delete("/goals/{goal_id}", status_code=204)
def delete_goal(goal_id: int, db: Session = Depends(get_db)):
    goal = db.get(Goal, goal_id)
    if not goal:
        raise LedgerError(404, "goal_not_found", f"Goal {goal_id} not found.")
    db.delete(goal); db.commit()
    return JSONResponse(status_code=204, content=None)


@app.post("/ask")
def ask_ledger(payload: AskCreate, db: Session = Depends(get_db)):
    """Local Q&A over ledger data only. Deterministic query layer;
    optional local Ollama rephrase when OLLAMA_HOST is configured.
    No cloud AI, no data leaves the machine."""
    return ask_module.ask(db, payload.question)

"""CommBank CSV import: bank export rows -> balanced journal entries.

NetBank exports transactions as CSV with no header row:
    Date, Amount, Description, Balance
e.g. 03/02/2026,-42.50,"WOOLWORTHS 1234 SYDNEY",1,234.56
Credits are positive, debits negative, dates DD/MM/YYYY, and the
Balance column is the running balance after the transaction.
Header variants (Date/Amount/Description/Balance, or separate
Debit/Credit columns) are detected and handled too.

Every row becomes one balanced double-entry posting against a
"Bank Account" asset account, categorised by description keywords.
Re-importing the same file is a no-op: each row's deterministic
fingerprint (date + amount + description + balance) is stored with
its entry, and known fingerprints are skipped. Bad rows are reported
per-row; they never fail the whole file.

Privacy: the file is parsed in memory and stored only in the local
ledger database. Nothing leaves the machine.
"""
import csv
import hashlib
import io
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from .ledger import get_or_create_system_account
from .models import (AccountType, ImportedTransaction, JournalEntry,
                     JournalLine)

BANK_ACCOUNT = ("Bank Account", AccountType.asset)
MAX_ERROR_ROWS_REPORTED = 50

# Keyword categorisation. First match wins; matching is on the
# lowercased description. (account name, account type)
CREDIT_RULES = [
    (r"salary|wages|payroll", ("Employer Wages", AccountType.revenue)),
    (r"transfer", ("Internal Transfer Clearing", AccountType.asset)),
    (r"interest", ("Interest Income", AccountType.revenue)),
]
CREDIT_DEFAULT = ("Income", AccountType.revenue)

DEBIT_RULES = [
    (r"transfer", ("Internal Transfer Clearing", AccountType.asset)),
    (r"fuel|petrol|\bbp\b|shell|caltex|ampol|7-eleven|united petroleum",
     ("Fuel", AccountType.expense)),
    (r"woolworths|coles|\biga\b|aldi|grocer|supermarket|foodworks",
     ("Groceries", AccountType.expense)),
    (r"bill|electric|energy|water|internet|telstra|optus|vodafone|rent|"
     r"agl|origin|alinta|synergy|tpg|aussie broadband",
     ("Bills & Utilities", AccountType.expense)),
    (r"\bfee\b|fees|dishonour|overdrawn|interest charged|account keeping",
     ("Bank Fees", AccountType.expense)),
]
DEBIT_DEFAULT = ("Uncategorized", AccountType.expense)

DATE_FORMATS = ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y",
                "%d %b %Y", "%d %B %Y")


def categorise(description: str, amount_cents: int) -> tuple[str, AccountType]:
    """Map a bank description to a ledger account by keyword."""
    text = description.lower()
    rules, default = ((CREDIT_RULES, CREDIT_DEFAULT) if amount_cents > 0
                      else (DEBIT_RULES, DEBIT_DEFAULT))
    for pattern, account in rules:
        if re.search(pattern, text):
            return account
    return default


def _parse_date(raw: str) -> date:
    raw = raw.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognised date {raw!r} (expected DD/MM/YYYY)")


def _parse_money_cents(raw: str) -> int:
    """Parse '$1,234.56', '-42.50', '(42.50)', '42.50 DR' -> cents."""
    text = raw.strip().replace("$", "").replace(",", "").replace(" ", "")
    if not text:
        raise ValueError("empty amount")
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1]
    upper = text.upper()
    if upper.endswith("DR"):
        negative, text = True, text[:-2]
    elif upper.endswith("CR"):
        text = text[:-2]
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"unrecognised amount {raw!r}")
    cents = int((abs(value) * 100).to_integral_value())
    if value < 0:
        negative = True
    return -cents if negative else cents


def _is_header(row: list[str]) -> bool:
    cells = [c.strip().lower() for c in row]
    return any("date" in c for c in cells) and any(
        word in c for c in cells
        for word in ("amount", "debit", "credit", "description", "balance"))


def _header_map(row: list[str]) -> dict[str, int]:
    mapping = {}
    for i, cell in enumerate(row):
        name = cell.strip().lower()
        if "date" in name:
            mapping.setdefault("date", i)
        elif "description" in name or "details" in name or "narrative" in name:
            mapping.setdefault("description", i)
        elif "balance" in name:
            mapping.setdefault("balance", i)
        elif name == "debit" or name.startswith("debit"):
            mapping.setdefault("debit", i)
        elif name == "credit" or name.startswith("credit"):
            mapping.setdefault("credit", i)
        elif "amount" in name:
            mapping.setdefault("amount", i)
    return mapping


def parse_rows(text: str) -> tuple[list[dict], list[dict]]:
    """Parse CSV text into transaction dicts + per-row errors.

    Returns (transactions, errors). Each transaction:
    {row, date, amount_cents, description, balance_cents|None}.
    """
    reader = csv.reader(io.StringIO(text))
    transactions, errors = [], []
    columns = None  # header mapping once a header row is seen
    for line_no, row in enumerate(reader, start=1):
        if not row or all(not c.strip() for c in row):
            continue
        if columns is None and _is_header(row):
            columns = _header_map(row)
            continue
        try:
            transactions.append(_parse_row(row, columns, line_no))
        except ValueError as exc:
            errors.append({"row": line_no, "error": str(exc)})
    return transactions, errors


def _parse_row(row: list[str], columns: dict | None, line_no: int) -> dict:
    if columns:  # header variant: pull fields by mapped index
        def cell(key):
            i = columns.get(key)
            return row[i].strip() if i is not None and i < len(row) else ""
        date_raw, desc = cell("date"), cell("description")
        balance_raw = cell("balance")
        if "amount" in columns:
            amount = _parse_money_cents(cell("amount"))
        elif "debit" in columns or "credit" in columns:
            debit = _parse_money_cents(cell("debit")) if cell("debit") else 0
            credit = _parse_money_cents(cell("credit")) if cell("credit") else 0
            amount = abs(credit) - abs(debit)
        else:
            raise ValueError("header has no amount/debit/credit column")
    else:  # NetBank no-header: Date, Amount, Description[, Balance]
        if len(row) < 3:
            raise ValueError(f"expected at least 3 columns, got {len(row)}")
        date_raw, amount_raw = row[0], row[1]
        if len(row) == 3:
            desc, balance_raw = row[2], ""
        else:
            # Unquoted commas in a description spill into extra columns;
            # the running balance is always the last one.
            desc, balance_raw = ",".join(row[2:-1]), row[-1]
        amount = _parse_money_cents(amount_raw)
    if amount == 0:
        raise ValueError("zero-amount row cannot be posted")
    balance = _parse_money_cents(balance_raw) if balance_raw.strip() else None
    return {"row": line_no, "date": _parse_date(date_raw),
            "amount_cents": amount,
            "description": " ".join(desc.split())[:255] or "Imported transaction",
            "balance_cents": balance}


def fingerprint(txn: dict) -> str:
    """Deterministic row identity: date + amount + description + balance.

    The running balance separates genuinely identical rows (two $20
    transfers on one day land on different balances), while a
    re-export of the same period reproduces the exact same rows.
    """
    balance = "" if txn["balance_cents"] is None else str(txn["balance_cents"])
    key = "|".join([txn["date"].isoformat(), str(txn["amount_cents"]),
                    txn["description"].lower(), balance])
    return hashlib.sha256(key.encode()).hexdigest()


def import_csv(db: Session, text: str, source: str = "commbank-csv") -> dict:
    """Import CSV text into the ledger. Idempotent per row fingerprint."""
    transactions, errors = parse_rows(text)
    known = {f for (f,) in db.query(ImportedTransaction.fingerprint).all()}
    accounts: dict[str, object] = {}
    created: list[str] = []

    # Track which accounts this import had to create.
    from .models import Account
    existing_names = {a.name for a in db.query(Account).all()}

    def get_account(name: str, type_: AccountType):
        if name not in accounts:
            accounts[name] = get_or_create_system_account(db, name, type_)
            if name not in existing_names:
                created.append(name)
                existing_names.add(name)
        return accounts[name]

    bank = get_account(*BANK_ACCOUNT)
    imported = skipped = 0
    by_category: dict[str, int] = {}
    dates: list[date] = []
    for txn in transactions:
        fp = fingerprint(txn)
        if fp in known:
            skipped += 1
            continue
        name, type_ = categorise(txn["description"], txn["amount_cents"])
        other = get_account(name, type_)
        amount = abs(txn["amount_cents"])
        # Credit: money into the bank. Debit: money out of the bank.
        if txn["amount_cents"] > 0:
            lines = [(bank.id, amount, 0), (other.id, 0, amount)]
        else:
            lines = [(other.id, amount, 0), (bank.id, 0, amount)]
        kind = "transfer" if name == "Internal Transfer Clearing" else "import"
        entry = JournalEntry(description=txn["description"], kind=kind,
                             value_date=txn["date"])
        entry.lines = [JournalLine(account_id=a, debit_cents=d, credit_cents=c)
                       for a, d, c in lines]
        db.add(entry)
        db.flush()  # entry.id for the fingerprint row, same transaction
        db.add(ImportedTransaction(fingerprint=fp, source=source,
                                   entry_id=entry.id))
        db.commit()
        known.add(fp)
        imported += 1
        by_category[name] = by_category.get(name, 0) + 1
        dates.append(txn["date"])

    return {
        "imported": imported,
        "skipped_duplicates": skipped,
        "errors": len(errors),
        "error_rows": errors[:MAX_ERROR_ROWS_REPORTED],
        "accounts_created": created,
        "by_category": by_category,
        "period": ({"from": min(dates).isoformat(), "to": max(dates).isoformat()}
                   if dates else None),
        "source": source,
    }

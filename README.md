# Payments Ledger API

A double-entry payments ledger built with FastAPI, SQLAlchemy and
PostgreSQL (SQLite fallback for zero-setup local runs).

**Honest status:** this is a portfolio and learning project by an ECU
Finance and Accounting student. It uses synthetic data only. It is not
a real payments product, it holds no real money, and it is not
connected to any bank or payment rail.

## Screenshots

App-style tabbed dashboard — Overview, Cashflow, Budgets & Goals,
Import, Ask. Sample transactions only, labelled in the UI.

![Overview tab](docs/screenshots/overview.svg)

![Cashflow tab](docs/screenshots/cashflow.svg)

![Budgets and goals tab](docs/screenshots/budgets-goals.svg)

![Ask tab on mobile](docs/screenshots/ask-mobile.svg)

## Why this project exists

Every fintech interview eventually asks the same question: how do you
know the money is right? This project is my answer, built rather than
described. It takes the two ideas that sit underneath every real
payments system — double-entry accounting and idempotency — and
implements them properly, with tests.

## Double-entry, in plain language

In double-entry accounting, money never appears or disappears. Every
transaction is recorded as a journal entry with at least two lines:
debits on one side, credits on the other, and the two sides must be
exactly equal. If Alice pays Bob $30, Alice's wallet is debited $30
and Bob's wallet is credited $30. The books always balance, which is
why the trial balance endpoint in this API must net to exactly zero —
that is the accountant's proof that nothing leaked.

Three rules are enforced in code, not by convention:

1. **Balanced or rejected.** An entry whose debits do not equal its
   credits is refused with a 422 before it touches the database.
2. **Immutable.** Posted entries cannot be edited or deleted. A
   mistake is corrected the way accountants correct it: a reversal
   entry that mirrors the original. The audit trail stays complete.
3. **Balances are derived, never stored.** An account balance is
   computed from its journal lines every time. There is no balance
   column to drift out of sync with the ledger.

Accounts carry the five classic types — asset, liability, equity,
revenue, expense — each with its normal balance side. A customer
wallet is a liability (money the platform owes the customer), so it
increases with credits. Cash is an asset, so it increases with
debits. Getting this right is the difference between a ledger and a
spreadsheet with delusions.

## Why idempotency matters in payments

Networks fail in the worst possible place: after the server processed
your payment, before the response reached you. The client retries.
Without protection, the customer pays twice.

The fix is an idempotency key. The client sends a unique
`Idempotency-Key` header with `POST /transfers`. If the same key
arrives again with the same payload, the API returns the original
entry instead of paying again. If the same key arrives with a
different payload, that is a client bug, and the API says so with a
409 conflict. Stripe popularised this pattern; every serious payments
API uses it. It is implemented and tested here.

## Money handling

All amounts are integer cents in AUD. Never floats — binary floating
point cannot represent $0.10 exactly, and a ledger that is a cent out
is a ledger that is wrong. Negative and zero amounts are rejected by
validation. Transfers check funds before posting and refuse with
`insufficient_funds` rather than letting a wallet go negative.

## Architecture

- `app/main.py` — FastAPI routes: accounts, deposits, transfers,
  journal entries, reversals, balances, transaction history,
  trial balance, analytics.
- `app/analytics.py` — cashflow, balance history and summary,
  derived from journal lines in integer cents.
- `app/csv_import.py` — CommBank NetBank CSV import: robust parsing,
  keyword categorisation, fingerprint dedupe so re-imports are
  no-ops.
- `app/dashboard.html` — grouped fintech dashboard (overview,
  cashflow charts, accounts, activity) in one static file with
  hand-rolled SVG charts; no CDN, works offline. Light
  white/blue theme, top navigation, one spacing scale, frosted
  glass cards, blue-gradient key balance card.
- `app/ledger.py` — the double-entry core: balance derivation,
  balanced-entry enforcement, posting.
- `app/models.py` — SQLAlchemy models: Account, JournalEntry,
  JournalLine, IdempotencyKey, ImportedTransaction.
- `app/schemas.py` — Pydantic request/response validation.
- `app/database.py` — `DATABASE_URL` driven; PostgreSQL in
  production, SQLite by default so it runs anywhere.
- `tests/test_ledger.py` — 21 pytest tests covering balanced-entry
  enforcement, idempotency replay and conflict, insufficient funds,
  reversal, trial balance zero, the transfer happy path, and the
  analytics endpoints (cashflow, balance history, summary).
- `tests/test_csv_import.py` — 6 pytest tests (invented fixture
  data) covering CSV import, categorisation, re-import dedupe,
  malformed rows, header variants, and analytics reflecting
  imports.

## Run it

First, create the virtual environment.

```
python3 -m venv .venv
```

Then install the dependencies.

```
.venv/bin/pip install -r requirements.txt
```

Then start the API. It uses SQLite automatically, no setup needed.

```
.venv/bin/uvicorn app.main:app --reload
```

Open the interactive docs in your browser at
http://127.0.0.1:8000/docs and try the endpoints there.

To run the test suite instead, use this command.

```
.venv/bin/python -m pytest tests/ -q
```

For PostgreSQL, set the database URL before starting. First start
the database and API together with Docker.

```
docker compose up --build
```

## Example flow

Create Alice's wallet account.

```
curl -s -X POST http://127.0.0.1:8000/accounts -H "Content-Type: application/json" -d '{"name": "Alice Wallet", "type": "liability"}'
```

Deposit $100.00 (10000 cents) into account 1.

```
curl -s -X POST http://127.0.0.1:8000/deposits -H "Content-Type: application/json" -d '{"account_id": 1, "amount_cents": 10000}'
```

Create Bob's wallet account.

```
curl -s -X POST http://127.0.0.1:8000/accounts -H "Content-Type: application/json" -d '{"name": "Bob Wallet", "type": "liability"}'
```

Transfer $30.00 from Alice to Bob, with an idempotency key. Run this
exact command twice: the second run returns the original entry and
Bob is still paid only once.

```
curl -s -X POST http://127.0.0.1:8000/transfers -H "Content-Type: application/json" -H "Idempotency-Key: alice-pays-bob-1" -d '{"from_account_id": 1, "to_account_id": 3, "amount_cents": 3000, "description": "Alice pays Bob"}'
```

Check the trial balance. It must net to zero.

```
curl -s http://127.0.0.1:8000/trial-balance
```

## Analytics and dashboard

Three read endpoints turn the journal into fintech numbers, all
derived from journal lines and grouped by each entry's `value_date`
(when the transaction happened, not when it was posted — imported or
backdated entries land in the right month):

- `GET /analytics/cashflow` — monthly income (net credits to revenue
  accounts), out (net debits to expense accounts), internal
  transfers (value moved between your own asset accounts — neither
  income nor spending, so it gets its own series), and net.
- `GET /analytics/balance-history` — running balance per account
  after every entry, in value-date order. Optional `account_id`.
- `GET /analytics/summary` — total income, total out, net position
  (asset balances), savings rate in basis points (net / income,
  exact without float money), largest transactions, transaction
  count, average transfer and average entry.

The dashboard at `/dashboard` groups these the way a fintech product
would: **01 Overview** (net position, income, savings rate, trial
balance, activity), **02 Cashflow** (monthly income/out/internal
bars with a net line, balance-over-time area chart), **03 Accounts**
(balance cards with share bars and a net-position donut), and
**04 Activity** (journal entries grouped by month with income /
transfer / out chips, plus largest transactions). Charts are
hand-rolled SVG — no chart library, no CDN — so the page works
offline and every number traces back to an API response.

Check the headline numbers from the terminal.

```
curl -s http://127.0.0.1:8000/analytics/summary
```

## Importing a CommBank CSV export

The ledger can ingest a real bank export instead of synthetic data.
`POST /import/csv` (multipart upload, also the **05 Import** section
of the dashboard) accepts the NetBank CSV format — `Date, Amount,
Description, Balance`, no header row, `DD/MM/YYYY` dates, credits
positive and debits negative — plus header variants, including
separate Debit/Credit columns.

Export from NetBank:

1. Log in to NetBank on a computer and open the account.
2. Choose **Export transactions** under the transaction list.
3. Pick the date range, format **CSV**, and download.
4. Upload the file on the dashboard (or `curl -F file=@export.csv
   http://127.0.0.1:8000/import/csv`).

Each row becomes one balanced journal entry against a **Bank
Account** asset account, dated by the transaction date, and
categorised by description keywords: salary/wages to **Employer
Wages**, interest to **Interest Income**, transfers to **Internal
Transfer Clearing** (so own-account moves stay out of income and
spending), and debits to **Fuel**, **Groceries**, **Bills &
Utilities** or **Bank Fees**, defaulting to **Uncategorized** for
review. Accounts are created automatically on first use. Malformed
rows are reported per row (`error_rows`) without failing the file.

**Dedupe:** every imported row stores a deterministic fingerprint
(date + amount + description + running balance) in the same commit
as its journal entry. Re-importing the same file imports 0 new
rows, and overlapping exports import only the new rows — the
response reports `imported`, `skipped_duplicates` and `errors`
counts. Because the running balance is part of the fingerprint,
genuinely identical transactions on the same day still import
separately.

**Privacy:** the file is parsed in memory and stored only in the
local ledger database. Nothing is uploaded anywhere, and no bank
password or screen-scraping is involved — a CSV you exported
yourself is the whole integration. (Live bank feeds in Australia
run through the Consumer Data Right and accredited providers; that
is a licensing project, not a code feature, and this portfolio
project does not pretend otherwise.)

## Budgets and goals

- `POST /budgets` `{category, month, limit_cents}` (upsert per
  category + month), `GET /budgets?month=YYYY-MM`,
  `DELETE /budgets/{id}`. Progress is actual spend from journal
  entries in that month — import a CSV and it moves immediately.
  Status is `under`, `near` (≥80% used) or `overshoot`, with
  remaining cents and, inside the current month, pace projection
  to month end.
- `POST /goals` `{name, target_cents, saved_cents, account_id?,
  deadline?}`, `GET /goals`,
  `POST /goals/{id}/contributions`, `DELETE /goals/{id}`. Progress
  counts manual savings plus a linked account's derived balance,
  and reports percent, days left, and the required amount per
  fortnight to hit the deadline. `POST /goals/example` seeds a
  clearly labelled example goal (Tuition, $13,000 by 28 Feb 2027)
  for local/sample use — example data, never presented as real.

Dashboard sections **06 Budgets** (progress bars, remaining, pace)
and **07 Goals** (progress, countdown, per-fortnight needed) render
these with add forms.

## Ask your ledger (local AI Q&A)

`POST /ask` `{"question": "..."}` answers money questions from the
ledger data only: balance/net position, income by month, spending
by category or month, largest transactions, budget status, goal
progress, savings rate, and a simple straight-line forecast.
Answers carry exact figures, a source-entry count, and an honest
basis label.

The query layer is deterministic — figures are computed from journal
entries, never generated. Optionally, if `OLLAMA_HOST` is set, a
local Ollama model (`OLLAMA_MODEL`, default `qwen3.5:4b`) may
rephrase the answer from the aggregated figures only; it never sees
raw entries, runs with a short timeout, and any failure falls back
to the deterministic answer. No cloud AI, and no data leaves the
machine. Dashboard section **08 Ask** provides the question box and
example chips.

## Design decisions and what I learned

- **Derived balances over stored balances.** Storing a balance is
  faster and wrong-er. Deriving it from lines means the ledger is
  the single source of truth, and any balance can be re-proven.
- **Reversals over edits.** Real accounting systems never rewrite
  history. Modelling that from day one made the audit trail free.
- **Integer cents.** The classic fintech interview trap, avoided.
- **Idempotency at the API layer.** The key, a hash of the payload,
  and the resulting entry are stored together, so replay and
  conflict are both detectable.
- **Same-type transfers.** Wallet-to-wallet transfers are balanced
  by construction. Cross-type postings (paying a liability from
  cash) go through explicit journal entries, where the accountant
  states both sides. The API refuses to guess.
- **SQLite fallback, PostgreSQL ready.** One environment variable
  switches the database. Reviewers can run it in a minute; the
  production shape is still honest.

## What I would build next

Authentication and per-user account ownership, multi-currency with
FX journal lines, scheduled/recurring payments, a reconciliation
report against an external statement file, and concurrency tests
proving two simultaneous transfers cannot overdraw one wallet
(row locking in PostgreSQL).

---

Built by Jay-deane Huni, Finance and Accounting student at Edith
Cowan University, Perth. Portfolio project, synthetic data only.

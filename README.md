# Payments Ledger API

A double-entry payments ledger built with FastAPI, SQLAlchemy and
PostgreSQL (SQLite fallback for zero-setup local runs).

**Honest status:** this is a portfolio and learning project by an ECU
Finance and Accounting student. It uses synthetic data only. It is not
a real payments product, it holds no real money, and it is not
connected to any bank or payment rail.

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
  trial balance.
- `app/ledger.py` — the double-entry core: balance derivation,
  balanced-entry enforcement, posting.
- `app/models.py` — SQLAlchemy models: Account, JournalEntry,
  JournalLine, IdempotencyKey.
- `app/schemas.py` — Pydantic request/response validation.
- `app/database.py` — `DATABASE_URL` driven; PostgreSQL in
  production, SQLite by default so it runs anywhere.
- `tests/test_ledger.py` — 14 pytest tests covering balanced-entry
  enforcement, idempotency replay and conflict, insufficient funds,
  reversal, trial balance zero, and the transfer happy path.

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

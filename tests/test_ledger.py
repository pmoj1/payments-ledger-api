import os, tempfile
os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/test.db"
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.database import Base, engine

@pytest.fixture(autouse=True)
def clean_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield

client = TestClient(app)

def make_account(name, type_="liability"):
    r = client.post("/accounts", json={"name": name, "type": type_})
    assert r.status_code == 201, r.text
    return r.json()["id"]

def funded_wallet(name="Alice Wallet", cents=100_00):
    acct = make_account(name)
    r = client.post("/deposits", json={"account_id": acct, "amount_cents": cents})
    assert r.status_code == 201, r.text
    return acct

def balance(acct):
    return client.get(f"/accounts/{acct}/balance").json()["balance_cents"]

def test_health():
    assert client.get("/health").json() == {"status": "ok"}

def test_dashboard_serves_html():
    r = client.get("/dashboard")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Payments" in r.text and "synthetic data" in r.text

def test_list_journal_entries():
    alice, bob = funded_wallet(), make_account("Bob Wallet")
    client.post("/transfers", json={"from_account_id": alice,
                "to_account_id": bob, "amount_cents": 10_00})
    entries = client.get("/journal-entries").json()
    assert [e["kind"] for e in entries] == ["deposit", "transfer"]

def test_create_account_and_zero_balance():
    acct = make_account("Bob Wallet")
    assert balance(acct) == 0

def test_deposit_increases_balance():
    acct = funded_wallet(cents=50_00)
    assert balance(acct) == 50_00

def test_transfer_happy_path():
    alice, bob = funded_wallet(), make_account("Bob Wallet")
    r = client.post("/transfers", json={"from_account_id": alice,
                    "to_account_id": bob, "amount_cents": 30_00})
    assert r.status_code == 201, r.text
    assert balance(alice) == 70_00 and balance(bob) == 30_00

def test_unbalanced_journal_entry_rejected():
    a, b = make_account("A"), make_account("B")
    r = client.post("/journal-entries", json={"description": "bad", "lines": [
        {"account_id": a, "debit_cents": 100}, {"account_id": b, "credit_cents": 99}]})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "unbalanced_entry"

def test_balanced_journal_entry_accepted():
    cash = make_account("Cash", "asset"); equity = make_account("Owner Equity", "equity")
    r = client.post("/journal-entries", json={"description": "capital in", "lines": [
        {"account_id": cash, "debit_cents": 500_00},
        {"account_id": equity, "credit_cents": 500_00}]})
    assert r.status_code == 201, r.text
    assert balance(cash) == 500_00 and balance(equity) == 500_00

def test_idempotency_replay_returns_original_no_double_pay():
    alice, bob = funded_wallet(), make_account("Bob Wallet")
    payload = {"from_account_id": alice, "to_account_id": bob, "amount_cents": 25_00}
    first = client.post("/transfers", json=payload, headers={"Idempotency-Key": "pay-1"})
    second = client.post("/transfers", json=payload, headers={"Idempotency-Key": "pay-1"})
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert balance(bob) == 25_00  # paid once, not twice

def test_idempotency_conflict_different_payload():
    alice, bob = funded_wallet(), make_account("Bob Wallet")
    client.post("/transfers", headers={"Idempotency-Key": "pay-2"},
                json={"from_account_id": alice, "to_account_id": bob, "amount_cents": 10_00})
    r = client.post("/transfers", headers={"Idempotency-Key": "pay-2"},
                    json={"from_account_id": alice, "to_account_id": bob, "amount_cents": 99_00})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "idempotency_conflict"

def test_insufficient_funds_rejected():
    alice, bob = funded_wallet(cents=5_00), make_account("Bob Wallet")
    r = client.post("/transfers", json={"from_account_id": alice,
                    "to_account_id": bob, "amount_cents": 6_00})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "insufficient_funds"
    assert balance(alice) == 5_00

def test_reversal_restores_balances_and_cannot_reverse_twice():
    alice, bob = funded_wallet(), make_account("Bob Wallet")
    entry = client.post("/transfers", json={"from_account_id": alice,
                        "to_account_id": bob, "amount_cents": 40_00}).json()
    r = client.post(f"/journal-entries/{entry['id']}/reverse")
    assert r.status_code == 201, r.text
    assert balance(alice) == 100_00 and balance(bob) == 0
    assert client.post(f"/journal-entries/{entry['id']}/reverse").status_code == 409

def test_trial_balance_nets_zero():
    alice, bob = funded_wallet(), make_account("Bob Wallet")
    client.post("/transfers", json={"from_account_id": alice,
                "to_account_id": bob, "amount_cents": 33_33})
    tb = client.get("/trial-balance").json()
    assert tb["balanced"] is True and tb["net_cents"] == 0
    assert tb["total_debits_cents"] == tb["total_credits_cents"] > 0

def test_transaction_history():
    alice, bob = funded_wallet(), make_account("Bob Wallet")
    client.post("/transfers", json={"from_account_id": alice,
                "to_account_id": bob, "amount_cents": 10_00})
    history = client.get(f"/accounts/{bob}/transactions").json()
    assert len(history) == 1 and history[0]["credit_cents"] == 10_00

def test_same_account_transfer_rejected():
    alice = funded_wallet()
    r = client.post("/transfers", json={"from_account_id": alice,
                    "to_account_id": alice, "amount_cents": 1_00})
    assert r.status_code == 422

def test_unknown_account_404_and_negative_amount_422():
    assert client.get("/accounts/9999/balance").status_code == 404
    alice = funded_wallet()
    r = client.post("/deposits", json={"account_id": alice, "amount_cents": -5})
    assert r.status_code == 422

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
    # App-style tabs: one grouped page at a time, hash-routed.
    for tab in ("overview", "cashflow", "budgets", "import", "ask"):
        assert f'id="tab-{tab}"' in r.text
        assert f'id="panel-{tab}"' in r.text
        assert f'data-tab-panel="{tab}"' in r.text
    assert 'role="tablist"' in r.text and "hashchange" in r.text
    # Budgets and goals share the planning tab; balance chart is on overview.
    budgets_panel = r.text.split('id="panel-budgets"', 1)[1].split('id="panel-ask"', 1)[0]
    assert 'id="sec-budgets"' in budgets_panel and 'id="sec-goals"' in budgets_panel
    overview_panel = r.text.split('id="panel-overview"', 1)[1].split('id="panel-cashflow"', 1)[0]
    assert 'id="balance-chart"' in overview_panel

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

# --- Analytics -----------------------------------------------------------

def seed_analytics():
    """Two months: wages in, rent out, one internal savings->everyday move."""
    savings = make_account("Savings", "asset")
    everyday = make_account("Everyday", "asset")
    wages = make_account("Wages", "revenue")
    rent = make_account("Rent", "expense")
    def entry(desc, vd, lines):
        r = client.post("/journal-entries", json={
            "description": desc, "value_date": vd,
            "lines": [{"account_id": a, "debit_cents": d, "credit_cents": c}
                      for a, d, c in lines]})
        assert r.status_code == 201, r.text
        return r.json()
    entry("Jan wages", "2026-01-15", [(savings, 3000_00, 0), (wages, 0, 3000_00)])
    entry("Jan rent", "2026-01-20", [(rent, 900_00, 0), (savings, 0, 900_00)])
    entry("Move to everyday", "2026-01-25", [(everyday, 500_00, 0), (savings, 0, 500_00)])
    entry("Feb wages", "2026-02-15", [(savings, 3000_00, 0), (wages, 0, 3000_00)])
    entry("Feb rent", "2026-02-20", [(rent, 900_00, 0), (savings, 0, 900_00)])
    return savings, everyday, wages, rent

def test_analytics_cashflow_monthly():
    seed_analytics()
    months = client.get("/analytics/cashflow").json()["months"]
    assert [m["month"] for m in months] == ["2026-01", "2026-02"]
    jan, feb = months
    assert jan["income_cents"] == 3000_00 and jan["out_cents"] == 900_00
    assert jan["internal_transfers_cents"] == 500_00
    assert jan["net_cents"] == 2100_00 and jan["entry_count"] == 3
    assert jan["total_debits_cents"] == jan["total_credits_cents"] == 4400_00
    assert feb["income_cents"] == 3000_00 and feb["internal_transfers_cents"] == 0

def test_analytics_summary():
    seed_analytics()
    s = client.get("/analytics/summary").json()
    assert s["total_income_cents"] == 6000_00
    assert s["total_out_cents"] == 1800_00
    assert s["net_cents"] == 4200_00
    assert s["savings_rate_bps"] == 7000  # 70.00%
    assert s["net_position_cents"] == 4200_00  # savings 3700 + everyday 500
    assert s["transaction_count"] == 5
    assert s["average_transfer_cents"] == 500_00
    assert s["largest_transactions"][0]["amount_cents"] == 3000_00
    assert s["period"] == {"from": "2026-01-15", "to": "2026-02-20"}

def test_analytics_balance_history():
    savings, everyday, wages, rent = seed_analytics()
    data = client.get("/analytics/balance-history").json()["accounts"]
    by_name = {a["name"]: a for a in data}
    pts = by_name["Savings"]["points"]
    assert [p["balance_cents"] for p in pts] == [3000_00, 2100_00, 1600_00, 4600_00, 3700_00]
    assert by_name["Savings"]["current_balance_cents"] == 3700_00
    assert by_name["Everyday"]["points"][-1]["balance_cents"] == 500_00
    one = client.get(f"/analytics/balance-history?account_id={savings}").json()["accounts"]
    assert len(one) == 1 and one[0]["account_id"] == savings
    assert client.get("/analytics/balance-history?account_id=9999").status_code == 404

def test_analytics_empty_ledger():
    assert client.get("/analytics/cashflow").json()["months"] == []
    s = client.get("/analytics/summary").json()
    assert s["total_income_cents"] == 0 and s["savings_rate_bps"] == 0
    assert s["transaction_count"] == 0 and s["period"] is None
    assert client.get("/analytics/balance-history").json()["accounts"] == []

def test_value_date_defaults_and_round_trips():
    a, b = make_account("A", "asset"), make_account("B", "equity")
    r = client.post("/journal-entries", json={"description": "backdated",
        "value_date": "2025-12-01",
        "lines": [{"account_id": a, "debit_cents": 100},
                  {"account_id": b, "credit_cents": 100}]})
    assert r.json()["value_date"] == "2025-12-01"
    r2 = client.post("/deposits", json={"account_id": make_account("Wallet"),
                                        "amount_cents": 500})
    assert r2.json()["value_date"] is not None

"""Budgets & goals tests. All fixture data invented."""
import os, tempfile
os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/test.db")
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

CSV = """\
05/01/2026,2500.00,Salary ACME EXAMPLE PTY WAGES,2500.00
06/01/2026,-120.45,WOOLWORTHS 9999 EXAMPLETOWN,2379.55
07/01/2026,-65.00,BP EXAMPLE FUEL STOP,2314.55
06/02/2026,-200.00,WOOLWORTHS 9999 EXAMPLETOWN,2114.55
"""

def seed():
    r = client.post("/import/csv",
                    files={"file": ("x.csv", CSV.encode(), "text/csv")})
    assert r.status_code == 200, r.text

def test_budget_progress_under_near_overshoot():
    seed()
    b = client.post("/budgets", json={"category": "Groceries",
                    "month": "2026-01", "limit_cents": 150_00}).json()
    assert b["actual_cents"] == 120_45
    assert b["remaining_cents"] == 29_55
    assert b["status"] == "near"  # 80.3% used
    assert b["pct_bps"] == 8030

    b2 = client.post("/budgets", json={"category": "Fuel",
                     "month": "2026-01", "limit_cents": 200_00}).json()
    assert b2["actual_cents"] == 65_00 and b2["status"] == "under"

    # February groceries $200 against a $150 limit = overshoot.
    b3 = client.post("/budgets", json={"category": "Groceries",
                     "month": "2026-02", "limit_cents": 150_00}).json()
    assert b3["actual_cents"] == 200_00 and b3["status"] == "overshoot"
    assert b3["remaining_cents"] == -50_00

def test_budget_upsert_list_delete_and_validation():
    seed()
    client.post("/budgets", json={"category": "Groceries",
                "month": "2026-01", "limit_cents": 100_00})
    again = client.post("/budgets", json={"category": "Groceries",
                        "month": "2026-01", "limit_cents": 300_00}).json()
    assert again["limit_cents"] == 300_00  # updated, not duplicated
    assert len(client.get("/budgets?month=2026-01").json()) == 1
    assert client.post("/budgets", json={"category": "X", "month": "2026-13",
                       "limit_cents": 1}).status_code == 422
    bid = again["id"]
    assert client.delete(f"/budgets/{bid}").status_code == 204
    assert client.get("/budgets").json() == []
    assert client.delete("/budgets/9999").status_code == 404

def test_goal_progress_contributions_and_per_fortnight():
    g = client.post("/goals", json={"name": "Laptop", "target_cents": 2000_00,
                    "saved_cents": 500_00, "deadline": "2027-02-28"}).json()
    assert g["saved_cents"] == 500_00 and g["remaining_cents"] == 1500_00
    assert g["pct_bps"] == 2500 and g["reached"] is False
    assert g["required_per_fortnight_cents"] > 0
    assert g["days_left"] is not None

    g2 = client.post(f"/goals/{g['id']}/contributions",
                     json={"amount_cents": 1500_00}).json()
    assert g2["reached"] is True and g2["remaining_cents"] == 0
    assert g2["required_per_fortnight_cents"] == 0
    assert client.post("/goals/9999/contributions",
                       json={"amount_cents": 1}).status_code == 404

def test_goal_linked_account_balance_counts():
    seed()
    accounts = client.get("/accounts").json()
    bank = next(a for a in accounts if a["name"] == "Bank Account")
    g = client.post("/goals", json={"name": "Buffer", "target_cents": 5000_00,
                    "account_id": bank["id"]}).json()
    assert g["linked_balance_cents"] == 2114_55
    assert g["saved_cents"] == 2114_55

def test_example_goal_labelled_and_idempotent():
    g = client.post("/goals/example").json()
    assert g["is_example"] is True
    assert g["target_cents"] == 13_000_00
    assert g["deadline"] == "2027-02-28"
    again = client.post("/goals/example").json()
    assert again["id"] == g["id"]
    assert len(client.get("/goals").json()) == 1

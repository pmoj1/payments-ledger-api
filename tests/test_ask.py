"""Local Q&A tests — deterministic layer, invented fixture data.
OLLAMA_HOST is unset in tests, so no model is ever contacted."""
import os, tempfile
os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/test.db")
os.environ.pop("OLLAMA_HOST", None)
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
    client.post("/import/csv", files={"file": ("x.csv", CSV.encode(), "text/csv")})
    client.post("/budgets", json={"category": "Groceries",
                "month": "2026-02", "limit_cents": 150_00})
    client.post("/goals/example")

def ask(q):
    r = client.post("/ask", json={"question": q})
    assert r.status_code == 200, r.text
    return r.json()

def test_ask_balance():
    seed()
    body = ask("What is my balance?")
    assert body["figures"]["net_position_cents"] == 2114_55
    assert "$2,114.55" in body["answer"]
    assert body["engine"] == "deterministic-local"
    assert body["ollama_used"] is False
    assert "no cloud AI" in body["basis"]

def test_ask_category_spending_by_month():
    seed()
    body = ask("How much did I spend on groceries in January 2026?")
    assert body["figures"] == {"category": "Groceries", "month": "2026-01",
                               "spent_cents": 120_45}
    assert body["source_entries"] == 1

def test_ask_income_and_total_spending():
    seed()
    assert ask("What was my income in January 2026?")["figures"]["income_cents"] == 2500_00
    body = ask("How much did I spend in February 2026?")
    assert body["figures"]["out_cents"] == 200_00
    assert body["figures"]["net_cents"] == -200_00

def test_ask_budget_and_goal():
    seed()
    body = ask("Am I over budget?")
    assert "overshoot" in body["answer"]
    assert body["figures"]["budgets"][0]["actual_cents"] == 200_00
    goal = ask("How is my tuition goal going?")
    assert "$13,000.00" in goal["answer"] and "example" in goal["answer"]
    assert "per fortnight" in goal["answer"]

def test_ask_largest_and_forecast():
    seed()
    body = ask("What was my largest transaction?")
    assert body["figures"]["largest"][0]["amount_cents"] == 2500_00
    fc = ask("Forecast my next 3 months")
    assert "projected_3_months_cents" in fc["figures"]
    assert "not financial advice" in fc["answer"]

def test_ask_empty_ledger_and_fallback():
    body = ask("What is my balance?")
    assert "empty" in body["answer"] and body["source_entries"] == 0
    seed()
    fb = ask("Tell me a joke about accounting")
    assert "I answer from your ledger data" in fb["answer"]

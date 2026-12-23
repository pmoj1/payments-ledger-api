"""CommBank CSV import tests. Fixture data is invented for these
tests — no real statement data anywhere in this file."""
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

# Invented NetBank-style export: no header, DD/MM/YYYY, signed amounts,
# running balance. Two months so analytics grouping is exercised.
SAMPLE_CSV = """\
05/01/2026,2500.00,Salary ACME EXAMPLE PTY WAGES,2500.00
06/01/2026,-120.45,WOOLWORTHS 9999 EXAMPLETOWN,2379.55
07/01/2026,-65.00,BP EXAMPLE FUEL STOP,2314.55
08/01/2026,-400.00,Transfer to xx0000 CommBank app Savings,1914.55
09/01/2026,-95.30,TELSTRA BILL PAYMENT,1819.25
10/01/2026,-5.00,Monthly account keeping fee,1814.25
11/01/2026,-33.10,EXAMPLE CAFE,1781.15
05/02/2026,2500.00,Salary ACME EXAMPLE PTY WAGES,4281.15
06/02/2026,12.34,Credit Interest,4293.49
07/02/2026,400.00,Transfer from xx0000 CommBank app,4693.49
"""

def upload(csv_text, name="export.csv"):
    return client.post("/import/csv",
                       files={"file": (name, csv_text.encode(), "text/csv")})

def accounts_by_name():
    tb = client.get("/trial-balance").json()
    return tb, {a["name"]: a for a in tb["accounts"]}

def test_import_posts_balanced_entries_and_categorises():
    r = upload(SAMPLE_CSV)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["imported"] == 10
    assert body["skipped_duplicates"] == 0
    assert body["errors"] == 0
    assert body["period"] == {"from": "2026-01-05", "to": "2026-02-07"}
    assert body["by_category"] == {
        "Employer Wages": 2, "Groceries": 1, "Fuel": 1,
        "Internal Transfer Clearing": 2, "Bills & Utilities": 1,
        "Bank Fees": 1, "Uncategorized": 1, "Interest Income": 1}
    assert "Bank Account" in body["accounts_created"]

    tb, accts = accounts_by_name()
    assert tb["balanced"] is True and tb["net_cents"] == 0
    # Bank balance matches the export's final running balance exactly.
    assert accts["Bank Account"]["balance_cents"] == 4693_49
    assert accts["Employer Wages"]["balance_cents"] == 5000_00
    assert accts["Groceries"]["balance_cents"] == 120_45
    assert accts["Fuel"]["balance_cents"] == 65_00
    assert accts["Internal Transfer Clearing"]["balance_cents"] == 0
    entries = client.get("/journal-entries?limit=100").json()
    assert len(entries) == 10
    assert entries[0]["value_date"] == "2026-01-05"
    assert all(sum(l["debit_cents"] for l in e["lines"]) ==
               sum(l["credit_cents"] for l in e["lines"]) for e in entries)

def test_reimport_same_file_imports_zero_new():
    assert upload(SAMPLE_CSV).json()["imported"] == 10
    again = upload(SAMPLE_CSV).json()
    assert again["imported"] == 0
    assert again["skipped_duplicates"] == 10
    assert again["errors"] == 0
    # Overlapping export: 10 known rows + 1 new row imports only the new.
    overlap = SAMPLE_CSV + "08/02/2026,-20.00,COLES EXAMPLE,4673.49\n"
    body = upload(overlap).json()
    assert body["imported"] == 1 and body["skipped_duplicates"] == 10
    _, accts = accounts_by_name()
    assert accts["Bank Account"]["balance_cents"] == 4673_49

def test_malformed_rows_reported_without_failing_file():
    messy = """\
05/01/2026,100.00,Salary EXAMPLE WAGES,100.00
not-a-date,-10.00,BROKEN DATE ROW,90.00
06/01/2026,banana,BROKEN AMOUNT ROW,90.00
07/01/2026,0.00,ZERO AMOUNT ROW,90.00
08/01/2026,-25.50
09/01/2026,-40.00,WOOLWORTHS EXAMPLE,60.00
"""
    r = upload(messy)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["imported"] == 2
    assert body["errors"] == 4
    assert [e["row"] for e in body["error_rows"]] == [2, 3, 4, 5]
    _, accts = accounts_by_name()
    assert accts["Bank Account"]["balance_cents"] == 60_00

def test_header_variant_and_debit_credit_columns():
    headed = """\
Date,Description,Debit,Credit,Balance
05/01/2026,Salary EXAMPLE WAGES,,1000.00,1000.00
06/01/2026,COLES EXAMPLE,50.25,,949.75
"""
    body = upload(headed).json()
    assert body["imported"] == 2 and body["errors"] == 0
    _, accts = accounts_by_name()
    assert accts["Bank Account"]["balance_cents"] == 949_75
    assert accts["Groceries"]["balance_cents"] == 50_25

def test_analytics_reflect_imports():
    upload(SAMPLE_CSV)
    months = client.get("/analytics/cashflow").json()["months"]
    assert [m["month"] for m in months] == ["2026-01", "2026-02"]
    jan, feb = months
    assert jan["income_cents"] == 2500_00
    # Jan expenses: groceries + fuel + bill + fee + cafe (transfer excluded)
    assert jan["out_cents"] == 120_45 + 65_00 + 95_30 + 5_00 + 33_10
    assert jan["internal_transfers_cents"] == 400_00
    assert jan["net_cents"] == jan["income_cents"] - jan["out_cents"]
    assert feb["income_cents"] == 2500_00 + 12_34
    assert feb["out_cents"] == 0
    assert feb["internal_transfers_cents"] == 400_00

    s = client.get("/analytics/summary").json()
    assert s["total_income_cents"] == 5012_34
    assert s["transaction_count"] == 10
    assert s["period"] == {"from": "2026-01-05", "to": "2026-02-07"}

def test_empty_and_oversized_uploads_rejected():
    assert upload("").status_code == 422
    big = "05/01/2026,1.00,X,1.00\n" * 300_000
    assert upload(big).status_code == 413

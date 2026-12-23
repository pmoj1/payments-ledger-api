"""Auth + PWA tests. Password is a test-only fixture value."""
import os, tempfile
os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/test.db")
import pytest
from fastapi.testclient import TestClient
from app import auth
from app.main import app
from app.database import Base, engine

TEST_PASSWORD = "test-only-password-123"

@pytest.fixture(autouse=True)
def clean_db(monkeypatch):
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    monkeypatch.delenv("LEDGER_PASSWORD_HASH", raising=False)
    yield

@pytest.fixture()
def locked(monkeypatch):
    monkeypatch.setenv("LEDGER_PASSWORD_HASH", auth.hash_password(TEST_PASSWORD))
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret")
    return TestClient(app, follow_redirects=False)

def test_open_when_no_password_configured():
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    assert client.get("/accounts").status_code == 200

def test_unauth_api_401_dashboard_redirects(locked):
    assert locked.get("/health").status_code == 200
    r = locked.get("/accounts")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthenticated"
    assert locked.post("/ask", json={"question": "balance?"}).status_code == 401
    r = locked.get("/dashboard")
    assert r.status_code == 303 and r.headers["location"] == "/login"

def test_login_flow_wrong_then_right(locked):
    bad = locked.post("/login", data={"password": "wrong-password"})
    assert bad.status_code == 303 and "error" in bad.headers["location"]
    assert locked.get("/accounts").status_code == 401

    ok = locked.post("/login", data={"password": TEST_PASSWORD})
    assert ok.status_code == 303 and ok.headers["location"] == "/dashboard"
    cookie = ok.headers["set-cookie"]
    assert "ledger_session=" in cookie and "HttpOnly" in cookie
    # Session cookie now authorises API + dashboard.
    assert locked.get("/accounts").status_code == 200
    assert locked.get("/dashboard").status_code == 200

def test_forged_session_rejected(locked):
    locked.cookies.set("ledger_session", "9999999999.deadbeef")
    assert locked.get("/accounts").status_code == 401

def test_pwa_shell_public_but_data_protected(locked):
    manifest = locked.get("/manifest.json")
    assert manifest.status_code == 200
    assert manifest.json()["name"] == "Payments Ledger"
    assert manifest.json()["theme_color"] == "#2563eb"
    sw = locked.get("/sw.js")
    assert sw.status_code == 200
    assert "never" in sw.text and "/analytics" not in sw.text.split("SHELL =")[1].split("]")[0]
    assert locked.get("/icons/icon-192.png").status_code == 200
    assert locked.get("/icons/../main.py").status_code in (401, 404)
    login = locked.get("/login")
    assert login.status_code == 200 and "Sign in" in login.text

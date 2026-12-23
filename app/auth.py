"""Single-user auth for private deployment.

Enabled only when LEDGER_PASSWORD_HASH is set (pbkdf2_sha256 format
from scripts/hash_password.py). Without it the app runs open for
local development — never deploy publicly in that state; DEPLOY.md
makes setting the secret a required step.

Sessions are HMAC-signed expiry tokens in an httpOnly cookie.
SESSION_SECRET signs them; if unset it is derived from the password
hash so sessions still cannot be forged without server secrets.
"""
import base64
import hashlib
import hmac
import os
import secrets
import time

COOKIE_NAME = "ledger_session"
SESSION_DAYS = 30
PUBLIC_PATHS = {"/health", "/login", "/manifest.json", "/sw.js",
                "/favicon.ico"}
PUBLIC_PREFIXES = ("/icons/",)


def auth_enabled() -> bool:
    return bool(os.environ.get("LEDGER_PASSWORD_HASH"))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)
    return "pbkdf2_sha256$600000${}${}".format(
        base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password: str) -> bool:
    stored = os.environ.get("LEDGER_PASSWORD_HASH", "")
    try:
        scheme, iterations, salt_b64, digest_b64 = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(),
            base64.b64decode(salt_b64), int(iterations))
        return hmac.compare_digest(base64.b64encode(digest).decode(), digest_b64)
    except (ValueError, TypeError):
        return False


def _secret() -> bytes:
    secret = os.environ.get("SESSION_SECRET") or \
        os.environ.get("LEDGER_PASSWORD_HASH", "")
    return hashlib.sha256(("ledger-session:" + secret).encode()).digest()


def make_session_token(now: int | None = None) -> str:
    expiry = int(now or time.time()) + SESSION_DAYS * 86400
    payload = str(expiry)
    sig = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def valid_session(token: str | None, now: int | None = None) -> bool:
    if not token or "." not in token:
        return False
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return False
    try:
        return int(payload) > int(now or time.time())
    except ValueError:
        return False


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)

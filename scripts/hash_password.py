#!/usr/bin/env python3
"""Generate LEDGER_PASSWORD_HASH for private deployment.

Run locally, type a password (never echoed), paste the printed hash
into `fly secrets set` or your host's secret store. The password
itself is never stored anywhere.
"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.auth import hash_password

if __name__ == "__main__":
    password = getpass.getpass("Ledger password: ")
    if len(password) < 12:
        sys.exit("Use at least 12 characters — this guards your money data.")
    if password != getpass.getpass("Again: "):
        sys.exit("Passwords did not match.")
    print(hash_password(password))

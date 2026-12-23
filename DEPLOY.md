# Private deployment — Fly.io + iPhone PWA

Goal: the ledger reachable from Jaydeane's iPhone anywhere, behind a
password, costing $0 on Fly's free allowance. **Not deployed yet** —
everything is prepared and verified locally; the steps below are the
deployment, and one step (the Fly token) only Jaydeane can do.

## What protects it

- Single-user password login (`LEDGER_PASSWORD_HASH`, PBKDF2).
  All API and dashboard routes require the session cookie
  (httpOnly, SameSite=Lax, Secure over HTTPS, 30 days). Only
  `/health`, `/login` and the PWA shell (manifest/icons/service
  worker) are public. The service worker caches the shell only —
  never API or financial data.
- **Never deploy without `LEDGER_PASSWORD_HASH` set.** Without it
  the app runs open (local-dev mode). Set secrets before first boot
  traffic, and verify `/dashboard` redirects to `/login` logged out.
- HTTPS is forced by Fly. SQLite lives on a persistent volume
  (`/data/ledger.db`), single machine in Sydney (`syd`).

## Cost expectation

$0: one shared-cpu-1x / 512MB machine that auto-stops when idle
(`min_machines_running = 0`), plus a small volume, inside Fly's
free allowance as previously established for AtlasIQ. First request
after idle cold-starts in a few seconds. No card should be charged;
if Fly asks for a card or shows a non-zero estimate, stop and check
before confirming.

## The one step only Jaydeane can do: Fly token

The AtlasIQ Fly token save previously did not register, so nothing
is deployed. Jaydeane: create/save a fresh Fly organisation token
into the secure entry (never paste it in chat), or run `fly auth
login` on the Mac. Once a working token/login exists, the rest is
mechanical.

## Deploy steps (once token/login works)

Run from this folder. Generate the password hash first — the
password is typed locally and never stored:

```
.venv/bin/python scripts/hash_password.py
```

Create the app and volume (name `payments-ledger` is proposed in
fly.toml — if taken, Fly will say so; pick e.g. `payments-ledger-jh`
and update fly.toml `app`):

```
fly launch --no-deploy --copy-config --region syd
```

```
fly volumes create ledger_data --region syd --size 1
```

Set secrets (paste the hash from the first step; SESSION_SECRET is
any long random string):

```
fly secrets set LEDGER_PASSWORD_HASH='pbkdf2_sha256$...' SESSION_SECRET='...'
```

Deploy:

```
fly deploy
```

Verify: open `https://payments-ledger.fly.dev/dashboard` logged out
(must redirect to `/login`), sign in, import a CSV, check budgets/
goals/ask. `fly logs` if anything 500s; `/health` must return ok.

## iPhone: Add to Home Screen

1. Open the deployed URL in Safari and sign in.
2. Share button → **Add to Home Screen** → name it Ledger.
3. It launches full-screen as a PWA (manifest + icons + theme
   colour are wired). Session cookie keeps it signed in 30 days.

## Notes

- Database: SQLite on the volume is right-sized for one user. The
  app also accepts a PostgreSQL `DATABASE_URL` if it ever outgrows
  that — set it as a secret instead of the fly.toml env value.
- Ollama Q&A stays local-only: leave `OLLAMA_HOST` unset on Fly;
  deterministic answers work everywhere.
- Backups: `fly ssh console` then copy `/data/ledger.db`, or use
  Fly volume snapshots. Do this before any schema-changing deploy.
- Dockerfile builds `python:3.12-slim`, installs requirements
  (including python-multipart for CSV upload), serves uvicorn on
  port 8000.

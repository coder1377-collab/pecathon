# DevPilot Backend (FastAPI)

Zero-budget, local-first FastAPI backend for **DevPilot**.

## Features
- **Real Auth & Per-User Token Wallets (`app/auth.py`, `app/db.py`)**: PBKDF2-SHA256 password hashing, HS256 JWT bearer auth, `users` & `token_ledger` SQLite tables, optional `ALLOWED_USER_EMAILS` invite list, and automatic token escrow + unused token refunds.
- **SQLite Append-Only Event Log (`app/db.py`, `app/event_bus.py`)**: Per-mission sequential event IDs (`seq`) with `Last-Event-ID` SSE replay & live pub/sub streaming.
- **Balanced Checkpoints (`app/orchestrator.py`)**:
  1. `PLAN-001`: User approves Shogun's plan & token escrow before repo edits.
  2. `SEC-GATE-001`: User approves security remediation if Shadow flags findings.
  3. `APP-001`: User approves final verified unified diff before completion.
- **Verified vs Claimed Enforcement**: `verified: true` is set only by backend Python code after executing real tests or deterministic secret scanners—never by the LLM.
- **Sandboxed Tools (`app/tools.py`)**: Copies `TARGET_REPO_PATH` into a fresh temp directory per mission, validates relative paths (blocks `../`), enforces command allowlist (`pytest`, `git diff`, `ls`, `cat`, and configured/detected `TEST_COMMAND`), strips secrets from subprocess env, truncates outputs (~3000 chars), and computes unified diffs.
- **Pluggable LLM Providers (`app/llm/`)**: `gemini` (`google-genai`), `groq` (OpenAI-compatible REST via `httpx`), automatic server-key fallback between `gemini` and `groq` on `429`/missing key, and optional zero-persistence **BYOK** via request headers (`X-LLM-Provider`, `X-LLM-Api-Key`, `X-LLM-Model`). (`mock` is retained for `pytest` offline verification.)

## Setup

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `backend/.env`:
- `LLM_PROVIDER=gemini` (or `groq`, or `mock` for offline tests)
- `GEMINI_API_KEY=...`, `GEMINI_MODEL=...`
- `GROQ_API_KEY=...`, `GROQ_MODEL=...`
- `AUTH_SECRET=...` (optional for local dev; recommended for deployment)
- `DEFAULT_USER_TOKENS=150000`
- `ALLOWED_USER_EMAILS=` (optional comma-separated invite allowlist)
- `TARGET_REPO_PATH=/absolute/path/to/your/repo`
- `TEST_COMMAND=...` (optional override, e.g. `pytest -x`, `npm test`, `npx vitest run`)

Default seeded operator account for local testing: `operator@devpilot.ai` / `temple-night-2026`.

## Run

```bash
cd backend
source .venv/bin/activate
uvicorn app.main:app --reload --port 8000
```

## Run Tests

```bash
cd backend
.venv/bin/pytest -v
```

## API Endpoints

- `GET /health`
- `POST /auth/signup`, `POST /auth/login`, `GET /auth/me`, `GET /auth/ledger`
- `GET /missions`
- `POST /missions` (`{ "title": "...", "objective": "..." }`, optional `X-LLM-Provider`, `X-LLM-Api-Key`, `X-LLM-Model` headers)
- `GET /missions/{id}/events` (SSE with `Last-Event-ID` support)
- `POST /missions/{id}/approval` (`{ "approvalId": "...", "decision": "approved" | "rejected", "notes": "..." }`)
- `POST /missions/{id}/clarification` (`{ "questionId": "...", "answer": "..." }`)
- `POST /missions/{id}/instructions` (`{ "instruction": "..." }`)
- `GET /missions/{id}/diff`

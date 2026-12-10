# Night Watch — Real-Time Fraud Rule Engine (RUET CSE Fest 2K27)

Real-time HTTP rule engine implementing `GET /health` and `POST /decide` for **Mission 01: Night Watch** (Byte City AI Hackathon, RUET CSE Fest 2K27).

## Tech Stack
- **Language & Runtime:** Python 3.11 (`asyncio`)
- **Web Framework:** FastAPI + Uvicorn (single-worker async event loop for race-free per-session state)
- **HTTP Client:** `httpx` (async LLM rule compilation)
- **Rule Compiler:** Hybrid exact-text cached LLM compiler (Gemini 2.5 Flash / Groq / OpenAI-compatible) with strict AST validation and deterministic fallback parser

## Architecture
- `app.py` — FastAPI server exposing `GET /health` and `POST /decide`.
- `models.py` — Strict request validation (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) and all contest enums.
- `features.py` — All 8 built-in facts (`account.balance`, `txn.hour`, `txn.geo_is_home`, `txn.amount_pct_of_monthly_avg`, `counterparty.*`) and all 45 expanded historical features (`f.*`) with exact inclusive `[t - W, t]` windows and Dhaka timezone handling.
- `rule_engine.py` — Strict JSON-typed AST evaluator (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any` with Unicode NFC lowercasing, `is_missing`), priority + code-point tie-breaking, `stop` flag handling, and multi-rule aggregation.
- `compiler.py` — Compiles natural-English rules from `SESSION_START` and `RULES_UPDATE` into validated ASTs in a single batched LLM call with exact-text caching (`0 ms` on repeated rule text).
- `session_manager.py` — Per-`session_id` isolation, out-of-order `seq` reassembly with `gap_timeout_ms` timers (`STALE_SEQ`), idempotency (`PAYLOAD_MISMATCH`), bank ledger (available balance, `HOLD` reservations, `ANALYST_VERDICT`, `INTERNAL` transfers, `FREEZE`, and Dhaka-hour `hold_capacity_per_hour`).

## Local Setup & Testing
```bash
pip install -r requirements.txt
export GEMINI_API_KEY="your-api-key"   # recommended for hidden nights
python3 test_night_watch.py            # runs Night 0 + all 9 scoring dimension tests
uvicorn app:app --host 0.0.0.0 --port 8000 --workers 1
```

## Deployment Notes
- **Always run with `--workers 1`** so all concurrent requests for a `session_id` share the same in-memory `SessionState` with zero race conditions.
- Supports one-click deployment on **Render** (`render.yaml`), **Railway**, **Fly.io**, or **Koyeb** (`Dockerfile`).
- Set `GEMINI_API_KEY` (Google AI Studio, `gemini-2.5-flash` with `thinkingBudget: 0` for <1s compilation) in your hosting environment variables.

## AI Models & Coding Assistants Used
- **Google Gemini** — Used for problem analysis, code architecture, implementation, test generation, and live natural-English rule compilation (`gemini-2.5-flash`) at runtime.

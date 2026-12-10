# Night Watch — RUET CSE Fest 2K27 preliminary

A real-time fraud rule engine for Byte City Bank. It has two endpoints, `GET /health` and `POST /decide`.

## How it works

| File | What it does |
|---|---|
| `main.py` | HTTP layer. For each `session_id` it puts events back into seq order, handles duplicates (`409 PAYLOAD_MISMATCH` when the payload differs), and handles the gap timeout (`config.gap_timeout_ms`): when a seq is missing for that long, the missing slots are given up and late copies of them get `409 STALE_SEQ`. |
| `validation.py` | All `400` errors, checked in this order: MALFORMED_JSON → MISSING_FIELD / INVALID_FIELD (envelope) → UNKNOWN_TYPE → timestamps → per-type fields. `main.py` then checks UNKNOWN_SESSION and UNKNOWN_ACCOUNT. |
| `engine.py` | Bank state for one night: balances, holds, hold capacity per hour, freezes, fraud payees and history. It also holds the built-in facts, every keyword-table feature (stored as data in `FEATURES`), the strict operators, rule evaluation and the decision pipeline from Problem Statement §10.2. |
| `compiler.py` | Turns English rule text into JSON rules through an OpenAI-compatible LLM. Each enabled rule is compiled on its own and in parallel. Results are cached by text, and compiling starts as soon as a ruleset arrives. Output is validated strictly and retried once. If the ruleset cannot be compiled within 7.2 s, the service answers `422 COMPILATION_FAILED`. |

Combining several matched rules is an assumption, because the spec doesn't say how. The most severe decision wins (DECLINE > HOLD > APPROVE), and reason codes are listed in evaluation order with duplicates and NONE removed. This logic is all in `engine.combine()`.

## Run

```
pip install -r requirements.txt
export LLM_BASE_URL=https://api.openai.com/v1 LLM_API_KEY=... LLM_MODEL=gpt-4.1 LLM_JSON_MODE=1
uvicorn main:app --port 8000 --workers 1
```

Optional: `RULE_CACHE_FILE=tests/night0_rules_cache.json` preloads compiled rules, which lets you test offline.

## Tests

```
python tests/test_engine.py                                     # engine unit checks
python tests/replay.py Night_Watch_Night_0.json http://127.0.0.1:8000
python tests/edge.py http://127.0.0.1:8000                      # idempotency, validation, gaps, concurrency
python tests/compile_check.py                                   # LLM translations vs expected JSON
```

## Deploy (Render, Docker runtime)

Use the Dockerfile in this repo. It runs one uvicorn worker on `$PORT`. Set `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` and `LLM_JSON_MODE` as environment variables in Render. Never commit keys.

## AI assistants used

- Claude Code (Anthropic): used for design, implementation and tests.
- At runtime, an LLM called through an OpenAI-compatible API translates rule text into JSON (set by `LLM_MODEL`).

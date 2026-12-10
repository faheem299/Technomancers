# Night Watch — RUET CSE Fest 2K27 preliminary

A real-time fraud rule engine for Byte City Bank. It has two endpoints, `GET /health` and `POST /decide`.

## How it works

| File | What it does |
|---|---|
| `main.py` | HTTP layer. For each `session_id` it puts events back into seq order, answers duplicates with the stored answer (`409 PAYLOAD_MISMATCH` when the payload differs; `received_at` is ignored for that), and handles the gap timeout (`config.gap_timeout_ms`): a missing seq is given up after that long and a late copy gets `409 STALE_SEQ`. Idle nights are evicted after 6 h. |
| `validation.py` | All `400` errors: MALFORMED_JSON, MISSING_FIELD, INVALID_FIELD, UNKNOWN_TYPE, then UNKNOWN_SESSION / UNKNOWN_ACCOUNT in `main.py`. An invalid event changes nothing and does not take its seq's turn. |
| `engine.py` | Bank state for one night: balances, holds, hold capacity per Dhaka hour, freezes, confirmed-fraud payees, history. Built-in facts, every keyword-table feature (as data in `FEATURES`), strict operators, the decision pipeline of Problem Statement §10.2. Rules only see the documented fields of each event type; undocumented extra fields are ignored. |
| `ruleparser.py` | **Deterministic, free translator** of the desk's spoken rules (Rule Language §1.7) into exact rules: outcome words, grouping (both/either/all of these/any one of these/N things/it is not the case that), boundaries, lists, typed values, and a feature-signature matcher (what is measured, event kinds, key, window, filter, whether the current event counts) that picks the one keyword that fits, or a missing fact when the table has none. |
| `compiler.py` | Per rule text: parser first. Only if the parser is not confident, a **free LLM** (Groq or Gemini free tier, any OpenAI-compatible endpoint) is asked, and the parser's outcome words override the LLM's. If the LLM is missing, rate-limited or slow, the parser's best guess is used. Results are cached by text. If some rules of a ruleset are readable they are applied and the ruleset is ACKed (an unreadable one is left out). Only when no enabled rule is a rule at all (e.g. "explain thermodynamics") does it answer `422 COMPILATION_FAILED` and keep the previous ruleset (or, on SESSION_START, no rules but the default), as Rule Language §1.8 says. Text with no outcome words is never sent to the LLM, so it cannot invent a rule. |

Combining several matched rules (organizers' clarification): the strictest decision wins (DECLINE > HOLD > APPROVE); reason codes come only from matched rules whose decision is the winning decision, in evaluation order, duplicates and NONE removed (`["NONE"]` if nothing is left). See `engine.combine()`.

## Run locally

```
pip install -r requirements.txt
uvicorn main:app --port 8000 --workers 1
```

No key is needed: the parser handles the desk's conventions on its own. To enable the free LLM fallback, set one or both:

```
export GROQ_API_KEY=gsk_...        # https://console.groq.com/keys
export GEMINI_API_KEY=AIza...      # https://aistudio.google.com/apikey
# optional, comma-separated, tried in interleaved order (groq 1, gemini 1, groq 2, ...)
export GROQ_MODELS=qwen/qwen3.8-27b,openai/gpt-oss-120b
export GEMINI_MODELS=gemini-3.5-flash-lite
```

A model that answers 404 is dropped from the router; 429/5xx cools it down (honouring Retry-After); each model has a sliding 60 s RPM/TPM cap (`LLM_RPM`, `LLM_TPM`; Groq defaults to 8000 TPM via `LLM_TPM_GROQ`), and at most `LLM_CONCURRENCY` (3) LLM calls run at once.

`GET /` returns only `{"status":"ok"}`; counters are shown only with `?token=<STATS_TOKEN>` if you set that variable.

Ordering: the grader sends an out-of-order wave concurrently (stagger ≤ 100 ms). A later seq waits up to `gap_timeout_ms` for the missing one; a test client that waits for each answer before sending the next will see the missing seq given up (409 STALE_SEQ), which is the spec's late-copy behaviour.

Hardening: `/docs`, `/redoc` and `/openapi.json` are disabled; every response carries `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Cache-Control: no-store`, `Strict-Transport-Security`, `Referrer-Policy: no-referrer`; request bodies over 2 MB (`MAX_BODY_BYTES`) are rejected while streaming, before parsing.

## Tests

```
python tests/test_parser.py                                   # 66 spoken rules -> exact compiled rules
python tests/test_edge.py                                     # validation, idempotency, gaps, rush, holds, verdicts, freeze, facts
python tests/test_compiler.py                                 # parser / LLM / fallback routing (LLM mocked)
python tests/test_paraphrases.py                              # 37 paraphrases of sum/max/device/payee features
python tests/test_router.py                                   # model router: 404 drop, 429 cooldown, RPM cap
python tests/replay.py tests/Night_Watch_Night_0.json         # Night 0, in-process
python tests/replay.py tests/Night_Watch_Night_0.json https://your-service   # against a deployment
```

## Deploy (Render, Docker runtime)

`render.yaml` is included (Blueprint). Or: New → Web Service → this repo → Runtime Docker → Health check path `/health`. Add `GROQ_API_KEY` / `GEMINI_API_KEY` as environment variables in the dashboard (never commit keys). Keep **one** instance and one worker: night state lives in memory.

Free instances that sleep when idle can miss the 8 s timeout on the first request after waking. Use a host that does not sleep, or ping `/health` every 5 minutes during the 48-hour evaluation (e.g. UptimeRobot).

## AI assistants used

- Claude Code (Anthropic): design, implementation and tests.
- At runtime, an optional free LLM (Groq / Gemini) is used only for rule texts the deterministic parser is not sure about.

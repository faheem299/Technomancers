"""
DUMMY SERVER — correct response shapes, no real logic.
Passes structure checks. Zero fraud detection.
Use this to verify deployment works before wiring real logic.

Run: uvicorn dummy_server:app --host 0.0.0.0 --port 8000
"""
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI()

# ─────────────────────────────────────────────
# ENDPOINT 1
# GET /health
# Grader calls this first. Must return 200 within 90s.
# ─────────────────────────────────────────────
@app.get("/health")
async def health():
    return {"status": "ok"}


# ─────────────────────────────────────────────
# ENDPOINT 2
# POST /decide
# Every single event type hits this one route.
# Body always has: session_id, seq, type, ts, received_at
# Response depends on event type (see below).
# ─────────────────────────────────────────────
@app.post("/decide")
async def decide(request: Request):
    try:
        body = await request.json()
    except Exception:
        # Body is not valid JSON
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    etype = body.get("type")

    # ── Error responses (400 / 409 / 422) ─────────────────
    # These are returned when input is invalid.
    # The grader expects EXACTLY these codes in these situations.
    #
    # 400 MALFORMED_JSON   – body not valid JSON / not object
    # 400 MISSING_FIELD    – required field absent or null
    # 400 INVALID_FIELD    – wrong type or impossible value
    # 400 UNKNOWN_TYPE     – type not in known list
    # 400 UNKNOWN_SESSION  – session_id never had SESSION_START
    # 400 UNKNOWN_ACCOUNT  – account_id not in config.accounts
    # 409 PAYLOAD_MISMATCH – same seq, different payload
    # 409 STALE_SEQ        – night already moved past this seq
    # 422 COMPILATION_FAILED – couldn't parse English rules
    #
    # Example:
    # return JSONResponse(status_code=400, content={"error": "MISSING_FIELD"})

    # ── Route by event type ────────────────────────────────

    if etype == "SESSION_START":
        return _ack_response()
        # Real behavior:
        # - Initialize session state (balances, holds, etc.)
        # - Compile the English rules in config.rules
        # - If compilation fails → 422 COMPILATION_FAILED

    if etype == "SESSION_END":
        return _ack_response()
        # Real behavior: mark session as ended, clean up

    if etype == "RULES_UPDATE":
        return _ack_response()
        # Real behavior:
        # - Compile new ruleset from rules.rules[*].text
        # - Replace live ruleset (old one stays if compile fails)
        # - 422 COMPILATION_FAILED if can't parse

    if etype == "LOGIN":
        return _ack_response()
        # Non-money event. Always ACK. Add to history for feature computation.

    if etype == "SIM_SWAP":
        return _ack_response()
        # Non-money event. Always ACK. Used by f.mins_since_sim_swap.

    if etype == "DEVICE_CHANGE":
        return _ack_response()
        # Non-money event. Always ACK. Used by f.mins_since_device_change.

    if etype == "PASSWORD_RESET":
        return _ack_response()
        # Non-money event. Always ACK. Used by f.mins_since_reset.

    if etype == "BENEFICIARY_ADD":
        return _ack_response()
        # Non-money event. Always ACK. Used by counterparty.mins_since_beneficiary_add.

    if etype == "ANALYST_VERDICT":
        return _ack_response()
        # Non-money event. Always ACK.
        # Real behavior:
        # - Look up held event at ref_seq
        # - FRAUD verdict → release hold, mark payee as confirmed fraudster
        # - LEGIT verdict → capture hold, credit receiver if INTERNAL transfer

    # ── Money IN events ────────────────────────────────────
    # Always APPROVE. No rules evaluated. Amount credited.

    if etype == "SALARY_CREDIT":
        account_id = body.get("account_id", "A-000")
        amount = body.get("amount", 0)
        return _money_in_response(account_id, amount, dummy_balance=99999)

    if etype == "REMITTANCE_IN":
        account_id = body.get("account_id", "A-000")
        amount = body.get("amount", 0)
        return _money_in_response(account_id, amount, dummy_balance=99999)

    # ── Money OUT events ───────────────────────────────────
    # Go through the full 7-step pipeline.
    # Return APPROVE / HOLD / DECLINE with reason_codes, matched_rules, facts.

    if etype == "TRANSFER":
        account_id = body.get("account_id", "A-000")
        amount = body.get("amount", 0)
        return _money_out_response(account_id, amount)
        # Real pipeline:
        # 1. Frozen? → DECLINE ACCOUNT_FROZEN
        # 2. Balance < amount? → DECLINE INSUFFICIENT_FUNDS
        # 3. Run rules (priority order, English → compiled)
        # 4. HOLD + capacity full? → APPROVE HOLD_CAPACITY_EXCEEDED
        # 5. DECLINE + freeze=true? → freeze account, add FREEZE action
        # 6. Apply debit/hold, return balance_after + facts

    if etype == "MFS_CASHOUT":
        account_id = body.get("account_id", "A-000")
        amount = body.get("amount", 0)
        return _money_out_response(account_id, amount)

    if etype == "CARD_TXN":
        account_id = body.get("account_id", "A-000")
        amount = body.get("amount", 0)
        return _money_out_response(account_id, amount)

    if etype == "BILL_PAY":
        account_id = body.get("account_id", "A-000")
        amount = body.get("amount", 0)
        return _money_out_response(account_id, amount)

    # Unknown type
    return JSONResponse(status_code=400, content={"error": "UNKNOWN_TYPE"})


# ─────────────────────────────────────────────
# RESPONSE SHAPES
# ─────────────────────────────────────────────

def _ack_response():
    """
    Correct response for ALL non-money events:
    SESSION_START, SESSION_END, RULES_UPDATE,
    LOGIN, SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET,
    BENEFICIARY_ADD, ANALYST_VERDICT
    """
    return JSONResponse(status_code=200, content={
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
        # balance_after: omit for non-money events
        # facts: may omit for events that don't reach rule engine
        # explanation: only required on money events
    })


def _money_in_response(account_id: str, amount: int, dummy_balance: int):
    """
    Money IN (SALARY_CREDIT, REMITTANCE_IN):
    Always APPROVE, no rules, credit the amount.
    """
    return JSONResponse(status_code=200, content={
        "decision": "APPROVE",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
        "balance_after": dummy_balance,  # real: previous_balance + amount
        "facts": {},                      # no rules evaluated
        "explanation": f"Salary/remittance credited {amount} Taka.",
    })


def _money_out_response(account_id: str, amount: int):
    """
    Money OUT (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY):
    Runs through the full rule pipeline.
    Dummy: always APPROVE with no matched rules.
    """
    return JSONResponse(status_code=200, content={
        "decision": "APPROVE",           # real: APPROVE / HOLD / DECLINE
        "reason_codes": ["NONE"],        # real: fraud family or system code
        "matched_rules": [],             # real: rule ids that matched, in eval order
        "actions": [],                   # real: [{"type":"FREEZE","account_id":"A-..."}] or []
        "balance_after": 99999,          # real: balance after debit/hold/decline
        "facts": {
            # real: every fact that an enabled rule reads, null if missing
            # e.g.:
            # "f.mins_since_sim_swap": None,
            # "counterparty.is_new": True,
            # "f.out_count_10m": 0,
            # "f.failed_logins_45m": 0,
        },
        "explanation": "Dummy: approved with no rules evaluated.",
    })

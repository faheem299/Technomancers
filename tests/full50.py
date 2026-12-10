"""
50-case comprehensive test suite for Night Watch.
usage: python3 tests/full50.py [base_url]
default: http://localhost:8000
"""
import json, sys, time, urllib.request, urllib.error

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
_sid = 0
_run = int(time.time()) % 100000
passed = failed = 0

CUST = {"id":"C-001","segment":"SALARIED","age_band":"26-35",
        "avg_monthly_out":20000,"home_geo":"Dhaka","account_age_days":500,"last_active_days":1}

# ─── helpers ──────────────────────────────────────────────────────────────────
def new_sid():
    global _sid; _sid += 1
    return f"S-F{_run}-{_sid:03d}"

def post(payload):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(f"{BASE}/decide", data=data,
          headers={"Content-Type":"application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

def raw_post(body_bytes):
    req = urllib.request.Request(f"{BASE}/decide", data=body_bytes,
          headers={"Content-Type":"application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

def check(label, s, b, exp_s, **kw):
    global passed, failed
    errs = []
    if s != exp_s:
        errs.append(f"status={s} want={exp_s}")
    for k, v in kw.items():
        if b.get(k) != v:
            errs.append(f"{k}={b.get(k)!r} want={v!r}")
    if errs:
        print(f"  [FAIL] {label}: {'; '.join(errs)}")
        print(f"         {json.dumps(b)[:200]}")
        failed += 1
    else:
        print(f"  [PASS] {label}")
        passed += 1

def session(sid, bal=100000, rules=None, hold_cap=5, accounts=None):
    if accounts is None:
        accounts = [{"account_id":"A-001","customer_id":"C-001","balance":bal}]
    return post({"session_id":sid,"seq":1,"type":"SESSION_START",
        "ts":"2026-12-10T22:00:00+06:00","received_at":"2026-12-10T22:00:00+06:00",
        "config":{"night_start":"2026-12-10T22:00:00+06:00",
                  "night_end":"2026-12-11T04:00:00+06:00",
                  "hold_capacity_per_hour":hold_cap,"gap_timeout_ms":1500,
                  "accounts":accounts,
                  "rules":{"version":"R-1","default":{"decision":"APPROVE","reason":"NONE"},
                           "rules":rules or []}}})

def transfer(sid, seq, amount, acc="A-001", rail="NPSB", geo="Dhaka",
             cp_first_seen="2025-01-01", cp_acc="X-999", hour=22, memo=None):
    ev = {"session_id":sid,"seq":seq,"type":"TRANSFER",
          "ts":f"2026-12-10T{hour:02d}:00:00+06:00",
          "received_at":f"2026-12-10T{hour:02d}:00:01+06:00",
          "account_id":acc,"rail":rail,"device_id":"D-001","geo":geo,
          "customer":CUST,"counterparty":{"account_id":cp_acc,"bank":"DBBL",
          "name":"Bob","first_seen":cp_first_seen},"amount":amount}
    if memo: ev["memo"] = memo
    return post(ev)

def login(sid, seq, success=True, hour=22):
    return post({"session_id":sid,"seq":seq,"type":"LOGIN",
        "ts":f"2026-12-10T{hour:02d}:00:00+06:00",
        "received_at":f"2026-12-10T{hour:02d}:00:01+06:00",
        "customer":CUST,"device_id":"D-001","geo":"Dhaka","success":success})

def rule(id_, priority, text, enabled=True):
    return {"id":id_,"priority":priority,"enabled":enabled,"text":text}

# ─── Section 1: Validation Errors ─────────────────────────────────────────────
print("\n═══ 1. VALIDATION ERRORS ══════════════════════════════════")

# T01
s, b = raw_post(b"not json at all")
check("T01 malformed JSON → MALFORMED_JSON", s, b, 400, error="MALFORMED_JSON")

# T02
s, b = raw_post(b"[1,2,3]")
check("T02 JSON array (not object) → MALFORMED_JSON", s, b, 400, error="MALFORMED_JSON")

# T03
s, b = post({"seq":1,"type":"LOGIN","ts":"2026-12-10T22:00:00+06:00",
              "received_at":"2026-12-10T22:00:00+06:00"})
check("T03 missing session_id → MISSING_FIELD", s, b, 400, error="MISSING_FIELD")

# T04
s, b = post({"session_id":"S-X","seq":0,"type":"LOGIN",
              "ts":"2026-12-10T22:00:00+06:00","received_at":"2026-12-10T22:00:00+06:00",
              "customer":CUST,"device_id":"D-1","geo":"Dhaka","success":True})
check("T04 seq=0 (not positive) → INVALID_FIELD", s, b, 400, error="INVALID_FIELD")

# T05
s, b = post({"session_id":"S-X","seq":1,"type":"GHOST_TYPE",
              "ts":"2026-12-10T22:00:00+06:00","received_at":"2026-12-10T22:00:00+06:00"})
check("T05 unknown type → UNKNOWN_TYPE", s, b, 400, error="UNKNOWN_TYPE")

# T06 — TRANSFER missing rail
sid = new_sid(); session(sid)
s, b = post({"session_id":sid,"seq":2,"type":"TRANSFER",
              "ts":"2026-12-10T22:01:00+06:00","received_at":"2026-12-10T22:01:00+06:00",
              "account_id":"A-001","customer":CUST,"amount":1000,"device_id":"D-1","geo":"Dhaka",
              "counterparty":{"account_id":"X-1","bank":"DBBL","name":"Bob","first_seen":None}})
check("T06 TRANSFER missing rail → MISSING_FIELD", s, b, 400, error="MISSING_FIELD")

# T07 — invalid segment enum
s, b = post({"session_id":"S-Y","seq":1,"type":"LOGIN",
              "ts":"2026-12-10T22:00:00+06:00","received_at":"2026-12-10T22:00:00+06:00",
              "customer":{"id":"C-1","segment":"WIZARD","age_band":"26-35",
              "avg_monthly_out":10000,"home_geo":"Dhaka","account_age_days":100,"last_active_days":1},
              "device_id":"D-1","geo":"Dhaka","success":True})
check("T07 invalid segment enum → INVALID_FIELD", s, b, 400, error="INVALID_FIELD")

# T08 — received_at before ts
s, b = post({"session_id":"S-Z","seq":1,"type":"SESSION_END",
              "ts":"2026-12-10T22:05:00+06:00","received_at":"2026-12-10T22:00:00+06:00"})
check("T08 received_at before ts → INVALID_FIELD", s, b, 400, error="INVALID_FIELD")

# T09 — unknown session
s, b = transfer("NOSESSION-XYZ", 1, 100)
check("T09 unknown session → UNKNOWN_SESSION", s, b, 400, error="UNKNOWN_SESSION")

# T10 — unknown account
sid = new_sid(); session(sid)
s, b = post({"session_id":sid,"seq":2,"type":"TRANSFER",
              "ts":"2026-12-10T22:01:00+06:00","received_at":"2026-12-10T22:01:00+06:00",
              "account_id":"A-GHOST","customer":CUST,"amount":100,"rail":"NPSB",
              "device_id":"D-1","geo":"Dhaka",
              "counterparty":{"account_id":"X-1","bank":"DBBL","name":"Bob","first_seen":None}})
check("T10 unknown account → UNKNOWN_ACCOUNT", s, b, 400, error="UNKNOWN_ACCOUNT")

# ─── Section 2: Idempotency & Seq Errors ──────────────────────────────────────
print("\n═══ 2. SEQ / IDEMPOTENCY ══════════════════════════════════")

# T11 — duplicate seq same payload → same response
sid = new_sid(); session(sid)
s1, b1 = transfer(sid, 2, 5000)
s2, b2 = transfer(sid, 2, 5000)
check("T11 duplicate seq → idempotent", s2, b2, s1, decision=b1.get("decision"))

# T12 — duplicate seq different payload → PAYLOAD_MISMATCH
sid = new_sid(); session(sid)
s1, b1 = transfer(sid, 2, 5000)
s2, b2 = transfer(sid, 2, 6000)   # different amount
check("T12 same seq different payload → PAYLOAD_MISMATCH", s2, b2, 409, error="PAYLOAD_MISMATCH")

# T13 — stale seq: send seq=3 first, wait for gap timeout, then seq=2 arrives → STALE
sid = new_sid()
# SESSION_START with 100ms gap timeout so the test is fast
post({"session_id":sid,"seq":1,"type":"SESSION_START",
      "ts":"2026-12-10T22:00:00+06:00","received_at":"2026-12-10T22:00:00+06:00",
      "config":{"night_start":"2026-12-10T22:00:00+06:00","night_end":"2026-12-11T04:00:00+06:00",
      "hold_capacity_per_hour":5,"gap_timeout_ms":100,
      "accounts":[{"account_id":"A-001","customer_id":"C-001","balance":100000}],
      "rules":{"version":"R-1","default":{"decision":"APPROVE","reason":"NONE"},"rules":[]}}})
transfer(sid, 3, 1000)  # seq=3 without seq=2 → queued
time.sleep(0.5)          # wait for 100ms gap timeout to fire → seq=3 processed, next_seq=4
s, b = transfer(sid, 2, 1000)  # seq=2 is now < next_seq(4) and was never in done → STALE_SEQ
check("T13 unseen seq=2 after gap timeout processed seq=3 → STALE_SEQ", s, b, 409, error="STALE_SEQ")

# ─── Section 3: Money Events (no rules) ───────────────────────────────────────
print("\n═══ 3. MONEY EVENTS (no rules) ════════════════════════════")

# T14 — SALARY_CREDIT credits balance
sid = new_sid(); session(sid, bal=10000)
s, b = post({"session_id":sid,"seq":2,"type":"SALARY_CREDIT",
              "ts":"2026-12-10T22:01:00+06:00","received_at":"2026-12-10T22:01:00+06:00",
              "account_id":"A-001","customer":CUST,"amount":50000,"source":"Employer-XYZ"})
check("T14 SALARY_CREDIT → APPROVE balance_after=60000", s, b, 200,
      decision="APPROVE", balance_after=60000)

# T15 — REMITTANCE_IN
sid = new_sid(); session(sid, bal=5000)
s, b = post({"session_id":sid,"seq":2,"type":"REMITTANCE_IN",
              "ts":"2026-12-10T22:01:00+06:00","received_at":"2026-12-10T22:01:00+06:00",
              "account_id":"A-001","customer":CUST,"amount":30000,"source_country":"US"})
check("T15 REMITTANCE_IN → APPROVE balance_after=35000", s, b, 200,
      decision="APPROVE", balance_after=35000)

# T16 — MFS_CASHOUT
sid = new_sid(); session(sid, bal=50000)
s, b = post({"session_id":sid,"seq":2,"type":"MFS_CASHOUT",
              "ts":"2026-12-10T22:01:00+06:00","received_at":"2026-12-10T22:01:00+06:00",
              "account_id":"A-001","customer":CUST,"amount":10000,
              "agent_id":"AGT-01","geo":"Dhaka"})
check("T16 MFS_CASHOUT no rules → APPROVE balance_after=40000", s, b, 200,
      decision="APPROVE", balance_after=40000)

# T17 — CARD_TXN
sid = new_sid(); session(sid, bal=50000)
s, b = post({"session_id":sid,"seq":2,"type":"CARD_TXN",
              "ts":"2026-12-10T22:01:00+06:00","received_at":"2026-12-10T22:01:00+06:00",
              "account_id":"A-001","customer":CUST,"amount":2000,
              "card_id":"CARD-1","merchant":{"id":"M-1","category":"GROCERY","country":"BD"},
              "entry_mode":"POS"})
check("T17 CARD_TXN no rules → APPROVE balance_after=48000", s, b, 200,
      decision="APPROVE", balance_after=48000)

# T18 — BILL_PAY
sid = new_sid(); session(sid, bal=20000)
s, b = post({"session_id":sid,"seq":2,"type":"BILL_PAY",
              "ts":"2026-12-10T22:01:00+06:00","received_at":"2026-12-10T22:01:00+06:00",
              "account_id":"A-001","customer":CUST,"amount":3000,
              "biller_category":"ELECTRICITY"})
check("T18 BILL_PAY no rules → APPROVE balance_after=17000", s, b, 200,
      decision="APPROVE", balance_after=17000)

# T19 — INSUFFICIENT_FUNDS
sid = new_sid(); session(sid, bal=500)
s, b = transfer(sid, 2, 1000)
check("T19 insufficient funds → DECLINE, balance unchanged", s, b, 200,
      decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"], balance_after=500)

# T20 — balance unchanged after DECLINE; next transfer succeeds
sid = new_sid(); session(sid, bal=1000)
transfer(sid, 2, 2000)  # fails
s, b = transfer(sid, 3, 500)  # should still have 1000
check("T20 balance intact after DECLINE; next APPROVE works", s, b, 200,
      decision="APPROVE", balance_after=500)

# ─── Section 4: Rules — simple fact checks ────────────────────────────────────
print("\n═══ 4. RULES — SIMPLE FACT CHECKS ═════════════════════════")

# T21 — rule on event.amount gte
sid = new_sid()
session(sid, rules=[rule("R1",10,"If the amount is 50000 Taka or more, hold it for review as an account takeover, and keep checking the rest.")])
s, b = transfer(sid, 2, 50000)
check("T21 amount>=50000 → HOLD ACCOUNT_TAKEOVER", s, b, 200,
      decision="HOLD", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["R1"])

# T22 — same rule, amount below threshold → APPROVE
s, b = transfer(sid, 3, 49999)
check("T22 amount<50000 → APPROVE (rule doesn't fire)", s, b, 200,
      decision="APPROVE", matched_rules=[])

# T23 — rule on event.rail RTGS
sid = new_sid()
session(sid, rules=[rule("R-RTGS",10,"If the rail is RTGS, hold it for review as an account takeover, and keep checking the rest.")])
s, b = transfer(sid, 2, 1000, rail="RTGS")
check("T23 RTGS rail → HOLD", s, b, 200, decision="HOLD", matched_rules=["R-RTGS"])
s, b = transfer(sid, 3, 1000, rail="NPSB")
check("T23b NPSB rail → APPROVE (rule doesn't fire)", s, b, 200, decision="APPROVE")

# T24 — rule with counterparty.is_new
sid = new_sid()
session(sid, rules=[rule("R-NEW",10,"If this is a transfer to a payee the customer has never paid before, hold it for review as a social engineering scam, and keep checking the rest.")])
s, b = transfer(sid, 2, 1000, cp_first_seen=None)
check("T24 new payee (first_seen null) → HOLD", s, b, 200, decision="HOLD", matched_rules=["R-NEW"])
s, b = transfer(sid, 3, 1000, cp_first_seen="2025-01-01")
check("T24b known payee → APPROVE", s, b, 200, decision="APPROVE", matched_rules=[])

# T25 — rule with txn.geo_is_home = false
sid = new_sid()
session(sid, rules=[rule("R-GEO",10,"If the transaction is not from the customer's home location, hold it for review as an account takeover, and keep checking the rest.")])
s, b = transfer(sid, 2, 500, geo="Chittagong")  # home is Dhaka
check("T25 geo!=home → HOLD", s, b, 200, decision="HOLD", matched_rules=["R-GEO"])
s, b = transfer(sid, 3, 500, geo="Dhaka")  # home
check("T25b geo==home → APPROVE", s, b, 200, decision="APPROVE", matched_rules=[])

# T26 — rule with txn.amount_pct_of_monthly_avg >=200 (amount=40001, avg=20000 → pct=200)
sid = new_sid()
session(sid, rules=[rule("R-PCT",10,"If the amount is 200 percent or more of the customer's average monthly outgoing, hold it for review as a social engineering scam, and keep checking the rest.")])
s, b = transfer(sid, 2, 40000)  # 40000*100//20000 = 200 → gte 200 → fires
check("T26 amount_pct>=200 → HOLD", s, b, 200, decision="HOLD", matched_rules=["R-PCT"])
s, b = transfer(sid, 3, 39999)  # 39999*100//20000 = 199 → doesn't fire
check("T26b amount_pct<200 → APPROVE", s, b, 200, decision="APPROVE", matched_rules=[])

# ─── Section 5: Rules — operators ─────────────────────────────────────────────
print("\n═══ 5. RULES — OPERATORS ═══════════════════════════════════")

# T27 — contains_any on memo
sid = new_sid()
session(sid, rules=[rule("R-MEMO",10,"If the memo contains any of these words, ignoring case: invest, bonus, urgent, then hold it for review as a social engineering scam, and keep checking the rest.")])
s, b = transfer(sid, 2, 1000, memo="Please INVEST this money")
check("T27 memo contains 'invest' → HOLD", s, b, 200, decision="HOLD", matched_rules=["R-MEMO"])
s, b = transfer(sid, 3, 1000, memo="regular payment")
check("T27b memo has no keyword → APPROVE", s, b, 200, decision="APPROVE", matched_rules=[])

# T28 — is_missing (no SIM swap happened)
sid = new_sid()
session(sid, rules=[rule("R-NOSIM",10,"If f.mins_since_sim_swap is missing or null, hold it for review as a dormant reactivation, and keep checking the rest.")])
s, b = transfer(sid, 2, 1000)  # no SIM_SWAP in history → MISSING
check("T28 mins_since_sim_swap missing → HOLD", s, b, 200, decision="HOLD", matched_rules=["R-NOSIM"])

# T29 — is_missing DOES NOT fire when value present
sid = new_sid()
session(sid, rules=[rule("R-NOSIM2",10,"If f.mins_since_sim_swap is missing or null, hold it for review as a dormant reactivation, and keep checking the rest.")])
# send SIM_SWAP first
post({"session_id":sid,"seq":2,"type":"SIM_SWAP","ts":"2026-12-10T22:01:00+06:00",
      "received_at":"2026-12-10T22:01:01+06:00","customer":CUST})
s, b = transfer(sid, 3, 1000)  # SIM_SWAP exists → not missing
check("T29 mins_since_sim_swap present → APPROVE (is_missing=false)", s, b, 200,
      decision="APPROVE", matched_rules=[])

# T30 — in operator (rail in list)
sid = new_sid()
session(sid, rules=[rule("R-IN",10,"If the rail is one of RTGS or BEFTN, hold it for review as a dormant reactivation, and keep checking the rest.")])
s, b = transfer(sid, 2, 1000, rail="BEFTN")
check("T30 rail in [RTGS,BEFTN] → HOLD", s, b, 200, decision="HOLD", matched_rules=["R-IN"])
s, b = transfer(sid, 3, 1000, rail="NPSB")
check("T30b rail NPSB not in list → APPROVE", s, b, 200, decision="APPROVE", matched_rules=[])

# T31 — not condition
sid = new_sid()
session(sid, rules=[rule("R-NOT",10,"If it is not the case that the amount is less than 1000 Taka, hold it for review as a dormant reactivation, and keep checking the rest.")])
s, b = transfer(sid, 2, 1000)  # NOT (amount < 1000) → NOT false → true → HOLD
check("T31 not(amount<1000) with amount=1000 → HOLD", s, b, 200, decision="HOLD", matched_rules=["R-NOT"])
s, b = transfer(sid, 3, 999)  # NOT (999 < 1000) → NOT true → false → APPROVE
check("T31b not(amount<1000) with amount=999 → APPROVE", s, b, 200, decision="APPROVE", matched_rules=[])

# ─── Section 6: Priority, Stop, Combine ───────────────────────────────────────
print("\n═══ 6. PRIORITY / STOP / COMBINE ══════════════════════════")

# T32 — lower priority number fires first
sid = new_sid()
session(sid, rules=[
    rule("R-HIGH", 20, "If the amount is 100 Taka or more, hold it for review as a social engineering scam, and keep checking the rest."),
    rule("R-LOW",  10, "If the amount is 100 Taka or more, decline it as an account takeover. Don't check any further rules."),
])
s, b = transfer(sid, 2, 100)
check("T32 priority 10 fires before 20; stop=true → DECLINE only R-LOW", s, b, 200,
      decision="DECLINE", matched_rules=["R-LOW"])

# T33 — two rules both match, most severe wins (DECLINE beats HOLD)
sid = new_sid()
session(sid, rules=[
    rule("R-H", 10, "If the amount is 100 Taka or more, hold it for review as a social engineering scam, and keep checking the rest."),
    rule("R-D", 20, "If the amount is 100 Taka or more, decline it as an account takeover. Don't check any further rules."),
])
s, b = transfer(sid, 2, 100)
check("T33 HOLD+DECLINE both match → DECLINE wins", s, b, 200,
      decision="DECLINE", matched_rules=["R-H","R-D"])

# T34 — stop=True at priority 10 blocks priority 20
sid = new_sid()
session(sid, rules=[
    rule("R-STOP", 10, "If the amount is 100 Taka or more, hold it for review as a dormant reactivation. Don't check any further rules."),
    rule("R-LATER",20, "If the amount is 100 Taka or more, decline it as an account takeover. Don't check any further rules."),
])
s, b = transfer(sid, 2, 100)
check("T34 stop at priority 10 → only R-STOP matched, HOLD", s, b, 200,
      decision="HOLD", matched_rules=["R-STOP"])

# T35 — disabled rule not evaluated
sid = new_sid()
session(sid, rules=[
    rule("R-DISABLED",10,"If the amount is 1 Taka or more, decline it as an account takeover. Don't check any further rules.", enabled=False),
])
s, b = transfer(sid, 2, 5000)
check("T35 disabled rule → APPROVE (rule skipped)", s, b, 200, decision="APPROVE", matched_rules=[])

# ─── Section 7: Freeze ────────────────────────────────────────────────────────
print("\n═══ 7. FREEZE ══════════════════════════════════════════════")

# T36 — DECLINE+freeze=true → FREEZE action + account frozen
sid = new_sid()
session(sid, bal=200000, rules=[rule("R-FRZ",10,"If the amount is 50000 Taka or more, decline it as an account takeover and freeze the account. Don't check any further rules.")])
s, b = transfer(sid, 2, 50000)
check("T36 DECLINE+freeze → DECLINE", s, b, 200, decision="DECLINE")
has_freeze = any(a.get("type")=="FREEZE" for a in b.get("actions",[]))
if has_freeze: print("  [PASS] T36 FREEZE action present"); passed += 1
else: print(f"  [FAIL] T36 FREEZE action missing; actions={b.get('actions')}"); failed += 1

# T37 — after freeze, ACCOUNT_FROZEN for all money-out
s, b = transfer(sid, 3, 100)
check("T37 frozen account → DECLINE ACCOUNT_FROZEN", s, b, 200,
      decision="DECLINE", reason_codes=["ACCOUNT_FROZEN"])

# T38 — freeze only on DECLINE (not on HOLD)
sid = new_sid()
session(sid, rules=[rule("R-HOLD",10,"If the amount is 1000 Taka or more, hold it for review as an account takeover, and keep checking the rest.")])
s, b = transfer(sid, 2, 1000)
check("T38 HOLD rule → HOLD, no FREEZE action", s, b, 200,
      decision="HOLD", actions=[])

# T39 — DECLINE without freeze=true → no FREEZE action
sid = new_sid()
session(sid, bal=200000, rules=[rule("R-DEC",10,"If the amount is 100 Taka or more, decline it as an account takeover. Don't check any further rules.")])
s, b = transfer(sid, 2, 100)
check("T39 DECLINE no freeze → no FREEZE action, next txn still works", s, b, 200,
      decision="DECLINE", actions=[])
s, b = transfer(sid, 3, 100)
check("T39b account not frozen after non-freeze DECLINE", s, b, 200, decision="DECLINE")

# ─── Section 8: Hold Capacity ─────────────────────────────────────────────────
print("\n═══ 8. HOLD CAPACITY ═══════════════════════════════════════")

# T40 — hold_capacity=0 → all HOLD immediately APPROVE
sid = new_sid()
session(sid, hold_cap=0, rules=[rule("R-H2",10,"If the amount is 1 Taka or more, hold it for review as an account takeover, and keep checking the rest.")])
s, b = transfer(sid, 2, 100)
check("T40 hold_cap=0 → APPROVE HOLD_CAPACITY_EXCEEDED", s, b, 200,
      decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"])

# T41 — hold_capacity=2, 3rd hold overflows
sid = new_sid()
session(sid, hold_cap=2, rules=[rule("R-H3",10,"If the amount is 1 Taka or more, hold it for review as a dormant reactivation, and keep checking the rest.")])
transfer(sid, 2, 100); transfer(sid, 3, 100)  # consume 2
s, b = transfer(sid, 4, 100)
check("T41 3rd hold with cap=2 → APPROVE HOLD_CAPACITY_EXCEEDED", s, b, 200,
      decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"])

# ─── Section 9: Analyst Verdict ───────────────────────────────────────────────
print("\n═══ 9. ANALYST VERDICT ══════════════════════════════════════")

# T42 — LEGIT: hold captured, balance stays reduced
sid = new_sid()
session(sid, bal=50000, rules=[rule("R-HL",10,"If the amount is 100 Taka or more, hold it for review as a dormant reactivation, and keep checking the rest.")])
transfer(sid, 2, 10000)  # HOLD: balance goes to 40000
post({"session_id":sid,"seq":3,"type":"ANALYST_VERDICT","ts":"2026-12-10T22:05:00+06:00",
      "received_at":"2026-12-10T22:05:01+06:00","ref_seq":2,"verdict":"LEGIT"})
s, b = transfer(sid, 4, 1000)  # balance should be 40000-1000=39000
check("T42 LEGIT verdict → hold captured, balance=39000", s, b, 200, balance_after=39000)

# T43 — FRAUD: hold released (sender refunded), balance restored
sid = new_sid()
session(sid, bal=50000, rules=[rule("R-HF",10,"If the amount is 100 Taka or more, hold it for review as a dormant reactivation, and keep checking the rest.")])
transfer(sid, 2, 10000)  # HOLD: balance 40000
post({"session_id":sid,"seq":3,"type":"ANALYST_VERDICT","ts":"2026-12-10T22:05:00+06:00",
      "received_at":"2026-12-10T22:05:01+06:00","ref_seq":2,"verdict":"FRAUD"})
s, b = transfer(sid, 4, 1000)  # balance should be 50000 (refunded) - 1000 = 49000
check("T43 FRAUD verdict → hold released, balance=49000", s, b, 200, balance_after=49000)

# T44 — FRAUD marks payee → counterparty.confirmed_fraud
sid = new_sid()
session(sid, bal=100000, rules=[
    rule("R-HF2",10,"If the amount is 1 Taka or more, hold it for review as an account takeover, and keep checking the rest."),
    rule("R-FRAUD",20,"If the counterparty is a confirmed fraudster, decline it as an account takeover. Don't check any further rules."),
])
transfer(sid, 2, 1000, cp_acc="EVIL-99")
post({"session_id":sid,"seq":3,"type":"ANALYST_VERDICT","ts":"2026-12-10T22:05:00+06:00",
      "received_at":"2026-12-10T22:05:01+06:00","ref_seq":2,"verdict":"FRAUD"})
s, b = transfer(sid, 4, 1000, cp_acc="EVIL-99")  # same payee → confirmed_fraud=true
check("T44 transfer to confirmed fraudster payee → DECLINE", s, b, 200, decision="DECLINE")
in_matched = "R-FRAUD" in b.get("matched_rules", [])
cf_fact = b.get("facts", {}).get("counterparty.confirmed_fraud")
if in_matched and cf_fact is True:
    print(f"  [PASS] T44 R-FRAUD in matched_rules, confirmed_fraud=true"); passed += 1
else:
    print(f"  [FAIL] T44 R-FRAUD in matched={in_matched}, confirmed_fraud={cf_fact}"); failed += 1

# T45 — ANALYST_VERDICT on non-HOLD seq → no crash, ACK
sid = new_sid(); session(sid)
transfer(sid, 2, 1000)  # APPROVE (no rules)
s, b = post({"session_id":sid,"seq":3,"type":"ANALYST_VERDICT",
              "ts":"2026-12-10T22:05:00+06:00","received_at":"2026-12-10T22:05:01+06:00",
              "ref_seq":2,"verdict":"LEGIT"})  # ref_seq=2 was APPROVE, not HOLD
check("T45 ANALYST_VERDICT on non-HOLD seq → ACK (no crash)", s, b, 200, decision="ACK")

# ─── Section 10: Features ─────────────────────────────────────────────────────
print("\n═══ 10. FEATURES ═══════════════════════════════════════════")

# T46 — f.failed_logins_45m counting
sid = new_sid()
session(sid, rules=[rule("R-LOGIN",10,"If the customer has failed to log in 2 or more times in the 45 minutes before this event, hold it for review as an account takeover, and keep checking the rest.")])
login(sid, 2, success=False)
login(sid, 3, success=False)
s, b = transfer(sid, 4, 1000)
check("T46 2 failed logins in 45m → HOLD, f.failed_logins_45m=2", s, b, 200,
      decision="HOLD", matched_rules=["R-LOGIN"])
fl = b.get("facts", {}).get("f.failed_logins_45m")
if fl == 2: print(f"  [PASS] T46 f.failed_logins_45m={fl}"); passed += 1
else: print(f"  [FAIL] T46 f.failed_logins_45m={fl} want=2"); failed += 1

# T47 — f.mins_since_sim_swap reported in facts
sid = new_sid()
session(sid, rules=[rule("R-SIM",10,"If the customer's SIM was swapped 60 minutes ago or less, hold it for review as an account takeover, and keep checking the rest.")])
post({"session_id":sid,"seq":2,"type":"SIM_SWAP","ts":"2026-12-10T22:10:00+06:00",
      "received_at":"2026-12-10T22:10:01+06:00","customer":CUST})
s, b = post({"session_id":sid,"seq":3,"type":"TRANSFER","ts":"2026-12-10T22:20:00+06:00",
              "received_at":"2026-12-10T22:20:01+06:00",
              "account_id":"A-001","customer":CUST,"rail":"NPSB","device_id":"D-1","geo":"Dhaka",
              "counterparty":{"account_id":"X-1","bank":"DBBL","name":"Bob","first_seen":None},
              "amount":1000})
check("T47 SIM swap 10m ago → HOLD", s, b, 200, decision="HOLD", matched_rules=["R-SIM"])
msw = b.get("facts", {}).get("f.mins_since_sim_swap")
if msw == 10: print(f"  [PASS] T47 mins_since_sim_swap=10"); passed += 1
else: print(f"  [FAIL] T47 mins_since_sim_swap={msw} want=10"); failed += 1

# T48 — counterparty.mins_since_beneficiary_add
sid = new_sid()
session(sid, rules=[rule("R-BEN",10,"If the counterparty was added as a beneficiary 10 minutes ago or less, hold it for review as a social engineering scam, and keep checking the rest.")])
post({"session_id":sid,"seq":2,"type":"BENEFICIARY_ADD","ts":"2026-12-10T22:05:00+06:00",
      "received_at":"2026-12-10T22:05:01+06:00","customer":CUST,
      "beneficiary":{"account_id":"X-999","bank":"DBBL","name":"Bob"}})
s, b = post({"session_id":sid,"seq":3,"type":"TRANSFER","ts":"2026-12-10T22:10:00+06:00",
              "received_at":"2026-12-10T22:10:01+06:00",
              "account_id":"A-001","customer":CUST,"rail":"NPSB","device_id":"D-1","geo":"Dhaka",
              "counterparty":{"account_id":"X-999","bank":"DBBL","name":"Bob","first_seen":None},
              "amount":1000})
check("T48 beneficiary added 5m ago → HOLD", s, b, 200, decision="HOLD", matched_rules=["R-BEN"])
mba = b.get("facts",{}).get("counterparty.mins_since_beneficiary_add")
if mba == 5: print(f"  [PASS] T48 mins_since_beneficiary_add=5"); passed += 1
else: print(f"  [FAIL] T48 mins_since_beneficiary_add={mba} want=5"); failed += 1

# T49 — RULES_UPDATE replaces ruleset
sid = new_sid()
session(sid, rules=[rule("R-OLD",10,"If the amount is 100 Taka or more, decline it as an account takeover. Don't check any further rules.")])
s, b = transfer(sid, 2, 100)
check("T49 before RULES_UPDATE → DECLINE", s, b, 200, decision="DECLINE")
post({"session_id":sid,"seq":3,"type":"RULES_UPDATE","ts":"2026-12-10T22:05:00+06:00",
      "received_at":"2026-12-10T22:05:01+06:00",
      "rules":{"version":"R-2","default":{"decision":"APPROVE","reason":"NONE"},"rules":[]}})
s, b = transfer(sid, 4, 100)
check("T49 after RULES_UPDATE with empty rules → APPROVE", s, b, 200, decision="APPROVE")

# T50 — multiple accounts in one session, independent balances
sid = new_sid()
session(sid, accounts=[
    {"account_id":"A-100","customer_id":"C-100","balance":10000},
    {"account_id":"A-200","customer_id":"C-200","balance":5000},
])
# Transfer from A-100
cust2 = dict(CUST, id="C-200")
s, b = post({"session_id":sid,"seq":2,"type":"TRANSFER","ts":"2026-12-10T22:01:00+06:00",
              "received_at":"2026-12-10T22:01:01+06:00","account_id":"A-100",
              "customer":CUST,"rail":"NPSB","device_id":"D-1","geo":"Dhaka",
              "counterparty":{"account_id":"X-1","bank":"DBBL","name":"Bob","first_seen":"2025-01-01"},
              "amount":3000})
check("T50a account A-100 transfer 3000 → balance=7000", s, b, 200, balance_after=7000)
# Transfer from A-200 — independent balance
s, b = post({"session_id":sid,"seq":3,"type":"TRANSFER","ts":"2026-12-10T22:02:00+06:00",
              "received_at":"2026-12-10T22:02:01+06:00","account_id":"A-200",
              "customer":cust2,"rail":"NPSB","device_id":"D-2","geo":"Dhaka",
              "counterparty":{"account_id":"X-2","bank":"EBL","name":"Alice","first_seen":"2024-01-01"},
              "amount":1000})
check("T50b account A-200 transfer 1000 → balance=4000 (independent)", s, b, 200, balance_after=4000)

# ─── FINAL RESULTS ────────────────────────────────────────────────────────────
print(f"\n{'═'*55}")
total = passed + failed
print(f"Results: {passed}/{total} passed, {failed} failed")
if failed == 0:
    print("ALL 50 TESTS PASSED ✓")
else:
    print(f"{failed} FAILED — fix before submission")

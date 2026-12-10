"""
Comprehensive edge-case tests for Night Watch service.
usage: python3 tests/edge_cases.py [base_url]
default base_url: http://localhost:8000
"""
import json
import sys
import urllib.request
import urllib.error
import time

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
_sid = 0
_run = int(time.time()) % 100000

def new_sid():
    global _sid
    _sid += 1
    return f"S-E{_run}-{_sid:03d}"

passed = 0
failed = 0

def post(payload):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{BASE}/decide", data=data,
        headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

def check(label, status, body, exp_status, **exp_fields):
    global passed, failed
    errors = []
    if status != exp_status:
        errors.append(f"status={status} want={exp_status}")
    for k, v in exp_fields.items():
        got = body.get(k)
        if got != v:
            errors.append(f"{k}={got!r} want={v!r}")
    if errors:
        print(f"  [FAIL] {label}: {'; '.join(errors)}")
        print(f"         body={json.dumps(body)}")
        failed += 1
    else:
        print(f"  [PASS] {label}")
        passed += 1

def start_session(sid, balance=100000, rules=None, hold_cap=5):
    if rules is None:
        rules = []
    return post({
        "session_id": sid, "seq": 1,
        "received_at": "2026-12-10T22:00:00+06:00",
        "ts": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_cap,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-001", "customer_id": "C-001", "balance": balance}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules
            }
        }
    })

def transfer(sid, seq, amount, account="A-001", ts_hour=22, counterparty_first_seen="2025-01-01"):
    return post({
        "session_id": sid, "seq": seq,
        "received_at": f"2026-12-10T{ts_hour:02d}:00:00+06:00",
        "ts": f"2026-12-10T{ts_hour:02d}:00:00+06:00",
        "type": "TRANSFER",
        "account_id": account,
        "customer": {"id": "C-001", "segment": "SALARIED", "age_band": "26-35",
                     "avg_monthly_out": 20000, "home_geo": "Dhaka",
                     "account_age_days": 500, "last_active_days": 1},
        "rail": "NPSB", "device_id": "D-001", "geo": "Dhaka",
        "counterparty": {"account_id": "X-999", "bank": "DBBL",
                         "name": "Alice", "first_seen": counterparty_first_seen},
        "amount": amount, "memo": "test"
    })

# ─────────────────────────────────────────────────────────────
print("\n── 1. Health ────────────────────────────────────────")
req = urllib.request.Request(f"{BASE}/health")
with urllib.request.urlopen(req) as r:
    hstatus = r.status
    body = json.loads(r.read())
check("GET /health", hstatus, body, 200)

# ─────────────────────────────────────────────────────────────
print("\n── 2. Error cases ───────────────────────────────────")
# Unknown session (must send a valid complete TRANSFER so it passes field validation)
s, b = post({
    "session_id": "GHOST-SESSION", "seq": 1, "type": "TRANSFER",
    "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
    "account_id": "A-001", "amount": 100, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
    "customer": {"id":"C-1","segment":"SALARIED","age_band":"26-35","avg_monthly_out":10000,
                 "home_geo":"Dhaka","account_age_days":100,"last_active_days":1},
    "counterparty": {"account_id":"X-1","bank":"DBBL","name":"Bob","first_seen":None}
})
check("Unknown session → 400 UNKNOWN_SESSION", s, b, 400, error="UNKNOWN_SESSION")

# Unknown type
sid = new_sid()
start_session(sid)
s, b = post({"session_id": sid, "seq": 2, "type": "BOGUS_TYPE",
             "ts": "2026-12-10T22:01:00+06:00", "received_at": "2026-12-10T22:01:00+06:00"})
check("Unknown type → 400 UNKNOWN_TYPE", s, b, 400, error="UNKNOWN_TYPE")

# Missing field
s, b = post({"seq": 1, "type": "LOGIN",
             "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00"})
check("Missing session_id → 400 MISSING_FIELD", s, b, 400, error="MISSING_FIELD")

# ─────────────────────────────────────────────────────────────
print("\n── 3. No rules → always APPROVE ─────────────────────")
sid = new_sid()
start_session(sid, balance=50000)
s, b = transfer(sid, 2, amount=10000)
check("TRANSFER no rules → APPROVE", s, b, 200, decision="APPROVE", balance_after=40000)

# ─────────────────────────────────────────────────────────────
print("\n── 4. Insufficient funds → DECLINE ──────────────────")
sid = new_sid()
start_session(sid, balance=5000)
s, b = transfer(sid, 2, amount=10000)
check("amount > balance → DECLINE INSUFFICIENT_FUNDS", s, b, 200,
      decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"])

# Balance unchanged on DECLINE
s, b = transfer(sid, 3, amount=100)
check("After decline, balance still 5000 → APPROVE", s, b, 200,
      decision="APPROVE", balance_after=4900)

# ─────────────────────────────────────────────────────────────
print("\n── 5. Money-in events (always APPROVE) ──────────────")
sid = new_sid()
start_session(sid, balance=10000)
s, b = post({
    "session_id": sid, "seq": 2,
    "received_at": "2026-12-10T22:01:00+06:00",
    "ts": "2026-12-10T22:01:00+06:00",
    "type": "SALARY_CREDIT",
    "account_id": "A-001",
    "customer": {"id": "C-001", "segment": "SALARIED", "age_band": "26-35",
                 "avg_monthly_out": 20000, "home_geo": "Dhaka",
                 "account_age_days": 500, "last_active_days": 1},
    "amount": 50000, "source": "Employer-ABC"
})
check("SALARY_CREDIT → APPROVE, balance_after=60000", s, b, 200,
      decision="APPROVE", balance_after=60000)

s, b = post({
    "session_id": sid, "seq": 3,
    "received_at": "2026-12-10T22:02:00+06:00",
    "ts": "2026-12-10T22:02:00+06:00",
    "type": "REMITTANCE_IN",
    "account_id": "A-001",
    "customer": {"id": "C-001", "segment": "SALARIED", "age_band": "26-35",
                 "avg_monthly_out": 20000, "home_geo": "Dhaka",
                 "account_age_days": 500, "last_active_days": 1},
    "amount": 20000, "source_country": "US"
})
check("REMITTANCE_IN → APPROVE, balance_after=80000", s, b, 200,
      decision="APPROVE", balance_after=80000)

# ─────────────────────────────────────────────────────────────
print("\n── 6. Freeze: DECLINE + account frozen ──────────────")
freeze_rule = {
    "id": "R-FREEZE-01", "priority": 10, "enabled": True,
    "text": "If the amount is 90000 Taka or more, decline it as a large suspicious transfer and freeze the account."
}
sid = new_sid()
start_session(sid, balance=200000, rules=[freeze_rule])

# This should DECLINE + FREEZE
s, b = transfer(sid, 2, amount=90000)
check("Large transfer → DECLINE + FREEZE action", s, b, 200,
      decision="DECLINE")
has_freeze = any(a.get("type") == "FREEZE" for a in b.get("actions", []))
if has_freeze:
    print("  [PASS] FREEZE action present")
    passed += 1
else:
    print(f"  [FAIL] No FREEZE action in actions={b.get('actions')}")
    failed += 1

# Next transfer on same account → DECLINE ACCOUNT_FROZEN
s, b = transfer(sid, 3, amount=100)
check("After freeze → DECLINE ACCOUNT_FROZEN", s, b, 200,
      decision="DECLINE", reason_codes=["ACCOUNT_FROZEN"])

# ─────────────────────────────────────────────────────────────
print("\n── 7. Hold capacity: >N holds/hour → APPROVE ────────")
hold_rule = {
    "id": "R-HOLD-01", "priority": 10, "enabled": True,
    "text": "If the amount is 1000 Taka or more, hold it for review."
}
sid = new_sid()
start_session(sid, balance=500000, rules=[hold_rule], hold_cap=3)

for i in range(3):
    s, b = transfer(sid, 2 + i, amount=1000)
    check(f"Hold {i+1}/3 → HOLD", s, b, 200, decision="HOLD")

# 4th should exceed capacity → APPROVE
s, b = transfer(sid, 5, amount=1000)
check("4th hold exceeds cap=3 → APPROVE HOLD_CAPACITY_EXCEEDED", s, b, 200,
      decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"])

# ─────────────────────────────────────────────────────────────
print("\n── 8. Idempotency: duplicate seq returns same response")
sid = new_sid()
start_session(sid, balance=50000)
s1, b1 = transfer(sid, 2, amount=5000)
s2, b2 = transfer(sid, 2, amount=5000)  # exact same payload
check("Duplicate seq → same decision", s2, b2, s1, decision=b1.get("decision"))

# ─────────────────────────────────────────────────────────────
print("\n── 9. ANALYST_VERDICT ───────────────────────────────")
hold_rule2 = {
    "id": "R-HOLD-02", "priority": 10, "enabled": True,
    "text": "If the amount is 500 Taka or more, hold it for review."
}
sid = new_sid()
start_session(sid, balance=50000, rules=[hold_rule2])

# Transfer → HOLD at seq 2
s, b = transfer(sid, 2, amount=1000)
check("Transfer → HOLD (for analyst verdict test)", s, b, 200, decision="HOLD")
bal_after_hold = b.get("balance_after")

# LEGIT verdict → captures hold (releases funds, deducts balance)
s, b = post({
    "session_id": sid, "seq": 3,
    "received_at": "2026-12-10T22:05:00+06:00",
    "ts": "2026-12-10T22:05:00+06:00",
    "type": "ANALYST_VERDICT",
    "ref_seq": 2, "verdict": "LEGIT"
})
check("ANALYST_VERDICT LEGIT → ACK", s, b, 200, decision="ACK")

# Second transfer: balance should be reduced (hold captured)
s, b = transfer(sid, 4, amount=100)
check("After LEGIT verdict, balance reduced by 1000", s, b, 200,
      decision="APPROVE", balance_after=48900)

# ─────────────────────────────────────────────────────────────
print("\n── 10. All non-money event types → ACK ──────────────")
sid = new_sid()
start_session(sid, balance=10000)
seq = 2
for etype, extra in [
    ("LOGIN", {"customer": {"id":"C-001","segment":"SALARIED","age_band":"26-35",
               "avg_monthly_out":20000,"home_geo":"Dhaka","account_age_days":500,
               "last_active_days":1}, "device_id":"D-1","geo":"Dhaka","success":True}),
    ("SIM_SWAP", {"customer": {"id":"C-001","segment":"SALARIED","age_band":"26-35",
                  "avg_monthly_out":20000,"home_geo":"Dhaka","account_age_days":500,
                  "last_active_days":1}}),
    ("DEVICE_CHANGE", {"customer": {"id":"C-001","segment":"SALARIED","age_band":"26-35",
                       "avg_monthly_out":20000,"home_geo":"Dhaka","account_age_days":500,
                       "last_active_days":1}, "old_device_id":"D-1","new_device_id":"D-2"}),
    ("PASSWORD_RESET", {"customer": {"id":"C-001","segment":"SALARIED","age_band":"26-35",
                        "avg_monthly_out":20000,"home_geo":"Dhaka","account_age_days":500,
                        "last_active_days":1}, "device_id":"D-2","method":"OTP"}),
    ("BENEFICIARY_ADD", {"customer": {"id":"C-001","segment":"SALARIED","age_band":"26-35",
                          "avg_monthly_out":20000,"home_geo":"Dhaka","account_age_days":500,
                          "last_active_days":1},
                          "beneficiary": {"account_id":"X-123","bank":"DBBL","name":"Bob"}}),
    ("SESSION_END", {}),
]:
    s, b = post({
        "session_id": sid, "seq": seq,
        "received_at": "2026-12-10T22:10:00+06:00",
        "ts": "2026-12-10T22:10:00+06:00",
        "type": etype, **extra
    })
    check(f"{etype} → ACK", s, b, 200, decision="ACK")
    seq += 1

# ─────────────────────────────────────────────────────────────
print(f"\n{'═'*50}")
total = passed + failed
print(f"Results: {passed}/{total} passed, {failed} failed")
if failed == 0:
    print("ALL PASSED ✓")

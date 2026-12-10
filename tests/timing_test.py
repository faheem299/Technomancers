"""
Timing test — measures how long SESSION_START and RULES_UPDATE take.
Flags anything over 6s (warning) or 7.5s (danger — grader will likely timeout).

usage: python3 tests/timing_test.py [base_url]
"""
import json, sys, time, urllib.request, urllib.error

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
_run = int(time.time()) % 100000
_sid = 0

WARN_MS  = 6000   # yellow flag
DANGER_MS = 7500  # red flag — grader timeout risk

def new_sid():
    global _sid; _sid += 1
    return f"S-TIM-{_run}-{_sid}"

def post_timed(label, payload):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(f"{BASE}/decide", data=data,
          headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            body = json.loads(r.read())
            status = r.status
    except urllib.error.HTTPError as e:
        body = json.loads(e.read())
        status = e.code
    except Exception as e:
        body = {"error": str(e)}
        status = 0
    ms = int((time.monotonic() - t0) * 1000)

    flag = ""
    if ms >= DANGER_MS:
        flag = " ⚠ DANGER — grader will likely timeout"
    elif ms >= WARN_MS:
        flag = " △ WARNING — close to limit"

    decision = body.get("decision", body.get("error", "?"))
    print(f"  [{ms:5d}ms] {label} → {status} {decision}{flag}")
    return ms, status, body

def ruleset(rules):
    return {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": rules}

def rule(id_, text):
    return {"id": id_, "priority": 10, "enabled": True, "text": text}

CUST = {"id":"C-001","segment":"SALARIED","age_band":"26-35",
        "avg_monthly_out":20000,"home_geo":"Dhaka","account_age_days":500,"last_active_days":1}

print(f"\nTarget: {BASE}")
print(f"Thresholds: WARN={WARN_MS}ms  DANGER={DANGER_MS}ms  (grader limit=8000ms)\n")

# ── 1. Health (baseline)
req = urllib.request.Request(f"{BASE}/health")
t0 = time.monotonic()
with urllib.request.urlopen(req) as r: r.read()
print(f"  [{int((time.monotonic()-t0)*1000):5d}ms] GET /health (network baseline)")

# ── 2. SESSION_START with no rules (no LLM)
print("\n── SESSION_START timing ─────────────────────────────")
sid = new_sid()
post_timed("SESSION_START no rules", {
    "session_id": sid, "seq": 1, "type": "SESSION_START",
    "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
    "config": {"night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
               "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
               "accounts": [{"account_id": "A-001", "customer_id": "C-001", "balance": 100000}],
               "rules": ruleset([])}
})

# ── 3. SESSION_START with 1 rule (LLM compile)
sid = new_sid()
post_timed("SESSION_START 1 rule (LLM compile)", {
    "session_id": sid, "seq": 1, "type": "SESSION_START",
    "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
    "config": {"night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
               "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
               "accounts": [{"account_id": "A-001", "customer_id": "C-001", "balance": 100000}],
               "rules": ruleset([rule("R1", "If the amount is 50000 Taka or more, hold it for review as an account takeover, and keep checking the rest.")])}
})

# ── 4. SESSION_START with 3 rules (parallel LLM)
sid = new_sid()
post_timed("SESSION_START 3 rules (parallel LLM)", {
    "session_id": sid, "seq": 1, "type": "SESSION_START",
    "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
    "config": {"night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
               "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
               "accounts": [{"account_id": "A-001", "customer_id": "C-001", "balance": 100000}],
               "rules": ruleset([
                   rule("R1", "If the amount is 50000 Taka or more, decline it as an account takeover. Don't check any further rules."),
                   rule("R2", "If the customer's SIM was swapped 60 minutes ago or less, hold it for review as an account takeover, and keep checking the rest."),
                   rule("R3", "If the customer has failed to log in 2 or more times in the 45 minutes before this event, hold it for review as a dormant reactivation, and keep checking the rest."),
               ])}
})

# ── 5. RULES_UPDATE (same 3 rules — should be instant from cache)
print("\n── RULES_UPDATE timing ──────────────────────────────")
post_timed("RULES_UPDATE same rules (cache hit)", {
    "session_id": sid, "seq": 2, "type": "RULES_UPDATE",
    "ts": "2026-12-10T22:05:00+06:00", "received_at": "2026-12-10T22:05:01+06:00",
    "rules": ruleset([
        rule("R1", "If the amount is 50000 Taka or more, decline it as an account takeover. Don't check any further rules."),
        rule("R2", "If the customer's SIM was swapped 60 minutes ago or less, hold it for review as an account takeover, and keep checking the rest."),
        rule("R3", "If the customer has failed to log in 2 or more times in the 45 minutes before this event, hold it for review as a dormant reactivation, and keep checking the rest."),
    ])
})

# ── 6. RULES_UPDATE with new rule (fresh LLM)
post_timed("RULES_UPDATE 1 new rule (fresh LLM)", {
    "session_id": sid, "seq": 3, "type": "RULES_UPDATE",
    "ts": "2026-12-10T22:06:00+06:00", "received_at": "2026-12-10T22:06:01+06:00",
    "rules": ruleset([
        rule("R-NEW", f"If the memo contains any of these words, ignoring case: invest, bonus, urgent, wire, then hold it for review as a social engineering scam, and keep checking the rest."),
    ])
})

# ── 7. Night 0 full replay (timed)
print("\n── Night 0 full replay ──────────────────────────────")
import urllib.parse
try:
    with open("Night_Watch_Night_0.json") as f:
        night = json.load(f)
    t0 = time.monotonic()
    for d in night["deliveries"]:
        ev = d["event"]
        data = json.dumps(ev).encode()
        req = urllib.request.Request(f"{BASE}/decide", data=data,
              headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r: r.read()
        except urllib.error.HTTPError as e: e.read()
    total_ms = int((time.monotonic() - t0) * 1000)
    print(f"  [{total_ms:5d}ms] Night 0 full replay (7 events total)")
except FileNotFoundError:
    print("  [SKIP] Night_Watch_Night_0.json not found — run from repo root")

print("\n── Summary ──────────────────────────────────────────")
print(f"  WARN  threshold : {WARN_MS}ms  (flag for review)")
print(f"  DANGER threshold: {DANGER_MS}ms  (grader at risk)")
print(f"  Grader limit    : 8000ms")

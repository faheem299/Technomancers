"""Direct engine tests (no HTTP, no LLM). usage: python tests/test_engine.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine import Night, apply_op, MISSING  # noqa: E402

FAILS = []


def check(name, got, exp):
    ok = got == exp
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, expected {exp!r}"))
    if not ok:
        FAILS.append(name)


CUST = {"id": "C-1", "segment": "ELDERLY", "age_band": "60+", "account_age_days": 10,
        "last_active_days": 1, "avg_monthly_out": 1000, "home_geo": "Dhaka"}
CUST2 = dict(CUST, id="C-2")
CFG = {"hold_capacity_per_hour": 1, "accounts": [
    {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
    {"account_id": "A-2", "customer_id": "C-2", "balance": 500}],
    "rules": {"default": {"decision": "APPROVE", "reason": "NONE"}}}


def rule(rid, prio, when, decision, reason="NONE", freeze=False, stop=False):
    return {"id": rid, "priority": prio, "when": when,
            "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


seq = 0


def mk(typ, minute, **kw):
    global seq
    seq += 1
    e = {"session_id": "T", "seq": seq, "type": typ, "ts": f"2026-12-10T23:{minute:02d}:00+06:00",
         "received_at": f"2026-12-10T23:{minute:02d}:00+06:00", "customer": CUST}
    e.update(kw)
    return e


def tr(minute, amount, cp="X-1", acc="A-1", rail="NPSB", first_seen=None, **kw):
    return mk("TRANSFER", minute, account_id=acc, amount=amount, rail=rail, device_id="D-1", geo="Dhaka",
              counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen}, **kw)


# ---- operators ----
check("eq bool vs number", apply_op("eq", True, 1), False)
check("neq missing", apply_op("neq", MISSING, 1), False)
check("not_in missing", apply_op("not_in", MISSING, [1]), False)
check("not_in empty", apply_op("not_in", "x", []), True)
check("in empty", apply_op("in", "x", []), False)
check("in diff type", apply_op("in", 7000, ["7000"]), False)
check("gte bool", apply_op("gte", True, 0), False)
check("contains_any case", apply_op("contains_any", "Send me OTP", ["otp"]), True)
check("contains_any bangla", apply_op("contains_any", "আমার বিকাশ", ["বিকাশ"]), True)
check("contains_any empty str", apply_op("contains_any", "abc", [""]), True)
check("contains_any non-str fact", apply_op("contains_any", 5, ["5"]), False)
check("is_missing null", apply_op("is_missing", None, None), True)

# ---- pipeline ----
n = Night(CFG)
n.set_ruleset([
    rule("R-HOLD", 10, {"fact": "event.amount", "op": "gte", "value": 1000}, "HOLD", "MULE_ACTIVITY"),
    rule("R-FRZ", 20, {"fact": "event.amount", "op": "gte", "value": 5000}, "DECLINE", "ACCOUNT_TAKEOVER",
         freeze=True, stop=True),
    rule("R-NEVER", 30, {"fact": "f.out_count_10m", "op": "gte", "value": 1}, "HOLD", "CARD_TESTING"),
], CFG["rules"]["default"])

b = n.process(tr(0, 100))
check("approve below rules", (b["decision"], b["balance_after"], b["matched_rules"]), ("APPROVE", 9900, []))
b = n.process(tr(1, 1000))
check("hold", (b["decision"], b["reason_codes"], b["balance_after"]), ("HOLD", ["MULE_ACTIVITY", "CARD_TESTING"], 8900))
hold_seq = seq
b = n.process(tr(2, 1000))
check("hold capacity", (b["decision"], b["reason_codes"], b["balance_after"]), ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], 7900))
b = n.process(mk("ANALYST_VERDICT", 3, ref_seq=hold_seq, verdict="FRAUD"))
check("verdict ack", b["decision"], "ACK")
check("fraud release", n.balances["A-1"], 8900)
n.process(mk("ANALYST_VERDICT", 3, ref_seq=hold_seq, verdict="FRAUD"))
check("repeat verdict no effect", n.balances["A-1"], 8900)
b = n.process(tr(4, 50, cp="X-1"))
check("facts confirmed fraud absent from rules -> not echoed", "counterparty.confirmed_fraud" in b["facts"], False)
b = n.process(tr(5, 6000))
check("freeze", (b["decision"], b["actions"], b["matched_rules"]),
      ("DECLINE", [{"type": "FREEZE", "account_id": "A-1"}], ["R-HOLD", "R-FRZ"]))
b = n.process(tr(6, 10))
check("frozen", (b["decision"], b["reason_codes"]), ("DECLINE", ["ACCOUNT_FROZEN"]))
b = n.process(mk("SALARY_CREDIT", 7, account_id="A-1", amount=100, source="X"))
check("credit into frozen", (b["decision"], b["balance_after"]), ("APPROVE", 8950))
b = n.process(tr(8, 600, acc="A-2", customer=CUST2))
check("insufficient", (b["decision"], b["reason_codes"], b["balance_after"]), ("DECLINE", ["INSUFFICIENT_FUNDS"], 500))

# INTERNAL approve credits receiver; INTERNAL hold credits on LEGIT
n2 = Night(CFG)
n2.set_ruleset([rule("H", 1, {"fact": "event.amount", "op": "gte", "value": 3000}, "HOLD")], CFG["rules"]["default"])
n2.process(tr(10, 100, cp="A-2", rail="INTERNAL"))
check("internal approve credit", (n2.balances["A-1"], n2.balances["A-2"]), (9900, 600))
n2.process(tr(11, 3000, cp="A-2", rail="INTERNAL"))
hs = seq
check("internal hold no credit yet", (n2.balances["A-1"], n2.balances["A-2"]), (6900, 600))
n2.process(mk("ANALYST_VERDICT", 12, ref_seq=hs, verdict="LEGIT"))
check("legit capture credits", (n2.balances["A-1"], n2.balances["A-2"]), (6900, 3600))

# ---- features ----
n3 = Night(CFG)
when = {"all": [{"fact": f, "op": "is_missing"} for f in [
    "f.agents_90m", "f.cp_senders_30m", "f.out_sum_30m_inc", "f.out_count_10m", "f.mins_since_out",
    "f.last_memo", "f.out_new_sum_90m", "f.dev_big_60m", "counterparty.first_seen_days",
    "counterparty.mins_since_beneficiary_add", "txn.amount_pct_of_monthly_avg", "txn.geo_is_home",
    "f.card_30m", "f.cust_amt_60m", "f.tr_max_60m", "txn.hour", "account.balance", "undefined.x", "event.amount"]]}
n3.set_ruleset([rule("F", 1, when, "APPROVE")], CFG["rules"]["default"])
n3.process(mk("BENEFICIARY_ADD", 0, beneficiary={"account_id": "X-9", "bank": "b", "name": "n"}))
n3.process(mk("MFS_CASHOUT", 1, account_id="A-1", amount=100, agent_id="AG-1", geo="Dhaka", memo="m1"))
n3.process(tr(2, 12000, cp="X-9", memo="hello"))
n3.process(tr(3, 500, cp="X-9", acc="A-2", customer=CUST2, first_seen="2026-12-01"))
b = n3.process(mk("MFS_CASHOUT", 15, account_id="A-1", amount=200, agent_id="AG-2", geo="Ctg"))
f = b["facts"]
check("agents_90m incl current", f["f.agents_90m"], 2)
check("out_sum_30m_inc", f["f.out_sum_30m_inc"], 100 + 12000 + 200)
check("out_count_10m window", f["f.out_count_10m"], 0)
check("mins_since_out", f["f.mins_since_out"], 13)
check("last_memo", f["f.last_memo"], "hello")
check("geo_is_home", f["txn.geo_is_home"], False)
check("pct", f["txn.amount_pct_of_monthly_avg"], 20)
check("cp facts missing on cashout", f["counterparty.first_seen_days"], None)
check("card_30m missing (no card)", f["f.card_30m"], None)
check("undefined/event not echoed", ("undefined.x" in f, "event.amount" in f), (False, False))
check("hour", f["txn.hour"], 23)
b = n3.process(tr(20, 100, cp="X-9", first_seen="2026-12-08"))
f = b["facts"]
check("cp_senders_30m incl current", f["f.cp_senders_30m"], 2)
check("out_new_sum_90m", f["f.out_new_sum_90m"], 12000)
check("dev_big_60m", f["f.dev_big_60m"], 1)
check("first_seen_days", f["counterparty.first_seen_days"], 2)
check("mins_since_ben_add", f["counterparty.mins_since_beneficiary_add"], 20)
check("cust_amt_60m", f["f.cust_amt_60m"], 12000)
check("tr_max_60m", f["f.tr_max_60m"], 12000)
check("balance before (12000 transfer was declined for funds)", f["account.balance"], 10000 - 100 - 200)

print("ALL PASS" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")

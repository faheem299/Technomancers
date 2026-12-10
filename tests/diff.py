"""Differential test: send the same random night, in order, to two servers and compare responses.

usage: python tests/diff.py <url_a> <url_b> [random_seed] [n_events]
Any difference means at least one of the two implementations is wrong; check the spec to see which.
"""
import json
import random
import sys
import time

import httpx

A, B = sys.argv[1].rstrip("/"), sys.argv[2].rstrip("/")
rnd = random.Random(int(sys.argv[3]) if len(sys.argv) > 3 else 1)
N_EVENTS = int(sys.argv[4]) if len(sys.argv) > 4 else 80

RULES = [
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.",
    "If the payee's account has received transfers from 3 or more different accounts in the 30 minutes before this event, counting this transfer too, hold it for the analysts as mule activity, and keep checking the rest.",
    "If the card has been used for 3 or more card payments of at most 100 Taka each in the 10 minutes before this one, decline it as card testing, freeze the account, and don't check any further rules.",
    "If the customer's last activity before tonight was 180 days ago or more, and the total of the account's outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 30 minutes before this one, counting this payment too, is at least 30000 Taka, decline it as a dormant reactivation, freeze the account, and don't check any further rules.",
    "Decline it as a social engineering scam when the memo contains any of these, ignoring case: \"OTP\", \"লটারি\", \"prize\". Don't check any further rules.",
    "If the cash-out was paid by 3 or more different MFS agents for this account in the 90 minutes before this event, this one included, hold it for the analysts as mule activity, and keep checking the rest.",
]

CUSTS = [
    {"id": f"C-{i}", "segment": seg, "age_band": age, "account_age_days": 900, "last_active_days": la,
     "avg_monthly_out": avg, "home_geo": geo}
    for i, (seg, age, la, avg, geo) in enumerate([
        ("SALARIED", "26-35", 1, 30000, "Dhaka"), ("ELDERLY", "60+", 400, 5000, "Rajshahi"),
        ("STUDENT", "18-25", 3, 0, "Khulna"), ("BUSINESS", "46-59", 200, 90000, "Sylhet")])]
ACCS = [f"A-{i}" for i in range(4)]
PAYEES = ["X-1", "X-2", "X-3", "A-1"]


def make_night(sid):
    t = 22 * 3600
    seq = 0
    evs = []

    def base(typ):
        nonlocal t, seq
        seq += 1
        t += rnd.choice([20, 60, 120, 240, 400])
        day, hh, mm, ss = 10 + t // 86400, (t // 3600) % 24, (t // 60) % 60, t % 60
        ts = f"2026-12-{day:02d}T{hh:02d}:{mm:02d}:{ss:02d}+06:00"
        return {"session_id": sid, "seq": seq, "type": typ, "ts": ts, "received_at": ts}

    e = base("SESSION_START")
    e["config"] = {"night_start": e["ts"], "night_end": "2026-12-11T04:00:00+06:00", "hold_capacity_per_hour": 2,
                   "gap_timeout_ms": 1500,
                   "accounts": [{"account_id": a, "customer_id": c["id"], "balance": rnd.choice([20000, 60000, 150000])}
                                for a, c in zip(ACCS, CUSTS)],
                   "rules": {"version": "D-1", "default": {"decision": "APPROVE", "reason": "NONE"},
                             "rules": [{"id": f"R-{k}", "priority": 10 * (k % 3), "enabled": True, "text": txt}
                                       for k, txt in enumerate(RULES)]}}
    evs.append(e)
    money_seqs = []
    for _ in range(N_EVENTS):
        i = rnd.randrange(4)
        cust, acc = CUSTS[i], ACCS[i]
        typ = rnd.choice(["TRANSFER"] * 5 + ["MFS_CASHOUT"] * 3 + ["CARD_TXN"] * 3 + ["BILL_PAY", "LOGIN", "LOGIN",
                          "SIM_SWAP", "SALARY_CREDIT", "BENEFICIARY_ADD", "ANALYST_VERDICT", "DEVICE_CHANGE"])
        e = base(typ)
        if typ != "ANALYST_VERDICT":
            e["customer"] = cust
        if typ == "TRANSFER":
            cp = rnd.choice(PAYEES)
            e.update(account_id=acc, amount=rnd.choice([500, 5000, 12000, 30000, 55000]),
                     rail="INTERNAL" if cp.startswith("A-") else rnd.choice(["NPSB", "BEFTN", "RTGS"]),
                     device_id=rnd.choice(["D-1", "D-2"]), geo=rnd.choice(["Dhaka", "Rajshahi"]),
                     counterparty={"account_id": cp, "bank": "B", "name": "N",
                                   "first_seen": rnd.choice([None, "2026-11-01"])},
                     memo=rnd.choice([None, "rent", "your PRIZE otp", "লটারি জিতেছেন"]))
            if e["memo"] is None:
                del e["memo"]
        elif typ == "MFS_CASHOUT":
            e.update(account_id=acc, amount=rnd.choice([1000, 8000, 15000]), agent_id=rnd.choice(["AG-1", "AG-2", "AG-3"]),
                     geo="Dhaka")
        elif typ == "CARD_TXN":
            e.update(account_id=acc, amount=rnd.choice([50, 90, 100, 2500]), card_id=f"K-{i}",
                     merchant={"id": "M", "category": "GAMING", "country": "BD"}, entry_mode="ONLINE")
        elif typ == "BILL_PAY":
            e.update(account_id=acc, amount=1500, biller_category="ELECTRICITY")
        elif typ == "LOGIN":
            e.update(device_id="D-1", geo="Dhaka", success=rnd.random() < 0.5)
        elif typ == "SALARY_CREDIT":
            e.update(account_id=acc, amount=40000, source="ACME")
        elif typ == "BENEFICIARY_ADD":
            e["beneficiary"] = {"account_id": rnd.choice(PAYEES), "bank": "B", "name": "N"}
        elif typ == "DEVICE_CHANGE":
            e.update(old_device_id="D-1", new_device_id="D-2")
        elif typ == "ANALYST_VERDICT":
            if not money_seqs:
                e["type"] = "SESSION_END"
            else:
                e.update(ref_seq=rnd.choice(money_seqs), verdict=rnd.choice(["FRAUD", "LEGIT"]))
        if typ in ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"):
            money_seqs.append(e["seq"])
        evs.append(e)
    e = base("SESSION_END")
    evs.append(e)
    return evs


def main():
    sid = f"DIFF-{int(time.time())}"
    evs = make_night(sid)
    diffs = 0
    with httpx.Client(timeout=15) as c:
        for e in evs:
            ra, rb = c.post(A + "/decide", json=e), c.post(B + "/decide", json=e)
            ba, bb = ra.json(), rb.json()
            for d in (ba, bb):
                d.pop("explanation", None)
                if "decision" in d:  # absent facts == {}; null facts compare as absent
                    d["facts"] = {k: v for k, v in (d.get("facts") or {}).items() if v is not None}
            if ra.status_code != rb.status_code or ba != bb:
                diffs += 1
                print(f"DIFF seq {e['seq']} {e['type']}: {json.dumps(e, ensure_ascii=False)[:300]}")
                print(f"   A {ra.status_code} {json.dumps(ba, ensure_ascii=False)}")
                print(f"   B {rb.status_code} {json.dumps(bb, ensure_ascii=False)}")
    print(f"{len(evs)} events, {diffs} differences")


main()

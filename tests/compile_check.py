"""Compile rule texts through the real LLM and diff against expected JSON.

usage: python tests/compile_check.py     (needs LLM_* env vars)
Covers the two §1.7 R-2 rules, R-1 of Night 0, and extra desk-style texts.
"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("RULE_CACHE_FILE", None)
import compiler  # noqa: E402

T, F = True, False


def leaf(f, op, v=None):
    return {"fact": f, "op": op, "value": v}


def R(when, d, r, freeze=F, stop=F):
    return {"when": when, "decision": d, "reason": r, "freeze": freeze, "stop": stop}


NIGHT = json.load(open(os.path.join(os.path.dirname(__file__), "..", "Night_Watch_Night_0.json"), encoding="utf-8"))
CACHE0 = json.load(open(os.path.join(os.path.dirname(__file__), "night0_rules_cache.json"), encoding="utf-8"))

CASES = list(CACHE0.items()) + [
    ("If the payee's account has received transfers from 3 or more different accounts in the 30 minutes before this event, counting this transfer too, hold it for the analysts as mule activity, and keep checking the rest.",
     R(leaf("f.cp_senders_30m", "gte", 3), "HOLD", "MULE_ACTIVITY")),
    ("Decline it as a social engineering scam when the memo contains any of these, ignoring case: \"OTP\", \"লটারি\", \"prize\". Don't check any further rules.",
     R(leaf("event.memo", "contains_any", ["OTP", "লটারি", "prize"]), "DECLINE", "SOCIAL_ENGINEERING_SCAM", stop=T)),
    ("If it is not the case that both the customer is an elderly customer and the transfer is sent by RTGS, approve it with no fraud reason and keep checking the rest.",
     R({"not": {"all": [leaf("event.customer.segment", "eq", "ELDERLY"), leaf("event.rail", "eq", "RTGS")]}}, "APPROVE", "NONE")),
    ("When the customer is aged 60 or more and the amount is more than 20000 Taka, hold it for the analysts as a social engineering scam, and keep checking the rest.",
     R({"all": [leaf("event.customer.age_band", "eq", "60+"), leaf("event.amount", "gt", 20000)]}, "HOLD", "SOCIAL_ENGINEERING_SCAM")),
    ("If the card has been used for 3 or more card payments of at most 100 Taka each in the 10 minutes before this one, decline it as card testing, freeze the account, and don't check any further rules.",
     R(leaf("f.small_card_10m", "gte", 3), "DECLINE", "CARD_TESTING", freeze=T, stop=T)),
    ("If the merchant's country is none of these: \"BD\", decline it as card testing and keep checking the rest.",
     R(leaf("event.merchant.country", "not_in", ["BD"]), "DECLINE", "CARD_TESTING")),
    ("If the customer's risk score is 80 or more, decline it as an account takeover, and don't check any further rules.",
     R(leaf("undefined.risk_score", "gte", 80), "DECLINE", "ACCOUNT_TAKEOVER", stop=T)),
    ("If the account made 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 40 minutes before this one, hold it for the analysts as mule activity, and keep checking the rest.",
     R(leaf("undefined.out_count_40m", "gte", 2), "HOLD", "MULE_ACTIVITY")),
    ("If the payee's bank is one of an empty list of values, which is never true, decline it as mule activity and keep checking the rest.",
     R(leaf("event.counterparty.bank", "in", []), "DECLINE", "MULE_ACTIVITY")),
    ("Approve it with no fraud reason when all of an empty list of conditions are met, which is always true, and keep checking the rest.",
     R({"all": []}, "APPROVE", "NONE")),
    ("If the memo is missing or null and the amount is at least 10000 Taka, hold it for the analysts as a social engineering scam, and keep checking the rest.",
     R({"all": [leaf("event.memo", "is_missing"), leaf("event.amount", "gte", 10000)]}, "HOLD", "SOCIAL_ENGINEERING_SCAM")),
    ("If whether the payee is new equals the number 1, decline it as an account takeover and keep checking the rest.",
     R(leaf("counterparty.is_new", "eq", 1), "DECLINE", "ACCOUNT_TAKEOVER")),
    ("If the memo of the account's latest earlier transfer is equal to the string \"7000\", hold it for the analysts as mule activity, and keep checking the rest.",
     R(leaf("f.last_memo", "eq", "7000"), "HOLD", "MULE_ACTIVITY")),
    ("If the customer's last activity before tonight was 180 days ago or more, and the total of the account's outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 30 minutes before this one, counting this payment too, is at least 30000 Taka, decline it as a dormant reactivation, freeze the account, and don't check any further rules.",
     R({"all": [leaf("event.customer.last_active_days", "gte", 180), leaf("f.out_sum_30m_inc", "gte", 30000)]}, "DECLINE", "DORMANT_REACTIVATION", freeze=T, stop=T)),
    ("If the cash-out was paid by 3 or more different MFS agents for this account in the 90 minutes before this event, this one included, hold it for the analysts as mule activity, and keep checking the rest.",
     R(leaf("f.agents_90m", "gte", 3), "HOLD", "MULE_ACTIVITY")),
    ("If the payee is something other than a confirmed fraudster, that is, whether the analysts confirmed the payee as a fraudster is not equal to true, approve it with no fraud reason, and keep checking the rest.",
     R(leaf("counterparty.confirmed_fraud", "neq", True), "APPROVE", "NONE")),
    ("Decline it as mule activity and don't check any further rules when either the bank's analysts have confirmed this payee as a fraudster, or both the payee was added as a beneficiary less than 30 minutes ago and the amount is at least 300 percent of the customer's average monthly outgoing.",
     R({"any": [leaf("counterparty.confirmed_fraud", "eq", True),
                {"all": [leaf("counterparty.mins_since_beneficiary_add", "lt", 30),
                         leaf("txn.amount_pct_of_monthly_avg", "gte", 300)]}]}, "DECLINE", "MULE_ACTIVITY", stop=T)),
    ("If the customer failed to log in 3 or more times in the 25 minutes before this event and the last password reset was done by \"CALL_CENTER\", hold it for the analysts as an account takeover, and keep checking the rest.",
     R({"all": [leaf("f.failed_25m", "gte", 3), leaf("f.last_reset_method", "eq", "CALL_CENTER")]}, "HOLD", "ACCOUNT_TAKEOVER")),
    ("If the event happened at an hour of 0 or more and less than 5 on the Dhaka clock and it is not made from the customer's home city, hold it for the analysts as an account takeover, and keep checking the rest.",
     R({"all": [leaf("txn.hour", "gte", 0), leaf("txn.hour", "lt", 5), leaf("txn.geo_is_home", "eq", False)]}, "HOLD", "ACCOUNT_TAKEOVER")),
    ("If the card was used online and the merchant category is one of \"GAMING\", \"গিফট কার্ড\", decline it as card testing and keep checking the rest.",
     R({"all": [leaf("event.entry_mode", "eq", "ONLINE"), leaf("event.merchant.category", "in", ["GAMING", "গিফট কার্ড"])]}, "DECLINE", "CARD_TESTING")),
]


def norm(x):
    return json.loads(json.dumps(x))


async def main():
    texts = [t for t, _ in CASES]
    t0 = time.monotonic()
    futs = compiler.compile_texts(texts)
    results = await asyncio.gather(*(futs[t] for t in texts), return_exceptions=True)
    print(f"compiled {len(texts)} texts in {time.monotonic() - t0:.1f}s (parallel)\n")
    bad = 0
    for (text, exp), got in zip(CASES, results):
        ok = not isinstance(got, Exception) and norm(got) == norm(exp)
        bad += not ok
        print(("OK   " if ok else "DIFF ") + text[:110])
        if not ok:
            print("   expected:", json.dumps(exp, ensure_ascii=False))
            print("   got:     ", got if isinstance(got, Exception) else json.dumps(got, ensure_ascii=False))
    print(f"\n{len(CASES) - bad}/{len(CASES)} match expected")


asyncio.run(main())

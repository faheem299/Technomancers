"""Live LLM compiler verification script.
Run locally with your API key (NEVER commit your key to git!):
    GEMINI_API_KEY="your-key" python3 test_live_llm.py
"""
from __future__ import annotations

import asyncio
import os
import time

from compiler import COMPILED_RULE_CACHE, compile_ruleset

HARD_SPOKEN_RULES = {
    "version": "R-LIVE-TEST",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "L1-TYPE-MISMATCH",
            "priority": 10,
            "enabled": True,
            "text": "If whether the payee is new equals the number 1, decline it as an account takeover, and don't check any further rules.",
        },
        {
            "id": "L2-BANGLA-SCAM",
            "priority": 20,
            "enabled": True,
            "text": 'If the customer is an elderly customer, the memo contains any of these, ignoring case: "পুরস্কার", "lottery", "bKash pin", and the amount as a percentage of their average monthly outgoing amount is 200 or more, hold it for the analysts as a social engineering scam, and keep checking the rest.',
        },
        {
            "id": "L3-SINGLE-NOT-IN",
            "priority": 30,
            "enabled": True,
            "text": 'If it is a card payment where the merchant country is none of these: "BD", and the card has had 3 or more earlier card payments of 100 Taka or less in the 10 minutes before this event, decline it as card testing, freeze the account, and don\'t check any further rules.',
        },
        {
            "id": "L4-NESTED-NOT-MULE",
            "priority": 40,
            "enabled": True,
            "text": "Decline it as mule activity when both of these are true: the number of distinct accounts sending transfers to the same payee in the 60 minutes before this event (including this transfer) is at least 3, and it is not the case that the customer's location is their home city. Once that matches, keep checking the rest.",
        },
        {
            "id": "L5-UNKNOWN-FEATURE",
            "priority": 50,
            "enabled": True,
            "text": "If the customer's external bureau risk score is more than 80, hold it for the analysts with no fraud reason, and keep checking the rest.",
        },
        {
            "id": "L6-DORMANT",
            "priority": 60,
            "enabled": True,
            "text": "If the customer has been inactive for 90 days or more before tonight, their password was reset 30 minutes ago or less, and either the transfer rail is RTGS or the sum of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this account in the 30 minutes before this event including this one is at least 40000 Taka, decline it as a dormant reactivation, freeze the account, and don't check any further rules.",
        },
    ],
}


async def main() -> None:
    if not any(os.getenv(k) for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "NVIDIA_API_KEY", "OPENAI_API_KEY")):
        print("ERROR: Set GEMINI_API_KEY (or GROQ_API_KEY / NVIDIA_API_KEY) before running.")
        raise SystemExit(1)

    COMPILED_RULE_CACHE.clear()
    t0 = time.perf_counter()
    compiled = await compile_ruleset(HARD_SPOKEN_RULES)
    dt = time.perf_counter() - t0
    print(f"Compiled {len(compiled['rules'])} hard rules in {dt:.2f}s (limit: 8.0s)\n")

    by_id = {r["id"]: r for r in compiled["rules"]}
    for rid, r in by_id.items():
        print(f"=== {rid} ===")
        print("  when:", r["when"])
        print("  then:", r["then"], "stop:", r["stop"])

    # Key assertions on tricky Rule Language §1.7 conventions
    w1 = by_id["L1-TYPE-MISMATCH"]["when"]
    if "all" in w1 and len(w1["all"]) == 1:
        w1 = w1["all"][0]
    assert w1 == {"fact": "counterparty.is_new", "op": "eq", "value": 1}, "L1 failed strict int 1 check!"
    assert by_id["L2-BANGLA-SCAM"]["then"]["reason"] == "SOCIAL_ENGINEERING_SCAM"
    assert by_id["L3-SINGLE-NOT-IN"]["then"]["freeze"] is True
    assert by_id["L4-NESTED-NOT-MULE"]["then"]["decision"] == "DECLINE"
    assert by_id["L5-UNKNOWN-FEATURE"]["then"]["reason"] == "NONE"
    assert by_id["L6-DORMANT"]["then"]["reason"] == "DORMANT_REACTIVATION"
    assert by_id["L6-DORMANT"]["then"]["freeze"] is True
    assert dt < 6.0, f"Too slow ({dt:.2f}s) for 8s budget!"
    print("\nALL LIVE LLM COMPILER CHECKS PASSED!")


if __name__ == "__main__":
    asyncio.run(main())

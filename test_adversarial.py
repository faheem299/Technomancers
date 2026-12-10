"""Adversarial edge-case tests for rule engine, all facts/features, Bangla Unicode, and strict types."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import unittest

import httpx

import app as night_watch_app
from compiler import COMPILED_RULE_CACHE
from session_manager import NightWatchEngine


def _cust(cid: str = "C-1", avg_out: int = 0, home: str = "Dhaka") -> dict:
    return {
        "id": cid,
        "segment": "ELDERLY",
        "age_band": "60+",
        "account_age_days": 1000,
        "last_active_days": 120,
        "avg_monthly_out": avg_out,
        "home_geo": home,
    }


class TestAdversarialEdgeCases(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        night_watch_app.engine = NightWatchEngine()
        self.transport = httpx.ASGITransport(app=night_watch_app.app)
        self.client = httpx.AsyncClient(transport=self.transport, base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def _post(self, payload: dict) -> httpx.Response:
        return await self.client.post("/decide", json=payload)

    async def test_01_strict_types_unicode_bangla_and_unknown_fact(self) -> None:
        """Test strict int vs bool, Bangla NFC contains_any, not/in/not_in, unknown fact -> missing."""
        # Pre-seed exact compiled rules in cache to test rule engine directly
        COMPILED_RULE_CACHE["RULE_TYPE_MISMATCH"] = {
            "when": {"fact": "counterparty.is_new", "op": "eq", "value": 1},
            "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
            "stop": True,
        }
        COMPILED_RULE_CACHE["RULE_UNKNOWN_FACT"] = {
            "when": {"fact": "f.nonexistent_risk_score", "op": "gte", "value": 1},
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": True,
        }
        COMPILED_RULE_CACHE["RULE_BANGLA_SCAM"] = {
            "when": {
                "all": [
                    {"fact": "event.memo", "op": "contains_any", "value": ["পুরস্কার", "lottery"]},
                    {"fact": "txn.amount_pct_of_monthly_avg", "op": "gte", "value": 500000},
                    {"not": {"fact": "txn.geo_is_home", "op": "eq", "value": True}},
                ]
            },
            "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False},
            "stop": False,
        }
        COMPILED_RULE_CACHE["RULE_DECLINE_OVERRIDE"] = {
            "when": {"fact": "event.rail", "op": "in", "value": ["RTGS"]},
            "then": {"decision": "DECLINE", "reason": "DORMANT_REACTIVATION", "freeze": True},
            "stop": False,
        }

        await self._post({
            "session_id": "S-adv", "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 200,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                "rules": {
                    "version": "R-adv",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {"id": "R1", "priority": 1, "enabled": True, "text": "RULE_TYPE_MISMATCH"},
                        {"id": "R2", "priority": 2, "enabled": True, "text": "RULE_UNKNOWN_FACT"},
                        {"id": "R3", "priority": 3, "enabled": True, "text": "RULE_BANGLA_SCAM"},
                        {"id": "R4", "priority": 4, "enabled": True, "text": "RULE_DECLINE_OVERRIDE"},
                    ],
                },
            },
        })

        # avg_monthly_out=0 -> max(1, 0)=1 -> 5000*100//1 = 500000
        # R1 (counterparty.is_new == 1) MUST be False (strict bool != int)
        # R2 (unknown fact) MUST be False and NOT in facts
        # R3 (Bangla memo + pct>=500000 + geo!=home) MATCHES (HOLD, stop=False)
        # R4 (rail in ["RTGS"]) MATCHES (DECLINE + freeze) -> DECLINE overrides HOLD, reasons in order!
        r2 = await self._post({
            "session_id": "S-adv", "seq": 2, "type": "TRANSFER",
            "ts": "2026-12-10T22:10:00+06:00", "received_at": "2026-12-10T22:10:00+06:00",
            "customer": _cust("C-1", avg_out=0, home="Dhaka"),
            "account_id": "A-1", "amount": 5000, "rail": "RTGS",
            "device_id": "D-1", "geo": "Rajshahi",
            "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
            "memo": "আপনার পুরস্কার জিতেছেন!",
        })
        body = r2.json()
        self.assertEqual(body["decision"], "DECLINE")
        self.assertEqual(body["matched_rules"], ["R3", "R4"])
        self.assertEqual(body["reason_codes"], ["SOCIAL_ENGINEERING_SCAM", "DORMANT_REACTIVATION"])
        self.assertEqual(body["actions"], [{"type": "FREEZE", "account_id": "A-1"}])
        self.assertEqual(body["facts"]["counterparty.is_new"], True)
        self.assertEqual(body["facts"]["txn.amount_pct_of_monthly_avg"], 500000)
        self.assertEqual(body["facts"]["txn.geo_is_home"], False)
        self.assertNotIn("f.nonexistent_risk_score", body["facts"])

    async def test_02_beneficiary_fraud_payee_and_last_memo_null(self) -> None:
        """Test beneficiary_add mins, FRAUD verdict -> confirmed_fraud, f.last_memo null when latest has no memo."""
        COMPILED_RULE_CACHE["RULE_FACTS_CHECK"] = {
            "when": {
                "all": [
                    {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                    {"fact": "counterparty.mins_since_beneficiary_add", "op": "lte", "value": 15},
                    {"fact": "f.last_memo", "op": "is_missing", "value": None},
                    {"fact": "f.out_sum_30m_inc", "op": "gte", "value": 3000},
                    {"fact": "f.card_30m", "op": "is_missing", "value": None},
                ]
            },
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": True,
        }

        await self._post({
            "session_id": "S-feat", "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 200,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                "rules": {
                    "version": "R-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [{"id": "R-F", "priority": 10, "enabled": True, "text": "RULE_FACTS_CHECK"}],
                },
            },
        })

        # Seq 2: BENEFICIARY_ADD X-BAD at 22:05
        await self._post({
            "session_id": "S-feat", "seq": 2, "type": "BENEFICIARY_ADD",
            "ts": "2026-12-10T22:05:00+06:00", "received_at": "2026-12-10T22:05:00+06:00",
            "customer": _cust("C-1", avg_out=10000),
            "beneficiary": {"account_id": "X-BAD", "bank": "Evil Bank", "name": "Bad"},
        })

        # Seq 3: Transfer 1000 to X-BAD WITH memo -> APPROVE
        await self._post({
            "session_id": "S-feat", "seq": 3, "type": "TRANSFER",
            "ts": "2026-12-10T22:10:00+06:00", "received_at": "2026-12-10T22:10:00+06:00",
            "customer": _cust("C-1", avg_out=10000),
            "account_id": "A-1", "amount": 1000, "rail": "NPSB",
            "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "X-BAD", "bank": "Evil Bank", "name": "Bad", "first_seen": None},
            "memo": "first",
        })

        # Seq 4: Transfer 1000 to X-BAD WITHOUT memo -> APPROVE (now latest transfer has NO memo!)
        await self._post({
            "session_id": "S-feat", "seq": 4, "type": "TRANSFER",
            "ts": "2026-12-10T22:12:00+06:00", "received_at": "2026-12-10T22:12:00+06:00",
            "customer": _cust("C-1", avg_out=10000),
            "account_id": "A-1", "amount": 1000, "rail": "NPSB",
            "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "X-BAD", "bank": "Evil Bank", "name": "Bad", "first_seen": None},
        })

        # Seq 5: ANALYST_VERDICT FRAUD on seq 3 -> marks X-BAD as confirmed_fraud!
        await self._post({
            "session_id": "S-feat", "seq": 5, "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:15:00+06:00", "received_at": "2026-12-10T22:15:00+06:00",
            "ref_seq": 3, "verdict": "FRAUD",
        })

        # Seq 6: Transfer 1000 to X-BAD at 22:18 -> mins_since_ben=13, confirmed_fraud=True,
        # f.last_memo=None (seq 4 had no memo!), f.out_sum_30m_inc=3000, f.card_30m=None (no card_id on TRANSFER!)
        r6 = await self._post({
            "session_id": "S-feat", "seq": 6, "type": "TRANSFER",
            "ts": "2026-12-10T22:18:00+06:00", "received_at": "2026-12-10T22:18:00+06:00",
            "customer": _cust("C-1", avg_out=10000),
            "account_id": "A-1", "amount": 1000, "rail": "NPSB",
            "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "X-BAD", "bank": "Evil Bank", "name": "Bad", "first_seen": "2026-12-01"},
        })
        body = r6.json()
        self.assertEqual(body["decision"], "DECLINE")
        self.assertEqual(body["matched_rules"], ["R-F"])
        self.assertEqual(body["facts"]["counterparty.confirmed_fraud"], True)
        self.assertEqual(body["facts"]["counterparty.mins_since_beneficiary_add"], 13)
        self.assertIsNone(body["facts"]["f.last_memo"])
        self.assertEqual(body["facts"]["f.out_sum_30m_inc"], 3000)
        self.assertIsNone(body["facts"]["f.card_30m"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

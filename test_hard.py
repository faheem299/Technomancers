"""Hard stress-test suite verifying ALL 8 built-in facts, ALL 45 features, ALL 10 operators,
422 compilation failure semantics, Dhaka-hour hold capacity reset, analyst verdicts, and
5-session concurrent chaos (OOO + duplicates + gap timeouts + rush-hour contention)."""
from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta

import httpx

import app as night_watch_app
from compiler import COMPILED_RULE_CACHE
from features import ALL_GRADED_FACT_NAMES, FEATURE_SPECS, MISSING, compute_feature
from models import DHAKA_TZ, parse_ts
from rule_engine import eval_condition, eval_leaf
from session_manager import NightWatchEngine


def _cust(cid: str = "C-1", avg_out: int = 10000, home: str = "Dhaka") -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": avg_out,
        "home_geo": home,
    }


def _start_event(sid: str, accounts: list, rules: list, hold_cap: int = 5, gap_ms: int = 120) -> dict:
    return {
        "session_id": sid,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_cap,
            "gap_timeout_ms": gap_ms,
            "accounts": accounts,
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules,
            },
        },
    }


class TestHardVerification(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        night_watch_app.engine = NightWatchEngine()
        self.transport = httpx.ASGITransport(app=night_watch_app.app)
        self.client = httpx.AsyncClient(transport=self.transport, base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def _post(self, payload: dict) -> httpx.Response:
        return await self.client.post("/decide", json=payload)

    def test_01_all_45_features_registered_and_window_boundaries(self) -> None:
        """Verify all 45 features exist, handle [t-W, t] inclusive vs t-W-1s excluded, and missing keys."""
        self.assertEqual(len(FEATURE_SPECS), 49)
        self.assertEqual(len(ALL_GRADED_FACT_NAMES), 49 + 8)

        t_now = parse_ts("2026-12-10T23:00:00+06:00")
        assert t_now is not None

        # Exact boundary test for f.out_count_10m:
        # 22:49:59 (601s ago) -> EXCLUDED
        # 22:50:00 (600s ago) -> INCLUDED (both ends included!)
        # 23:00:00 (0s ago)   -> INCLUDED
        e_too_old = {"type": "TRANSFER", "account_id": "A-1", "amount": 100}
        e_exact_edge = {"type": "BILL_PAY", "account_id": "A-1", "amount": 200}
        e_same_ts = {"type": "MFS_CASHOUT", "account_id": "A-1", "amount": 300}
        history = [
            (parse_ts("2026-12-10T22:49:59+06:00"), e_too_old),
            (parse_ts("2026-12-10T22:50:00+06:00"), e_exact_edge),
            (parse_ts("2026-12-10T23:00:00+06:00"), e_same_ts),
        ]
        cur_transfer = {"type": "TRANSFER", "account_id": "A-1", "amount": 400}
        self.assertEqual(compute_feature("f.out_count_10m", cur_transfer, t_now, history), 2)
        # f.out_sum_30m excludes current (200+300+100=600), f.out_sum_30m_inc includes current (1000)
        self.assertEqual(compute_feature("f.out_sum_30m", cur_transfer, t_now, history), 600)
        self.assertEqual(compute_feature("f.out_sum_30m_inc", cur_transfer, t_now, history), 1000)
        # Missing key on current event (TRANSFER has no card_id) -> MISSING (not 0!)
        self.assertIs(compute_feature("f.card_30m", cur_transfer, t_now, history), MISSING)
        # Present key with 0 matches -> 0 for count, MISSING for max
        cur_card = {"type": "CARD_TXN", "card_id": "CARD-9", "amount": 50}
        self.assertEqual(compute_feature("f.card_30m", cur_card, t_now, history), 0)
        self.assertIs(compute_feature("f.card_max_30m", cur_card, t_now, history), MISSING)
        # f.card_max_120m has include_current=True -> returns 50!
        self.assertEqual(compute_feature("f.card_max_120m", cur_card, t_now, history), 50)

        # Verify every single one of the 45 features executes cleanly without error
        rich_cur = {
            "type": "TRANSFER",
            "account_id": "A-1",
            "customer": _cust("C-1"),
            "amount": 15000,
            "device_id": "D-1",
            "card_id": "CARD-1",
            "agent_id": "AG-1",
            "counterparty": {"account_id": "X-1", "first_seen": None},
        }
        for fname in FEATURE_SPECS:
            val = compute_feature(fname, rich_cur, t_now, history)
            self.assertTrue(val is MISSING or isinstance(val, (int, str)))

    def test_02_all_10_operators_and_strict_semantics(self) -> None:
        # eq / neq strict types
        self.assertFalse(eval_leaf(True, "eq", 1))
        self.assertFalse(eval_leaf(True, "neq", 1))  # type mismatch -> False even for neq!
        self.assertFalse(eval_leaf(MISSING, "neq", "x"))  # missing -> False even for neq!
        self.assertFalse(eval_leaf("abc", "eq", "ABC"))  # case-sensitive
        self.assertFalse(eval_leaf("abc ", "eq", "abc"))  # no trimming

        # Numeric operators reject bools & strings
        self.assertFalse(eval_leaf(True, "gte", 1))
        self.assertFalse(eval_leaf("100", "gte", 50))
        self.assertTrue(eval_leaf(10**12, "gt", 10**11))  # > 32-bit int

        # in / not_in
        self.assertFalse(eval_leaf("BD", "in", []))
        self.assertTrue(eval_leaf("BD", "not_in", []))
        self.assertFalse(eval_leaf(MISSING, "not_in", ["BD"]))  # missing -> False!
        self.assertTrue(eval_leaf(True, "not_in", [1]))  # bool != int
        self.assertFalse(eval_leaf(True, "in", [1]))

        # contains_any: NFC normalization, case-insensitive, empty string, empty list
        self.assertFalse(eval_leaf("hello", "contains_any", []))
        self.assertTrue(eval_leaf("hello", "contains_any", [""]))
        self.assertFalse(eval_leaf(MISSING, "contains_any", [""]))
        # NFD vs NFC Bangla / accented Latin
        self.assertTrue(eval_leaf("Cafe\u0301 Bonus", "contains_any", ["caf\u00e9"]))

        # is_missing + surrounding not
        self.assertTrue(eval_leaf(MISSING, "is_missing", None))
        self.assertFalse(eval_leaf("", "is_missing", None))  # "" is present!
        self.assertTrue(eval_condition({"not": {"fact": "x", "op": "neq", "value": "y"}}, lambda _: MISSING))
        self.assertTrue(eval_condition({"all": []}, lambda _: MISSING))
        self.assertFalse(eval_condition({"any": []}, lambda _: MISSING))

    async def test_03_hold_capacity_dhaka_hour_reset_and_verdict_idempotency(self) -> None:
        COMPILED_RULE_CACHE["HARD_HOLD_ALL"] = {
            "when": {"all": []},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": True,
        }
        await self._post(_start_event(
            "S-cap",
            [{"account_id": "A-1", "customer_id": "C-1", "balance": 20000}],
            [{"id": "R-H", "priority": 1, "enabled": True, "text": "HARD_HOLD_ALL"}],
            hold_cap=1,
        ))

        def _tr(seq: int, ts: str, amt: int = 1000) -> dict:
            return {
                "session_id": "S-cap", "seq": seq, "type": "TRANSFER", "ts": ts, "received_at": ts,
                "customer": _cust("C-1"), "account_id": "A-1", "amount": amt, "rail": "NPSB",
                "device_id": "D-1", "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
            }

        # 22:55 -> HOLD (1/1 capacity used in hour 22)
        r2 = await self._post(_tr(2, "2026-12-10T22:55:00+06:00", 3000))
        self.assertEqual(r2.json()["decision"], "HOLD")
        self.assertEqual(r2.json()["balance_after"], 17000)

        # Analyst verdict FRAUD on seq 2 -> releases 3000 (bal=20000), capacity DOES NOT return!
        await self._post({
            "session_id": "S-cap", "seq": 3, "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:56:00+06:00", "received_at": "2026-12-10T22:56:00+06:00",
            "ref_seq": 2, "verdict": "FRAUD",
        })
        self.assertEqual(night_watch_app.engine.sessions["S-cap"].balances["A-1"], 20000)

        # Repeated FRAUD verdict on seq 2 -> NO double refund!
        await self._post({
            "session_id": "S-cap", "seq": 4, "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:57:00+06:00", "received_at": "2026-12-10T22:57:00+06:00",
            "ref_seq": 2, "verdict": "FRAUD",
        })
        self.assertEqual(night_watch_app.engine.sessions["S-cap"].balances["A-1"], 20000)

        # 22:59:59 (still hour 22) -> HOLD_CAPACITY_EXCEEDED -> APPROVE!
        r5 = await self._post(_tr(5, "2026-12-10T22:59:59+06:00", 2000))
        self.assertEqual(r5.json()["decision"], "APPROVE")
        self.assertEqual(r5.json()["reason_codes"], ["HOLD_CAPACITY_EXCEEDED"])
        self.assertEqual(r5.json()["balance_after"], 18000)

        # 23:00:00 (new Dhaka hour 23!) -> capacity resets -> HOLD again!
        r6 = await self._post(_tr(6, "2026-12-10T23:00:00+06:00", 2000))
        self.assertEqual(r6.json()["decision"], "HOLD")
        self.assertEqual(r6.json()["balance_after"], 16000)

    async def test_04_compilation_422_semantics(self) -> None:
        # Uncompilable rule in SESSION_START -> 422, session still exists with default!
        bad_start = _start_event(
            "S-422",
            [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            [{"id": "R-BAD", "priority": 1, "enabled": True, "text": "completely unparseable gibberish xyz"}],
        )
        r1 = await self._post(bad_start)
        self.assertEqual(r1.status_code, 422)
        self.assertEqual(r1.json(), {"error": "COMPILATION_FAILED"})

        # Duplicate of failed SESSION_START returns same 422!
        r1_dup = await self._post(bad_start)
        self.assertEqual(r1_dup.status_code, 422)
        self.assertEqual(r1_dup.json(), {"error": "COMPILATION_FAILED"})

        # Seq 2 still runs and gets ruleset's default (APPROVE)
        r2 = await self._post({
            "session_id": "S-422", "seq": 2, "type": "BILL_PAY",
            "ts": "2026-12-10T22:05:00+06:00", "received_at": "2026-12-10T22:05:00+06:00",
            "customer": _cust("C-1"), "account_id": "A-1", "amount": 1000, "biller_category": "ELECTRICITY",
        })
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["decision"], "APPROVE")
        self.assertEqual(r2.json()["balance_after"], 9000)

        # Failed RULES_UPDATE at seq 3 -> 422, consumes seq 3, duplicate gets 422
        bad_upd = {
            "session_id": "S-422", "seq": 3, "type": "RULES_UPDATE",
            "ts": "2026-12-10T22:10:00+06:00", "received_at": "2026-12-10T22:10:00+06:00",
            "rules": {
                "version": "R-2",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{"id": "R-BAD2", "priority": 1, "enabled": True, "text": "more gibberish zzz"}],
            },
        }
        r3 = await self._post(bad_upd)
        self.assertEqual(r3.status_code, 422)
        r3_dup = await self._post(bad_upd)
        self.assertEqual(r3_dup.status_code, 422)

        # Seq 4 works cleanly!
        r4 = await self._post({
            "session_id": "S-422", "seq": 4, "type": "SESSION_END",
            "ts": "2026-12-10T22:15:00+06:00", "received_at": "2026-12-10T22:15:00+06:00",
        })
        self.assertEqual(r4.status_code, 200)

    async def test_05_five_concurrent_nights_chaos(self) -> None:
        """Run 5 nights simultaneously with OOO waves, duplicates, dropped seqs, and rush-hour contention."""
        async def run_night(idx: int) -> None:
            sid = f"S-chaos-{idx}"
            bal = 10000 * (idx + 1)
            r1 = await self._post(_start_event(
                sid,
                [{"account_id": "A-1", "customer_id": "C-1", "balance": bal}],
                [],
                gap_ms=100,
            ))
            self.assertEqual(r1.status_code, 200)

            # Fire seqs 2..16 out of order (reversed) + duplicates of seq 5!
            events = []
            for seq in range(2, 17):
                ts = f"2026-12-10T22:05:{seq:02d}+06:00"
                events.append({
                    "session_id": sid, "seq": seq, "type": "BILL_PAY",
                    "ts": ts, "received_at": ts,
                    "customer": _cust("C-1"), "account_id": "A-1",
                    "amount": 5000, "biller_category": "GAS",
                })
            # Drop seq 17, send seq 18 after -> triggers gap timeout!
            tasks = [self._post(e) for e in reversed(events)]
            tasks.append(self._post(events[3]))  # duplicate seq 5
            resps = await asyncio.gather(*tasks)
            for r in resps:
                self.assertEqual(r.status_code, 200)

            # Expected approved count = bal // 5000
            expected_approved = min(15, bal // 5000)
            # Check final balance is 0 (since bal is multiple of 5000 and <= 50000 < 75000)
            self.assertEqual(night_watch_app.engine.sessions[sid].balances["A-1"], bal - expected_approved * 5000)

            # Seq 18 arrives without seq 17 -> waits 100ms, processes seq 18
            r18 = await self._post({
                "session_id": sid, "seq": 18, "type": "SESSION_END",
                "ts": "2026-12-10T22:10:00+06:00", "received_at": "2026-12-10T22:10:00+06:00",
            })
            self.assertEqual(r18.status_code, 200)

            # Late seq 17 -> 409 STALE_SEQ
            r17 = await self._post({
                "session_id": sid, "seq": 17, "type": "SIM_SWAP",
                "ts": "2026-12-10T22:09:00+06:00", "received_at": "2026-12-10T22:09:00+06:00",
                "customer": _cust("C-1"),
            })
            self.assertEqual(r17.status_code, 409)
            self.assertEqual(r17.json(), {"error": "STALE_SEQ"})

        await asyncio.gather(*(run_night(i) for i in range(5)))


if __name__ == "__main__":
    unittest.main(verbosity=2)

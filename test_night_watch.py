"""Comprehensive automated test suite covering Night 0 and all 9 scoring dimensions."""
from __future__ import annotations

import asyncio
import json
import pathlib
import unittest

import httpx

import app as night_watch_app
from session_manager import NightWatchEngine


def _make_customer(cid: str = "C-1") -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 2,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


def _make_transfer(
    sid: str,
    seq: int,
    ts: str,
    amount: int = 5000,
    account_id: str = "A-1",
    cid: str = "C-1",
    rail: str = "NPSB",
    cp_acc: str = "X-99",
    first_seen=None,
    geo: str = "Dhaka",
    memo: str | None = "test",
) -> dict:
    ev = {
        "session_id": sid,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": _make_customer(cid),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": geo,
        "counterparty": {
            "account_id": cp_acc,
            "bank": "Test Bank",
            "name": "Payee",
            "first_seen": first_seen,
        },
    }
    if memo is not None:
        ev["memo"] = memo
    return ev


class TestNightWatch(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        night_watch_app.engine = NightWatchEngine()
        self.transport = httpx.ASGITransport(app=night_watch_app.app)
        self.client = httpx.AsyncClient(transport=self.transport, base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def _post(self, payload: dict) -> httpx.Response:
        return await self.client.post("/decide", json=payload)

    async def test_01_health(self) -> None:
        r = await self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"status": "ok"})

    async def test_02_night_0_exact_match(self) -> None:
        """Replay Night_Watch_Night_0.json including out-of-order wave [4, 3]."""
        night0_path = pathlib.Path(__file__).resolve().parent / "tests_data/Night_Watch_Night_0.json"
        data = json.loads(night0_path.read_text(encoding="utf-8"))
        deliveries = data["deliveries"]
        by_seq = {d["event"]["seq"]: d for d in deliveries}

        # Seq 1 & 2 sequential
        for seq in (1, 2):
            d = by_seq[seq]
            r = await self._post(d["event"])
            self.assertEqual(r.status_code, d["status"])
            self.assertEqual(r.json(), d["body"])

        # Wave 0: OOO [4, 3] concurrently (4 sent first, 3 arrives 50ms later)
        async def send_4():
            return await self._post(by_seq[4]["event"])

        async def send_3():
            await asyncio.sleep(0.05)
            return await self._post(by_seq[3]["event"])

        r4, r3 = await asyncio.gather(send_4(), send_3())
        self.assertEqual(r4.status_code, by_seq[4]["status"])
        self.assertEqual(r4.json(), by_seq[4]["body"])
        self.assertEqual(r3.status_code, by_seq[3]["status"])
        self.assertEqual(r3.json(), by_seq[3]["body"])

        # Seq 5, 6, 7 sequential
        for seq in (5, 6, 7):
            d = by_seq[seq]
            r = await self._post(d["event"])
            self.assertEqual(r.status_code, d["status"])
            body = r.json()
            expected = d["body"]
            for key in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                if key in expected:
                    self.assertEqual(body.get(key), expected[key], f"Mismatch on seq {seq} field {key}")
            if "explanation" in expected:
                self.assertIsInstance(body.get("explanation"), str)
                self.assertTrue(len(body["explanation"]) > 0)

    async def test_03_validation_errors(self) -> None:
        # Malformed JSON
        r = await self.client.post("/decide", content=b"{bad json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json(), {"error": "MALFORMED_JSON"})

        # Non-object JSON
        r = await self.client.post("/decide", content=b"[1, 2, 3]")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json(), {"error": "MALFORMED_JSON"})

        # Missing envelope field
        r = await self._post({"session_id": "S-val", "seq": 1, "type": "SESSION_END", "ts": "2026-12-10T22:00:00+06:00"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json(), {"error": "MISSING_FIELD"})

        # Unknown type
        r = await self._post({
            "session_id": "S-val", "seq": 1, "type": "BOGUS",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
        })
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json(), {"error": "UNKNOWN_TYPE"})

        # Unknown session
        r = await self._post(_make_transfer("S-nope", 2, "2026-12-10T22:01:00+06:00"))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json(), {"error": "UNKNOWN_SESSION"})

        # Start session
        r = await self._post({
            "session_id": "S-val", "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 200,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
                "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        })
        self.assertEqual(r.status_code, 200)

        # Invalid amount (boolean True is not an int!)
        bad_tr = _make_transfer("S-val", 2, "2026-12-10T22:01:00+06:00", amount=True)  # type: ignore
        r = await self._post(bad_tr)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json(), {"error": "INVALID_FIELD"})

        # Missing counterparty.first_seen key
        bad_tr2 = _make_transfer("S-val", 2, "2026-12-10T22:01:00+06:00")
        del bad_tr2["counterparty"]["first_seen"]
        r = await self._post(bad_tr2)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json(), {"error": "MISSING_FIELD"})

        # Unknown account (INTERNAL counterparty not in accounts)
        bad_tr3 = _make_transfer("S-val", 2, "2026-12-10T22:01:00+06:00", rail="INTERNAL", cp_acc="A-999")
        r = await self._post(bad_tr3)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json(), {"error": "UNKNOWN_ACCOUNT"})

        # Valid seq 2 STILL works (invalid events didn't consume seq 2!)
        ok_tr = _make_transfer("S-val", 2, "2026-12-10T22:01:00+06:00", amount=3000)
        r = await self._post(ok_tr)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["balance_after"], 7000)

    async def test_04_idempotency_and_payload_mismatch(self) -> None:
        await self._post({
            "session_id": "S-idem", "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 200,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
                "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        })
        tr = _make_transfer("S-idem", 2, "2026-12-10T22:01:00+06:00", amount=4000)
        r1 = await self._post(tr)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["balance_after"], 6000)

        # Exact duplicate -> returns exact same response, does NOT debit again!
        r2 = await self._post(tr)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json(), r1.json())

        # Different payload on seq 2 -> 409 PAYLOAD_MISMATCH
        tr_diff = _make_transfer("S-idem", 2, "2026-12-10T22:01:00+06:00", amount=4001)
        r3 = await self._post(tr_diff)
        self.assertEqual(r3.status_code, 409)
        self.assertEqual(r3.json(), {"error": "PAYLOAD_MISMATCH"})

    async def test_05_gap_timeout_and_stale_seq(self) -> None:
        await self._post({
            "session_id": "S-gap", "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 150,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
                "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        })
        # Send seq 3 without seq 2 -> waits ~150ms, gives up seq 2, processes seq 3
        r3 = await self._post(_make_transfer("S-gap", 3, "2026-12-10T22:02:00+06:00", amount=2000))
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()["balance_after"], 8000)

        # Late seq 2 arrives -> 409 STALE_SEQ
        r2 = await self._post(_make_transfer("S-gap", 2, "2026-12-10T22:01:00+06:00", amount=1000))
        self.assertEqual(r2.status_code, 409)
        self.assertEqual(r2.json(), {"error": "STALE_SEQ"})

    async def test_06_rush_hour_concurrency_30_requests(self) -> None:
        await self._post({
            "session_id": "S-rush", "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": 500,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        })
        # Fire 30 concurrent transfers of 5000 each in shuffled seq order!
        seqs = list(range(2, 32))
        shuffled = seqs[::-1]

        async def send_one(seq: int):
            sec = seq
            ts = f"2026-12-10T22:01:{sec:02d}+06:00"
            return seq, await self._post(_make_transfer("S-rush", seq, ts, amount=5000))

        results = dict(await asyncio.gather(*(send_one(s) for s in shuffled)))
        approved = [s for s in seqs if results[s].json()["decision"] == "APPROVE"]
        declined = [s for s in seqs if results[s].json()["decision"] == "DECLINE"]
        self.assertEqual(approved, list(range(2, 12)))  # first 10 approved
        self.assertEqual(declined, list(range(12, 32)))  # remaining 20 declined
        self.assertEqual(results[11].json()["balance_after"], 0)
        self.assertEqual(results[12].json()["reason_codes"], ["INSUFFICIENT_FUNDS"])

    async def test_07_holds_capacity_verdicts_internal_freeze(self) -> None:
        # Hold capacity = 1 per hour; rule holds any transfer >= 1000
        await self._post({
            "session_id": "S-bank", "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 1,
                "gap_timeout_ms": 200,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 20000},
                    {"account_id": "A-2", "customer_id": "C-2", "balance": 1000},
                ],
                "rules": {
                    "version": "R-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-HOLD",
                            "priority": 10,
                            "enabled": True,
                            "text": "If the amount is 1000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest.",
                        },
                        {
                            "id": "R-FREEZE",
                            "priority": 5,
                            "enabled": True,
                            "text": "If the amount is 15000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules.",
                        },
                    ],
                },
            },
        })

        # Seq 2: INTERNAL transfer 5000 from A-1 to A-2 -> HOLD (uses 1/1 capacity for 22:xx)
        r2 = await self._post(_make_transfer("S-bank", 2, "2026-12-10T22:10:00+06:00", amount=5000, rail="INTERNAL", cp_acc="A-2"))
        self.assertEqual(r2.json()["decision"], "HOLD")
        self.assertEqual(r2.json()["balance_after"], 15000)
        # A-2 not credited yet while held!
        self.assertEqual(night_watch_app.engine.sessions["S-bank"].balances["A-2"], 1000)

        # Seq 3: Another transfer 2000 in same hour 22:xx -> HOLD_CAPACITY_EXCEEDED -> APPROVE!
        r3 = await self._post(_make_transfer("S-bank", 3, "2026-12-10T22:15:00+06:00", amount=2000))
        self.assertEqual(r3.json()["decision"], "APPROVE")
        self.assertEqual(r3.json()["reason_codes"], ["HOLD_CAPACITY_EXCEEDED"])
        self.assertEqual(r3.json()["matched_rules"], ["R-HOLD"])
        self.assertEqual(r3.json()["balance_after"], 13000)

        # Seq 4: Analyst verdict LEGIT on seq 2 -> A-2 gets credited 5000!
        r4 = await self._post({
            "session_id": "S-bank", "seq": 4, "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:20:00+06:00", "received_at": "2026-12-10T22:20:00+06:00",
            "ref_seq": 2, "verdict": "LEGIT",
        })
        self.assertEqual(r4.status_code, 200)
        self.assertEqual(night_watch_app.engine.sessions["S-bank"].balances["A-2"], 6000)

        # Seq 5: Salary credit 10000 to A-1 -> balance 23000
        r5 = await self._post({
            "session_id": "S-bank", "seq": 5, "type": "SALARY_CREDIT",
            "ts": "2026-12-10T22:25:00+06:00", "received_at": "2026-12-10T22:25:00+06:00",
            "customer": _make_customer("C-1"), "account_id": "A-1", "amount": 10000, "source": "ACME",
        })
        self.assertEqual(r5.json()["decision"], "APPROVE")
        self.assertEqual(r5.json()["balance_after"], 23000)

        # Seq 6: Transfer 16000 -> DECLINE + FREEZE!
        r6 = await self._post(_make_transfer("S-bank", 6, "2026-12-10T22:30:00+06:00", amount=16000))
        self.assertEqual(r6.json()["decision"], "DECLINE")
        self.assertEqual(r6.json()["actions"], [{"type": "FREEZE", "account_id": "A-1"}])
        self.assertEqual(r6.json()["balance_after"], 23000)

        # Seq 7: Later money-out on frozen A-1 -> ACCOUNT_FROZEN (skips rules!)
        r7 = await self._post(_make_transfer("S-bank", 7, "2026-12-10T22:35:00+06:00", amount=500))
        self.assertEqual(r7.json()["decision"], "DECLINE")
        self.assertEqual(r7.json()["reason_codes"], ["ACCOUNT_FROZEN"])
        self.assertEqual(r7.json()["matched_rules"], [])

        # Seq 8: Money-in STILL works on frozen account!
        r8 = await self._post({
            "session_id": "S-bank", "seq": 8, "type": "REMITTANCE_IN",
            "ts": "2026-12-10T22:40:00+06:00", "received_at": "2026-12-10T22:40:00+06:00",
            "customer": _make_customer("C-1"), "account_id": "A-1", "amount": 5000, "source_country": "UAE",
        })
        self.assertEqual(r8.json()["decision"], "APPROVE")
        self.assertEqual(r8.json()["balance_after"], 28000)

    async def test_08_session_isolation(self) -> None:
        for sid, bal in (("S-iso-1", 10000), ("S-iso-2", 50000)):
            await self._post({
                "session_id": sid, "seq": 1, "type": "SESSION_START",
                "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
                "config": {
                    "night_start": "2026-12-10T22:00:00+06:00",
                    "night_end": "2026-12-11T04:00:00+06:00",
                    "hold_capacity_per_hour": 5,
                    "gap_timeout_ms": 200,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": bal}],
                    "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                },
            })
        r1 = await self._post(_make_transfer("S-iso-1", 2, "2026-12-10T22:01:00+06:00", amount=3000))
        r2 = await self._post(_make_transfer("S-iso-2", 2, "2026-12-10T22:01:00+06:00", amount=3000))
        self.assertEqual(r1.json()["balance_after"], 7000)
        self.assertEqual(r2.json()["balance_after"], 47000)


if __name__ == "__main__":
    unittest.main(verbosity=2)

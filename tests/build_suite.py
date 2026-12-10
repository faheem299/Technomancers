"""Build a black-box suite: scenarios run against the reference app in-process; the
recorded (request, expected status/body) pairs are written to tests/suite.json and can be
replayed against any deployment (tests/run_suite.py URL, or the browser runner)."""
import asyncio, json, os, sys, uuid, random
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import httpx
from main import app
from test_edge import CUST, CUST2, ts, rule, start, transfer, ev
from parser_cases import CASES

random.seed(7)
SUITE = []


class Rec:
    def __init__(self, c, name):
        self.c, self.name, self.waves = c, name, []

    async def wave(self, items, stagger=0):
        """items: list of event dicts (or raw bytes). Sent concurrently."""
        async def one(k, e):
            await asyncio.sleep(k * stagger / 1000)
            raw = e if isinstance(e, (bytes, str)) else json.dumps(e, ensure_ascii=False)
            r = await self.c.post("/decide", content=raw.encode() if isinstance(raw, str) else raw)
            return raw if isinstance(raw, str) else raw.decode("utf-8", "replace"), r.status_code, r.json()
        res = await asyncio.gather(*[one(k, e) for k, e in enumerate(items)])
        self.waves.append({"stagger": stagger, "items": [{"req": q, "status": s, "body": b} for q, s, b in res]})
        return [(s, b) for _, s, b in res]

    async def one(self, e, pause=0):
        if pause:
            self.waves.append({"pause": pause})
            await asyncio.sleep(pause / 1000)
        return (await self.wave([e]))[0]


def sid():
    return "T-" + uuid.uuid4().hex[:8]


async def main():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=30) as c:
        async def scen(name, fn):
            r = Rec(c, name)
            await fn(r)
            SUITE.append({"name": name, "waves": r.waves})

        # 1. Night 0 with its out-of-order wave
        night = json.load(open(os.path.join(os.path.dirname(__file__), "Night_Watch_Night_0.json")))
        async def n0(r):
            s = sid()
            d = night["deliveries"]
            evs = [dict(x["event"], session_id=s) for x in d]
            await r.one(evs[0]); await r.one(evs[1]); await r.wave([evs[3], evs[2]], stagger=50)
            for e in evs[4:]:
                await r.one(e)
        await scen("night0", n0)

        HOLD_BIG = rule("R-H", 20, "If the amount is 20000 Taka or more, hold it for the analysts as an account takeover and keep checking the rest.")
        DEC_FRZ = rule("R-D", 10, "If the amount is 40000 Taka or more, decline it as mule activity, freeze the account, and keep checking the rest.")

        async def validation(r):
            s = sid()
            await r.one(transfer(s, 2, ts(22, 1), 10))                      # UNKNOWN_SESSION
            await r.one("{bad"); await r.one("[1,2]"); await r.one("")
            await r.one(start(s, [HOLD_BIG, DEC_FRZ]))
            await r.one(start(s, [HOLD_BIG, DEC_FRZ]))                     # duplicate start
            for bad in [transfer(s, 2, ts(22, 1), 0), transfer(s, 2, ts(22, 1), -5), transfer(s, 2, ts(22, 1), 10.5),
                        transfer(s, 2, ts(22, 1), "10"), transfer(s, 2, ts(22, 1), True),
                        transfer(s, 2, ts(22, 1), 10, rail="SWIFT"), transfer(s, 2, "2026-12-10 22:01:00", 10),
                        transfer(s, 2, "2026-12-10T22:01:00Z", 10), transfer(s, 2, ts(22, 1), 10, acc="A-404"),
                        transfer(s, 2, ts(22, 1), 10, rail="INTERNAL", cp="A-404"), ev(s, 2, "FOO", ts(22, 1)),
                        ev(s, 2, "transfer", ts(22, 1))]:
                await r.one(bad)
            e = transfer(s, 2, ts(22, 1), 10); del e["counterparty"]["first_seen"]; await r.one(e)
            e = transfer(s, 2, ts(22, 1), 10); e["customer"] = None; await r.one(e)
            e = transfer(s, 2, ts(22, 1), 10); del e["customer"]["segment"]; await r.one(e)
            e = transfer(s, 2, ts(22, 1), 10); e["customer"]["segment"] = "VIP"; await r.one(e)
            e = transfer(s, 2, ts(22, 1), 10); e["counterparty"]["first_seen"] = "yesterday"; await r.one(e)
            e = transfer(s, 2, ts(22, 1), 10); e["memo"] = 5; await r.one(e)
            e = transfer(s, 2, ts(22, 1), 10); del e["seq"]; await r.one(e)
            e = transfer(s, 2, ts(22, 1), 10); e["seq"] = "2"; await r.one(e)
            await r.one(ev(s, 2, "LOGIN", ts(22, 1), customer=CUST, device_id="D", geo="G", success="yes"))
            await r.one(ev(s, 2, "ANALYST_VERDICT", ts(22, 1), ref_seq=1, verdict="MAYBE"))
            e = transfer(s, 2, ts(22, 1), 10, memo=None); e["extra_field"] = {"x": 1}
            await r.one(e)                                                  # valid; seq 2 still free
            await r.one(ev(s, 3, "SESSION_END", ts(22, 2)))
        await scen("validation", validation)

        async def ledger(r):
            s = sid()
            await r.one(start(s, [HOLD_BIG, DEC_FRZ]))
            await r.one(transfer(s, 2, ts(22, 1), 10, memo="hi"))
            await r.one(transfer(s, 3, ts(22, 2), 20000))                  # HOLD
            await r.one(transfer(s, 4, ts(22, 3), 40000))                  # insufficient (hold reserved)
            await r.one(ev(s, 5, "ANALYST_VERDICT", ts(22, 4), ref_seq=3, verdict="FRAUD"))
            await r.one(transfer(s, 6, ts(22, 5), 40000))                  # decline + freeze
            await r.one(transfer(s, 7, ts(22, 6), 5))                      # frozen
            await r.one(ev(s, 8, "SALARY_CREDIT", ts(22, 7), customer=CUST, account_id="A-1", amount=100, source="ACME"))
            await r.one(transfer(s, 9, ts(22, 8), 30000, cust=CUST2, acc="A-2"))
            await r.one(transfer(s, 7, ts(22, 6), 5))                      # duplicate
            await r.one(transfer(s, 7, ts(22, 6), 6))                      # mismatch
            await r.one(ev(s, 10, "ANALYST_VERDICT", ts(22, 9), ref_seq=3, verdict="LEGIT"))   # already resolved
            await r.one(ev(s, 11, "ANALYST_VERDICT", ts(22, 10), ref_seq=99, verdict="FRAUD")) # future
            await r.one(transfer(s, 12, ts(22, 11), 100, cust=CUST2, acc="A-2"))
            await r.one(ev(s, 13, "SESSION_END", ts(22, 12)))
        await scen("ledger_hold_freeze_verdict", ledger)

        async def ordering(r):
            s = sid()
            await r.one(start(s, [HOLD_BIG], gap=1500))
            t = lambda q, m, a: transfer(s, q, ts(22, m), a, cust=CUST2, acc="A-2")
            await r.wave([t(4, 4, 100), t(3, 3, 100), t(2, 2, 100)], stagger=40)   # reversed wave
            t6 = t(6, 6, 100)
            await r.wave([t6, t6])                                       # 5 missing; duplicate while pending
            await r.one(ev(s, 5, "SIM_SWAP", ts(22, 5), customer=CUST2), pause=0)
            await r.wave([t(8, 8, 100)])                                  # 7 lost -> gap timeout
            await r.one(ev(s, 7, "SIM_SWAP", ts(22, 7), customer=CUST2), pause=4000)  # late copy
            await r.one(t(8, 8, 100))                                    # duplicate of processed
            await r.one(ev(s, 9, "SESSION_END", ts(22, 9)))
        await scen("ordering_gap_duplicates", ordering)

        async def rush(r):
            s = sid()
            await r.one(start(s, [], bal1=10000))
            evs = [ev(s, q, "MFS_CASHOUT", ts(22, 10, q), customer=CUST, account_id="A-1", amount=1000, agent_id="AG", geo="Dhaka")
                   for q in range(2, 32)]
            random.shuffle(evs)
            await r.wave(evs)
            await r.one(ev(s, 32, "SESSION_END", ts(22, 30)))
        await scen("rush_30_concurrent", rush)

        async def internal(r):
            s = sid()
            await r.one(start(s, [HOLD_BIG], cap=1, bal1=200000))
            await r.one(transfer(s, 2, ts(22, 10), 20000))
            await r.one(transfer(s, 3, ts(22, 50), 20000))                # capacity exceeded
            await r.one(transfer(s, 4, ts(23, 0), 20000))                 # new hour
            await r.one(transfer(s, 5, "2026-12-11T00:05:00+06:00", 20000, rail="INTERNAL", cp="A-2"))
            await r.one(ev(s, 6, "ANALYST_VERDICT", "2026-12-11T00:06:00+06:00", ref_seq=5, verdict="LEGIT"))
            await r.one(transfer(s, 7, "2026-12-11T00:07:00+06:00", 1000, rail="INTERNAL", cp="A-2"))
            await r.one(ev(s, 8, "REMITTANCE_IN", "2026-12-11T00:08:00+06:00", customer=CUST2, account_id="A-2", amount=1, source_country="AE"))
        await scen("hold_capacity_internal", internal)

        async def rules_update(r):
            s = sid()
            rules = [rule("R-STOP", 5, "If the payee has been confirmed as a fraudster by the bank's analysts, decline it as mule activity and don't check any further rules."),
                     rule("R-GEO", 10, "If the payment was made outside the customer's home city, hold it for the analysts as an account takeover and keep checking the rest."),
                     rule("R-OFF", 1, "If the account's available balance is less than 5, decline it as mule activity and keep checking the rest.", enabled=False),
                     rule("R-B", 10, "If the amount is 50 or more, approve it with no fraud reason and keep checking the rest.")]
            await r.one(start(s, rules, bal1=100000))
            await r.one(transfer(s, 2, ts(22, 1), 100, cp="X-BAD"))
            await r.one(ev(s, 3, "ANALYST_VERDICT", ts(22, 2), ref_seq=2, verdict="FRAUD"))
            await r.one(transfer(s, 4, ts(22, 3), 100, cp="X-BAD"))
            await r.one(ev(s, 5, "CARD_TXN", ts(22, 4), customer=CUST, account_id="A-1", amount=50, card_id="K1",
                           merchant={"id": "M", "category": "GROCERY", "country": "BD"}, entry_mode="POS", geo="Rajshahi"))
            await r.one(ev(s, 6, "LOGIN", ts(22, 5), customer=CUST, device_id="D-1", geo="Dhaka", success=False))
            await r.one(ev(s, 7, "LOGIN", ts(22, 30), customer=CUST, device_id="D-1", geo="Dhaka", success=False))
            await r.one(ev(s, 8, "RULES_UPDATE", ts(22, 40), rules={"version": "R-2", "default": {"decision": "HOLD", "reason": "NONE"},
                           "rules": [rule("R-F", 1, "If the customer has failed to log in 2 or more times in the 45 minutes before this event, decline it as an account takeover and keep checking the rest.")]}))
            await r.one(transfer(s, 9, "2026-12-10T23:15:00+06:00", 100))   # 45 min after seq 6: inclusive
            await r.one(transfer(s, 10, "2026-12-10T23:15:01+06:00", 100))  # just past
            await r.one(ev(s, 11, "SESSION_END", "2026-12-10T23:20:00+06:00"))
        await scen("rules_update_facts_stop_disabled", rules_update)

        # 2. Every parser case as a tiny night: rule + a set of varied events
        for k, (text, _) in enumerate(CASES):
            async def pc(r, text=text):
                s = sid()
                await r.one(start(s, [rule("R-1", 1, text)], bal1=500000, bal2=500000))
                q = 2; m = 0
                def nxt():
                    nonlocal q, m
                    q += 1; m += 1
                    return q - 1, ts(22, m)
                hist = [
                    ev(s, *nxt(), "LOGIN", customer=CUST, device_id="D-1", geo="Dhaka", success=False),
                    ev(s, *nxt(), "SIM_SWAP", customer=CUST),
                    ev(s, *nxt(), "PASSWORD_RESET", customer=CUST, device_id="D-1", method="CALL_CENTER"),
                    ev(s, *nxt(), "DEVICE_CHANGE", customer=CUST, old_device_id="D-0", new_device_id="D-9"),
                    ev(s, *nxt(), "BENEFICIARY_ADD", customer=CUST, beneficiary={"account_id": "X-9", "bank": "B", "name": "N"}),
                    ev(s, *nxt(), "LOGIN", customer=CUST, device_id="D-2", geo="Dhaka", success=True),
                ]
                for e in hist:
                    await r.one(e)
                for amt in (90, 25000, 60000):
                    a, t = nxt(); await r.one(transfer(s, a, t, amt, memo="Lottery prize gift"))
                    a, t = nxt(); await r.one(ev(s, a, "CARD_TXN", t, customer=CUST, account_id="A-1", amount=amt, card_id="K1",
                                                 merchant={"id": "M1", "category": "ELECTRONICS", "country": "US"}, entry_mode="ONLINE"))
                    a, t = nxt(); await r.one(ev(s, a, "MFS_CASHOUT", t, customer=CUST, account_id="A-1", amount=amt, agent_id="AG-%d" % amt, geo="Rajshahi"))
                    a, t = nxt(); await r.one(ev(s, a, "BILL_PAY", t, customer=CUST, account_id="A-1", amount=amt, biller_category="GAS"))
                    a, t = nxt(); await r.one(transfer(s, a, t, amt, cust=CUST2, acc="A-2", rail="RTGS", first_seen="2026-12-08"))
            await scen("rule_%02d" % k, pc)

    out = os.path.join(os.path.dirname(__file__), "suite.json")
    json.dump(SUITE, open(out, "w"), ensure_ascii=False)
    n = sum(len(w.get("items", [])) for s in SUITE for w in s["waves"])
    print(f"{len(SUITE)} scenarios, {n} requests -> {out} ({os.path.getsize(out)//1024} KB)")

asyncio.run(main())

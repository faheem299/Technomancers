"""HTTP edge tests: idempotency, validation, gap timeout, stale seqs, concurrent sessions.

usage: python tests/edge.py <base_url>   (server should run with RULE_CACHE_FILE=tests/night0_rules_cache.json)
"""
import asyncio
import copy
import json
import random
import sys
import time

import httpx

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8011"
URL = BASE + "/decide"
NIGHT = json.load(open("Night_Watch_Night_0.json", encoding="utf-8"))
FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {info}"))
    if not cond:
        FAILS.append(name)


def ev(seq, sid):
    e = copy.deepcopy(NIGHT["deliveries"][seq - 1]["event"])
    e["session_id"] = sid
    return e


async def post(c, body, raw=False):
    r = await (c.post(URL, content=body) if raw else c.post(URL, json=body))
    return r.status_code, r.json()


async def main():
    run = str(int(time.time()))
    async with httpx.AsyncClient(timeout=10) as c:
        sid = "E-" + run
        st, b = await post(c, ev(1, sid))
        check("session start", st == 200 and b["decision"] == "ACK", (st, b))
        # duplicate with different received_at -> same body
        e2 = ev(2, sid)
        st, b = await post(c, e2)
        e2b = dict(e2, received_at="2026-12-10T23:59:59+06:00")
        st2, b2 = await post(c, e2b)
        check("duplicate same body", (st, b) == (st2, b2), (b, b2))
        st, b = await post(c, dict(e2, geo="Khulna"))
        check("changed payload 409", (st, b) == (409, {"error": "PAYLOAD_MISMATCH"}), (st, b))
        st, b = await post(c, ev(1, sid))
        check("duplicate SESSION_START", st == 200 and b["decision"] == "ACK", (st, b))

        # validation
        st, b = await post(c, b"{not json", raw=True)
        check("malformed", (st, b) == (400, {"error": "MALFORMED_JSON"}), (st, b))
        st, b = await post(c, b"[1,2]", raw=True)
        check("array body", (st, b) == (400, {"error": "MALFORMED_JSON"}), (st, b))
        st, b = await post(c, ev(2, "NOPE-" + run))
        check("unknown session", (st, b) == (400, {"error": "UNKNOWN_SESSION"}), (st, b))
        st, b = await post(c, dict(ev(3, sid), type="FOO"))
        check("unknown type", (st, b) == (400, {"error": "UNKNOWN_TYPE"}), (st, b))
        e = ev(6, sid); e["account_id"] = "A-999"
        st, b = await post(c, e)
        check("unknown account", (st, b) == (400, {"error": "UNKNOWN_ACCOUNT"}), (st, b))
        e = ev(6, sid); e["rail"] = "INTERNAL"
        st, b = await post(c, e)
        check("unknown internal payee", (st, b) == (400, {"error": "UNKNOWN_ACCOUNT"}), (st, b))
        e = ev(3, sid); del e["ts"]
        st, b = await post(c, e)
        check("missing ts", (st, b) == (400, {"error": "MISSING_FIELD"}), (st, b))
        e = ev(6, sid); e["counterparty"] = dict(e["counterparty"]); del e["counterparty"]["first_seen"]
        st, b = await post(c, e)
        check("missing first_seen key", (st, b) == (400, {"error": "MISSING_FIELD"}), (st, b))
        e = ev(6, sid); e["amount"] = 0
        st, b = await post(c, e)
        check("amount 0", (st, b) == (400, {"error": "INVALID_FIELD"}), (st, b))
        e = ev(6, sid); e["amount"] = 15000.5
        st, b = await post(c, e)
        check("amount float", (st, b) == (400, {"error": "INVALID_FIELD"}), (st, b))
        e = ev(3, sid); e["seq"] = True
        st, b = await post(c, e)
        check("seq bool", (st, b) == (400, {"error": "INVALID_FIELD"}), (st, b))
        e = ev(3, sid); e["received_at"] = "2026-12-10T23:00:00+06:00"
        st, b = await post(c, e)
        check("received_at < ts", (st, b) == (400, {"error": "INVALID_FIELD"}), (st, b))
        e = ev(3, sid); e["ts"] = "2026-12-10 23:03:00"
        st, b = await post(c, e)
        check("bad ts format", (st, b) == (400, {"error": "INVALID_FIELD"}), (st, b))
        e = ev(3, sid); e["success"] = None
        st, b = await post(c, e)
        check("null success", (st, b) == (400, {"error": "MISSING_FIELD"}), (st, b))
        e = ev(6, sid); e["memo"] = None
        st, b = await post(c, dict(e, seq=99, session_id="X-" + run))
        check("null memo ok (then unknown session)", (st, b) == (400, {"error": "UNKNOWN_SESSION"}), (st, b))

        # gap: drop seq 3, send 4 -> answered after ~1.5 s; late 3 -> STALE_SEQ
        t0 = time.monotonic()
        st, b = await post(c, ev(4, sid))
        dt = time.monotonic() - t0
        check(f"gap give-up answered after {dt:.2f}s", st == 200 and 1.4 < dt < 3, (st, b, dt))
        st, b = await post(c, ev(3, sid))
        check("late copy STALE_SEQ", (st, b) == (409, {"error": "STALE_SEQ"}), (st, b))
        st, b = await post(c, ev(4, sid))
        check("duplicate after gap", st == 200 and b["decision"] == "ACK", (st, b))
        await post(c, ev(5, sid))
        st, b = await post(c, ev(6, sid))
        # seq 3 (a failed login) was given up -> only 1 failed login -> no HOLD
        check("given-up event not in history", b.get("facts", {}).get("f.failed_logins_45m") == 1, b)

        # 5 sessions concurrently, shuffled after the start
        async def night(k):
            s = f"C{k}-{run}"
            await post(c, ev(1, s))
            evs = [ev(i, s) for i in range(2, 8)]
            random.shuffle(evs)

            async def one(j, e):
                await asyncio.sleep(0.03 * j)
                return e["seq"], await post(c, e)
            res = dict(await asyncio.gather(*(one(j, e) for j, e in enumerate(evs))))
            exp = {d["event"]["seq"]: d for d in NIGHT["deliveries"]}
            return all(res[q][0] == 200 and res[q][1]["decision"] == exp[q]["body"]["decision"]
                       and res[q][1].get("balance_after") == exp[q]["body"].get("balance_after")
                       for q in res), res
        outs = await asyncio.gather(*(night(k) for k in range(5)))
        check("5 concurrent shuffled sessions", all(o[0] for o in outs), [o[1] for o in outs if not o[0]])
    print("ALL PASS" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")


asyncio.run(main())

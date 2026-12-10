"""Replay a night file against a running service and compare with the expected responses.

usage: python tests/replay.py <night.json> <base_url> [sid_suffix]
"seq" deliveries are sent one at a time; "ooo" blocks are sent concurrently in
waves[block].order with a ~50 ms stagger.
"""
import asyncio
import copy
import json
import sys

import httpx

FIELDS = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts")


def compare(exp_status, exp_body, status, body):
    errs = []
    if status != exp_status:
        errs.append(f"status {status} != {exp_status}")
    if exp_status != 200:
        if body != exp_body:
            errs.append(f"body {body} != {exp_body}")
        return errs
    for f in FIELDS:
        if f not in exp_body:
            continue
        if f == "facts":
            got = body.get("facts") or {}
            for k, v in exp_body["facts"].items():
                if got.get(k, None) != v or (k not in got and v is not None):
                    errs.append(f"facts[{k}] {got.get(k, '<absent>')!r} != {v!r}")
        elif body.get(f) != exp_body[f]:
            errs.append(f"{f} {body.get(f)!r} != {exp_body[f]!r}")
    return errs


async def send(client, url, d, suffix):
    ev = copy.deepcopy(d["event"])
    ev["session_id"] += suffix
    r = await client.post(url, json=ev)
    try:
        body = r.json()
    except Exception:
        body = r.text
    return d, r.status_code, body


async def main(path, base, suffix=""):
    night = json.load(open(path, encoding="utf-8"))
    url = base.rstrip("/") + "/decide"
    dels = night["deliveries"]
    results = []
    async with httpx.AsyncClient(timeout=10) as client:
        i = 0
        while i < len(dels):
            d = dels[i]
            if d["wave"] == "seq":
                results.append(await send(client, url, d, suffix))
                i += 1
                continue
            block = d["block"]
            group = []
            while i < len(dels) and dels[i]["wave"] == "ooo" and dels[i].get("block") == block:
                group.append(dels[i])
                i += 1
            order = night["waves"][block]["order"]
            by_seq = {}
            for g in group:
                by_seq.setdefault(g["event"]["seq"], []).append(g)
            ordered = [x for s in order for x in by_seq.pop(s, [])] + [x for v in by_seq.values() for x in v]

            async def delayed(k, g):
                await asyncio.sleep(0.05 * k)
                return await send(client, url, g, suffix)
            results += await asyncio.gather(*(delayed(k, g) for k, g in enumerate(ordered)))
    ok = 0
    for d, status, body in sorted(results, key=lambda x: x[0]["event"]["seq"]):
        errs = compare(d["status"], d["body"], status, body)
        seq = d["event"]["seq"]
        if errs:
            print(f"FAIL seq {seq} {d['event']['type']}: " + "; ".join(errs))
            print(f"     got: {json.dumps(body, ensure_ascii=False)}")
        else:
            ok += 1
            print(f"PASS seq {seq} {d['event']['type']}")
    print(f"{ok}/{len(results)} passed")
    return ok == len(results)


if __name__ == "__main__":
    good = asyncio.run(main(*sys.argv[1:]))
    sys.exit(0 if good else 1)

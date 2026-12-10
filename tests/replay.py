"""Replay a Night file against the app (in-process by default, or a URL) and diff every answer.

python tests/replay.py tests/Night_Watch_Night_0.json            # in-process
python tests/replay.py tests/Night_Watch_Night_0.json http://127.0.0.1:8000
"""
import asyncio, json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import httpx

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "error")


def compare(exp_status, exp, status, got):
    errs = []
    if status != exp_status:
        errs.append(f"status {status} != {exp_status}")
    for k in GRADED:
        if k in exp and exp.get(k) != got.get(k):
            errs.append(f"{k}: {got.get(k)!r} != {exp.get(k)!r}")
    for k, v in (exp.get("facts") or {}).items():
        if (got.get("facts") or {}).get(k, "<absent>") != v:
            errs.append(f"facts.{k}: {(got.get('facts') or {}).get(k, '<absent>')!r} != {v!r}")
    return errs


async def run(path, url=None):
    night = json.load(open(path))
    if url:
        client = httpx.AsyncClient(base_url=url, timeout=10)
    else:
        from main import app
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=10)
    dels = night["deliveries"]
    i, fails = 0, 0
    async with client:
        while i < len(dels):
            group = [dels[i]]
            if dels[i]["wave"] != "seq":
                while i + len(group) < len(dels) and dels[i + len(group)]["wave"] == dels[i]["wave"]:
                    group.append(dels[i + len(group)])

            async def send(d, delay):
                await asyncio.sleep(delay)
                r = await client.post("/decide", content=json.dumps(d["event"]))
                return d, r.status_code, r.json()
            res = await asyncio.gather(*[send(d, k * 0.02) for k, d in enumerate(group)])
            for d, st, body in res:
                errs = compare(d["status"], d["body"], st, body)
                tag = "OK  " if not errs else "FAIL"
                fails += bool(errs)
                print(f"{tag} seq {d['event'].get('seq')} {d['event'].get('type')}: {body.get('decision', body.get('error'))} {'; '.join(errs)}")
            i += len(group)
    print(f"{len(dels) - fails}/{len(dels)} deliveries match")
    return fails


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(run(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)) else 0)

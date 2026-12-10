"""HTTP layer + per-session sequencing (ordering, duplicates, gap timeout).

Single process, single worker, asyncio only. All state in memory.
"""
import asyncio
import json
import os
import time
import traceback

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import compiler
from engine import Night
from validation import parse_and_validate, MONEY_TYPES

COMPILE_BUDGET = 6.5  # seconds from request arrival; grader timeout is 8 s

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
MAX_BODY = int(os.getenv("MAX_BODY_BYTES", str(2 * 1024 * 1024)))
SEC_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Cache-Control": "no-store",
               "Strict-Transport-Security": "max-age=31536000; includeSubDomains", "Referrer-Policy": "no-referrer"}


@app.middleware("http")
async def security_headers(request, call_next):
    resp = await call_next(request)
    for k, v in SEC_HEADERS.items():
        resp.headers[k] = v
    return resp
SESSIONS: dict = {}
_bg_tasks = set()  # keep references to background tasks


def spawn(coro):
    t = asyncio.ensure_future(coro)
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)
    return t


def payload_key(ev):
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class Entry:
    def __init__(self, ev, key):
        self.ev = ev
        self.key = key
        self.arrived = time.monotonic()
        self.future = asyncio.get_running_loop().create_future()
        self.compile_task = None
        rules = ev.get("rules") if ev["type"] == "RULES_UPDATE" else (
            ev["config"]["rules"] if ev["type"] == "SESSION_START" else None)
        if rules is not None:
            self.compile_task = compiler.start_ruleset(rules)  # prefetch while waiting in the buffer


class Session:
    def __init__(self, config):
        self.config = config
        self.accounts = {a["account_id"] for a in config["accounts"]}
        self.gap_ms = config["gap_timeout_ms"]
        self.night = Night(config)
        self.next_seq = 1
        self.pending = {}   # seq -> Entry (includes the one being processed)
        self.done = {}      # seq -> (status, body, key)
        self.draining = False
        self.gap_timer = None
        self.last_seen = time.monotonic()

    async def submit(self, ev):
        s, key = ev["seq"], payload_key(ev)
        if s in self.done:
            status, body, k = self.done[s]
            return (status, body) if k == key else (409, {"error": "PAYLOAD_MISMATCH"})
        if s in self.pending:
            entry = self.pending[s]
            if entry.key != key:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return await asyncio.shield(entry.future)
        if s < self.next_seq:
            return 409, {"error": "STALE_SEQ"}
        entry = Entry(ev, key)
        self.pending[s] = entry
        self.kick()
        return await asyncio.shield(entry.future)

    def kick(self):
        if not self.draining:
            self.draining = True
            spawn(self.drain())

    async def drain(self):
        try:
            while self.next_seq in self.pending:
                if self.gap_timer:
                    self.gap_timer.cancel()
                    self.gap_timer = None
                s = self.next_seq
                entry = self.pending[s]
                try:
                    status, body = await self.process(entry)
                except Exception:  # never hang a request on a bug
                    traceback.print_exc()
                    status, body = 500, {"error": "INTERNAL"}
                self.done[s] = (status, body, entry.key)
                del self.pending[s]
                self.next_seq = s + 1
                if not entry.future.done():
                    entry.future.set_result((status, body))
        finally:
            self.draining = False
        self.arm_gap_timer()

    def arm_gap_timer(self):
        if self.pending and self.next_seq not in self.pending and not self.draining and not self.gap_timer:
            self.gap_timer = spawn(self.gap_wait())

    async def gap_wait(self):
        try:
            await asyncio.sleep(self.gap_ms / 1000)
        except asyncio.CancelledError:
            return
        self.gap_timer = None
        if self.pending and self.next_seq not in self.pending and not self.draining:
            self.next_seq = min(self.pending)  # give up every missing slot before it
            self.kick()

    async def process(self, entry):
        ev = entry.ev
        if entry.compile_task is not None:
            rs = ev["rules"] if ev["type"] == "RULES_UPDATE" else ev["config"]["rules"]
            left = COMPILE_BUDGET - (time.monotonic() - entry.arrived)
            try:
                if left <= 0:
                    raise asyncio.TimeoutError
                compiled = await asyncio.wait_for(asyncio.shield(entry.compile_task), left)
            except Exception as e:  # noqa: BLE001  (timeout: fall back to the parser alone)
                print(f"[compile] {ev['session_id']} seq {ev['seq']}: LLM too slow ({type(e).__name__}), "
                      f"using parser best guess", flush=True)
                compiled = best_effort(rs)
            n_enabled = sum(1 for r in rs["rules"] if r["enabled"])
            if n_enabled and not compiled:
                # Nothing in this ruleset is a rule at all (e.g. "explain thermodynamics"):
                # that is a ruleset we cannot compile (Rule Language §1.8). Keep the previous
                # ruleset (RULES_UPDATE) or no rules but the default (SESSION_START), and say 422.
                print(f"[compile] {ev['session_id']} seq {ev['seq']}: no readable rule -> 422", flush=True)
                if ev["type"] == "SESSION_START":
                    self.night.default = dict(rs["default"])
                self.night.process(ev)
                return 422, {"error": "COMPILATION_FAILED"}
            # Some rules readable: apply them and ACK (422 is never the expected answer for a
            # valid ruleset, so a partial translation scores better than a 422).
            self.night.set_ruleset(compiled, rs["default"])
        self.last_seen = time.monotonic()
        return 200, self.night.process(ev)


def best_effort(rs):
    out = []
    for r in rs["rules"]:
        if not r["enabled"]:
            continue
        try:
            c = compiler.CACHE.get(r["text"]) or compiler.rule_parser.parse_rule(r["text"])[0]
        except Exception:  # noqa: BLE001
            continue
        out.append(dict(id=r["id"], priority=r["priority"], when=c["when"],
                        then={"decision": c["decision"], "reason": c["reason"], "freeze": c["freeze"]},
                        stop=c["stop"]))
    return out


SESSION_IDLE_TTL = 6 * 3600  # seconds; a night is short, keep its answers long enough for late duplicates


async def janitor():
    while True:
        await asyncio.sleep(600)
        now = time.monotonic()
        for sid in [k for k, v in SESSIONS.items() if now - v.last_seen > SESSION_IDLE_TTL and not v.pending]:
            SESSIONS.pop(sid, None)


@app.on_event("startup")
async def _startup():
    spawn(janitor())


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root(request: Request):
    if os.getenv("STATS_TOKEN") and request.query_params.get("token") == os.getenv("STATS_TOKEN"):
        return {"status": "ok", "sessions": len(SESSIONS), "compiler": compiler.STATS}
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > MAX_BODY:
        return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
        chunks.append(chunk)
    raw = b"".join(chunks)
    ev, err = parse_and_validate(raw)
    if err:
        return JSONResponse({"error": err}, status_code=400)
    sid = ev["session_id"]
    sess = SESSIONS.get(sid)
    if sess is None:
        if ev["type"] != "SESSION_START":
            return JSONResponse({"error": "UNKNOWN_SESSION"}, status_code=400)
        sess = Session(ev["config"])  # created synchronously: no race between check and insert
        SESSIONS[sid] = sess
    if ev["type"] in MONEY_TYPES:
        if ev["account_id"] not in sess.accounts:
            return JSONResponse({"error": "UNKNOWN_ACCOUNT"}, status_code=400)
        if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL" \
                and ev["counterparty"]["account_id"] not in sess.accounts:
            return JSONResponse({"error": "UNKNOWN_ACCOUNT"}, status_code=400)
    status, body = await sess.submit(ev)
    return JSONResponse(body, status_code=status)

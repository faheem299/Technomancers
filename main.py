"""HTTP layer + per-session sequencing (ordering, duplicates, gap timeout).

Single process, single worker, asyncio only. All state in memory.
"""
import asyncio
import json
import time
import traceback

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import compiler
from engine import Night
from validation import parse_and_validate, MONEY_TYPES

COMPILE_BUDGET = 5.5  # seconds from request arrival; grader timeout is 8 s → 2.5 s margin

app = FastAPI()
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
            left = COMPILE_BUDGET - (time.monotonic() - entry.arrived)
            try:
                if left <= 0:
                    raise asyncio.TimeoutError
                compiled = await asyncio.wait_for(asyncio.shield(entry.compile_task), left)
            except Exception as e:  # timeout or bad LLM output
                print(f"[compile] {ev['session_id']} seq {ev['seq']}: FAILED ({type(e).__name__}: {e})", flush=True)
                self.night.process(ev)  # still part of history
                # For SESSION_START: retry in background so later transactions still get rules.
                # Rules are None until compile succeeds; default decision covers the gap.
                if ev["type"] == "SESSION_START":
                    rs = ev["config"]["rules"]
                    spawn(self._bg_compile(rs))
                return 422, {"error": "COMPILATION_FAILED"}
            rs = ev["rules"] if ev["type"] == "RULES_UPDATE" else ev["config"]["rules"]
            self.night.set_ruleset(compiled, rs["default"])
        return 200, self.night.process(ev)

    async def _bg_compile(self, rs):
        try:
            compiled = await compiler.start_ruleset(rs)
            self.night.set_ruleset(compiled, rs["default"])
            print(f"[compile] bg retry succeeded, {len(compiled)} rules applied", flush=True)
        except Exception as e:
            print(f"[compile] bg retry failed: {e}", flush=True)


@app.get("/health")
async def health():
    return {"status": "ok"}


_DECIDE_EXAMPLE = {
    "session_id": "S-001", "seq": 1, "type": "SESSION_START",
    "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
    "config": {
        "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
        "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
        "accounts": [{"account_id": "A-001", "customer_id": "C-001", "balance": 100000}],
        "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}
    }
}

@app.post("/decide", openapi_extra={
    "requestBody": {
        "required": True,
        "content": {"application/json": {
            "schema": {"type": "object", "description": "Any valid Night Watch event payload"},
            "example": _DECIDE_EXAMPLE
        }}
    }
})
async def decide(request: Request):
    raw = await request.body()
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

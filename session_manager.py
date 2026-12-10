"""Per-session isolated state, out-of-order sequencer, idempotency, and bank ledger."""
from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from compiler import CompilationError, compile_ruleset
from models import (
    DHAKA_TZ,
    MONEY_IN_TYPES,
    MONEY_OUT_TYPES,
    parse_ts,
    validate_envelope_and_fields,
)
from rule_engine import evaluate_ruleset

ACK_BODY = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def canonical_payload(event: dict) -> str:
    filtered = {k: v for k, v in event.items() if k != "received_at"}
    return json.dumps(filtered, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _format_explanation(
    decision: str,
    reason_codes: List[str],
    matched_rules: List[str],
    facts: Optional[Dict[str, Any]] = None,
) -> str:
    reasons_str = ", ".join(reason_codes)
    if matched_rules:
        rules_str = ", ".join(matched_rules)
        base = f"{decision} by {rules_str} ({reasons_str})"
    else:
        base = f"{decision} ({reasons_str})"
    if facts:
        fact_items = ", ".join(
            f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in facts.items()
        )
        return f"{base}; facts: {fact_items}."
    return f"{base}."


class SessionState:
    """Isolated state for one simulated night (one session_id)."""

    def __init__(self, session_id: str, config: dict) -> None:
        self.session_id = session_id
        self.hold_capacity_per_hour: int = config["hold_capacity_per_hour"]
        self.gap_timeout_ms: int = config["gap_timeout_ms"]

        self.accounts: Set[str] = set()
        self.balances: Dict[str, int] = {}
        for acc in config["accounts"]:
            aid = acc["account_id"]
            self.accounts.add(aid)
            self.balances[aid] = acc["balance"]

        self.frozen_accounts: Set[str] = set()
        self.holds_per_hour: Dict[Tuple[int, int, int, int], int] = defaultdict(int)
        # open_holds[seq] = (account_id, amount, is_internal, counterparty_account_id)
        self.open_holds: Dict[int, Tuple[str, int, bool, Optional[str]]] = {}
        self.confirmed_fraud_payees: Set[str] = set()
        self.beneficiary_add_ts: Dict[Tuple[str, str], datetime] = {}

        # Active compiled ruleset
        default_obj = config["rules"].get("default", {"decision": "APPROVE", "reason": "NONE"})
        self.active_ruleset: dict = {
            "version": config["rules"].get("version", ""),
            "default": default_obj,
            "rules": [],
        }

        # History of processed events in seq order: List[(event_ts, event_dict)]
        self.history: List[Tuple[datetime, dict]] = []

        # Sequencing & idempotency
        self.next_seq: int = 1
        self.processed: Dict[int, Tuple[int, dict]] = {}
        self.processed_payloads: Dict[int, str] = {}
        self.processed_events: Dict[int, dict] = {}

        self.ended_at: Optional[float] = None
        # Pending buffered events: seq -> (canonical_str, event_dict, asyncio.Future)
        self.pending: Dict[int, Tuple[str, dict, asyncio.Future]] = {}
        self._gap_timer: Optional[asyncio.TimerHandle] = None
        self._drain_task: Optional[asyncio.Task] = None
        self._draining: bool = False

    def _cancel_gap_timer(self) -> None:
        if self._gap_timer is not None:
            self._gap_timer.cancel()
            self._gap_timer = None

    def _ensure_gap_timer(self) -> None:
        if not self.pending or self._draining:
            return
        if self.next_seq in self.pending:
            return
        if self._gap_timer is not None:
            return
        loop = asyncio.get_running_loop()
        delay = max(0.0, self.gap_timeout_ms / 1000.0)
        self._gap_timer = loop.call_later(delay, self._on_gap_timeout)

    def _on_gap_timeout(self) -> None:
        self._gap_timer = None
        if not self.pending:
            return
        if self.next_seq not in self.pending:
            # Give up missing seq(s) and jump to earliest buffered seq
            self.next_seq = min(self.pending.keys())
            self._schedule_drain()

    def _schedule_drain(self) -> None:
        if self._draining:
            return
        if self.next_seq in self.pending:
            self._cancel_gap_timer()
            self._draining = True
            self._drain_task = asyncio.create_task(self._drain_loop())
        else:
            self._ensure_gap_timer()

    async def _drain_loop(self) -> None:
        try:
            while self.next_seq in self.pending:
                seq = self.next_seq
                canon, event, fut = self.pending.pop(seq)
                try:
                    result = await self._execute_in_order(event)
                except Exception as exc:
                    if not fut.done():
                        fut.set_exception(exc)
                    self.next_seq = seq + 1
                    continue
                self.processed[seq] = result
                self.processed_payloads[seq] = canon
                self.processed_events[seq] = event
                self.next_seq = seq + 1
                if not fut.done():
                    fut.set_result(result)
        finally:
            self._draining = False
            if self.next_seq in self.pending:
                self._schedule_drain()
            elif self.pending:
                self._ensure_gap_timer()

    async def submit_event(self, event: dict) -> Tuple[int, dict]:
        """Submit a validated event to this session (handles idempotency, OOO, STALE_SEQ)."""
        seq: int = event["seq"]
        canon = canonical_payload(event)

        # 1. Already processed?
        if seq in self.processed:
            if self.processed_payloads[seq] == canon:
                return self.processed[seq]
            return (409, {"error": "PAYLOAD_MISMATCH"})

        # 2. Currently buffered in pending?
        if seq in self.pending:
            pend_canon, _, pend_fut = self.pending[seq]
            if pend_canon == canon:
                return await asyncio.shield(pend_fut)
            return (409, {"error": "PAYLOAD_MISMATCH"})

        # 3. Past next_seq and never processed -> STALE_SEQ
        if seq < self.next_seq:
            return (409, {"error": "STALE_SEQ"})

        if len(self.pending) >= 200:
            return (503, {"error": "QUEUE_FULL"})

        # 4. Enqueue into pending and wait for our turn
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self.pending[seq] = (canon, event, fut)

        if seq == self.next_seq:
            self._schedule_drain()
        else:
            self._ensure_gap_timer()

        return await asyncio.shield(fut)

    async def _execute_in_order(self, event: dict) -> Tuple[int, dict]:
        """Process a single event strictly at its seq turn."""
        etype = event["type"]
        seq = event["seq"]
        event_ts = parse_ts(event["ts"])
        assert event_ts is not None

        if etype == "SESSION_START":
            try:
                self.active_ruleset = await compile_ruleset(event["config"]["rules"])
            except CompilationError:
                # Night still exists with empty ruleset; return 422
                self.history.append((event_ts, event))
                return (422, {"error": "COMPILATION_FAILED"})
            self.history.append((event_ts, event))
            return (200, ACK_BODY)

        if etype == "RULES_UPDATE":
            try:
                new_rs = await compile_ruleset(event["rules"])
                self.active_ruleset = new_rs
            except CompilationError:
                # Keep previous ruleset; event takes its seq turn
                self.history.append((event_ts, event))
                return (422, {"error": "COMPILATION_FAILED"})
            self.history.append((event_ts, event))
            return (200, ACK_BODY)

        if etype == "SESSION_END":
            import time as _t
            self.ended_at = _t.monotonic()
            self.history.append((event_ts, event))
            return (200, ACK_BODY)

        if etype == "BENEFICIARY_ADD":
            cid = event["customer"]["id"]
            bid = event["beneficiary"]["account_id"]
            self.beneficiary_add_ts[(cid, bid)] = event_ts
            self.history.append((event_ts, event))
            return (200, ACK_BODY)

        if etype == "ANALYST_VERDICT":
            ref_seq = event["ref_seq"]
            verdict = event["verdict"]
            ref_ev = self.processed_events.get(ref_seq)
            if verdict == "FRAUD" and ref_ev is not None and ref_ev.get("type") == "TRANSFER":
                self.confirmed_fraud_payees.add(ref_ev["counterparty"]["account_id"])
            if ref_seq in self.open_holds:
                acc_id, amt, is_internal, cp_acc_id = self.open_holds.pop(ref_seq)
                if verdict == "FRAUD":
                    self.balances[acc_id] += amt
                elif verdict == "LEGIT":
                    if is_internal and cp_acc_id is not None:
                        self.balances[cp_acc_id] += amt
            self.history.append((event_ts, event))
            return (200, ACK_BODY)

        if etype not in MONEY_IN_TYPES and etype not in MONEY_OUT_TYPES:
            # LOGIN, SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET
            self.history.append((event_ts, event))
            return (200, ACK_BODY)

        # =====================================================================
        # Decision Pipeline (Problem Statement §10.2)
        # =====================================================================
        account_id = event["account_id"]
        amount = event["amount"]

        # Step 1: Money coming in (SALARY_CREDIT, REMITTANCE_IN)
        if etype in MONEY_IN_TYPES:
            self.balances[account_id] += amount
            bal_after = self.balances[account_id]
            self.history.append((event_ts, event))
            return (
                200,
                {
                    "decision": "APPROVE",
                    "reason_codes": ["NONE"],
                    "matched_rules": [],
                    "actions": [],
                    "balance_after": bal_after,
                    "explanation": _format_explanation("APPROVE", ["NONE"], []),
                },
            )

        # Money-out events (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY)
        # Step 2: Frozen account
        if account_id in self.frozen_accounts:
            bal_after = self.balances[account_id]
            self.history.append((event_ts, event))
            return (
                200,
                {
                    "decision": "DECLINE",
                    "reason_codes": ["ACCOUNT_FROZEN"],
                    "matched_rules": [],
                    "actions": [],
                    "balance_after": bal_after,
                    "explanation": _format_explanation("DECLINE", ["ACCOUNT_FROZEN"], []),
                },
            )

        # Step 3: Funds check
        bal_before = self.balances[account_id]
        if bal_before < amount:
            self.history.append((event_ts, event))
            return (
                200,
                {
                    "decision": "DECLINE",
                    "reason_codes": ["INSUFFICIENT_FUNDS"],
                    "matched_rules": [],
                    "actions": [],
                    "balance_after": bal_before,
                    "explanation": _format_explanation("DECLINE", ["INSUFFICIENT_FUNDS"], []),
                },
            )

        # Step 4: Rule engine
        decision, reason_codes, matched_rules, should_freeze, facts_out = evaluate_ruleset(
            compiled_ruleset=self.active_ruleset,
            event=event,
            event_ts=event_ts,
            account_balance=bal_before,
            confirmed_fraud_payees=self.confirmed_fraud_payees,
            beneficiary_add_ts=self.beneficiary_add_ts,
            history=self.history,
        )

        # Step 5: Hold capacity (by Dhaka hour)
        if decision == "HOLD":
            dt_dhaka = event_ts.astimezone(DHAKA_TZ)
            hour_key = (dt_dhaka.year, dt_dhaka.month, dt_dhaka.day, dt_dhaka.hour)
            if self.holds_per_hour[hour_key] >= self.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.holds_per_hour[hour_key] += 1

        # Step 6: Freeze
        actions: List[dict] = []
        if decision == "DECLINE" and should_freeze:
            self.frozen_accounts.add(account_id)
            actions = [{"type": "FREEZE", "account_id": account_id}]

        # Step 7: Apply money effect and store
        is_internal = etype == "TRANSFER" and event.get("rail") == "INTERNAL"
        cp_acc_id = event["counterparty"]["account_id"] if is_internal else None

        if decision == "APPROVE":
            self.balances[account_id] -= amount
            if is_internal and cp_acc_id is not None:
                self.balances[cp_acc_id] += amount
        elif decision == "HOLD":
            self.balances[account_id] -= amount
            self.open_holds[seq] = (account_id, amount, is_internal, cp_acc_id)
        # DECLINE changes nothing

        bal_after = self.balances[account_id]
        self.history.append((event_ts, event))

        return (
            200,
            {
                "decision": decision,
                "reason_codes": reason_codes,
                "matched_rules": matched_rules,
                "actions": actions,
                "balance_after": bal_after,
                "facts": facts_out,
                "explanation": _format_explanation(decision, reason_codes, matched_rules, facts_out),
            },
        )


class NightWatchEngine:
    """Top-level manager isolating all simulated nights by session_id."""

    def __init__(self, max_sessions: int = 500) -> None:
        self.sessions: Dict[str, SessionState] = {}
        self.max_sessions = max_sessions

    def _evict_completed_if_needed(self) -> None:
        if len(self.sessions) < self.max_sessions:
            return
        ended = [(s.ended_at or 0.0, sid) for sid, s in self.sessions.items() if s.ended_at is not None]
        ended.sort()
        for _, sid in ended[: max(1, len(self.sessions) - self.max_sessions + 50)]:
            self.sessions.pop(sid, None)

    async def handle_request(self, event: Any) -> Tuple[int, dict]:
        known = set(self.sessions.keys())
        sid = event.get("session_id") if isinstance(event, dict) else None
        existing = self.sessions.get(sid) if isinstance(sid, str) else None
        session_accounts = existing.accounts if existing is not None else None

        err = validate_envelope_and_fields(event, known, session_accounts)
        if err is not None:
            return (err[0], {"error": err[1]})

        assert isinstance(event, dict)
        sid = event["session_id"]
        etype = event["type"]

        if etype == "SESSION_START":
            if sid not in self.sessions:
                self._evict_completed_if_needed()
                self.sessions[sid] = SessionState(sid, event["config"])
            return await self.sessions[sid].submit_event(event)

        return await self.sessions[sid].submit_event(event)

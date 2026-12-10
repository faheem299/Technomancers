"""
Per-session state: balances, holds, freezes, history, ordering buffer.
"""
import asyncio
from datetime import datetime, timezone, timedelta
from typing import Optional

DHAKA = timezone(timedelta(hours=6))
MONEY_OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}


def dhaka_hour(ts: str) -> int:
    dt = datetime.fromisoformat(ts).astimezone(DHAKA)
    return dt.hour


class Session:
    def __init__(self, session_id: str, config: dict, compiled_ruleset: dict):
        self.session_id = session_id
        self.config = config
        self.gap_timeout_ms = config.get("gap_timeout_ms", 1500)

        # Balances: account_id -> available balance
        self.balances: dict[str, int] = {}
        for acc in config.get("accounts", []):
            self.balances[acc["account_id"]] = acc["balance"]

        # Frozen accounts
        self.frozen: set[str] = set()

        # Holds: seq -> {account_id, amount, resolved}
        self.holds: dict[int, dict] = {}

        # Confirmed fraud payees
        self.confirmed_fraud_payees: set[str] = set()

        # Event history (processed, in seq order)
        self.history: list[dict] = []

        # Stored responses: seq -> response dict
        self.responses: dict[int, dict] = {}

        # Current ruleset
        self.ruleset = compiled_ruleset

        # Hold capacity: dhaka_hour_str -> count
        self.hold_capacity_used: dict[str, int] = {}
        self.hold_capacity_per_hour = config.get("hold_capacity_per_hour", 5)

        # Next expected seq
        self.next_seq: int = 2  # seq=1 is SESSION_START

        # Buffer for out-of-order events: seq -> (event, received_time)
        self.buffer: dict[int, tuple] = {}

        # Lock for concurrent access
        self.lock = asyncio.Lock()

        # Gap timeout futures: seq -> asyncio.Event
        self.gap_events: dict[int, asyncio.Event] = {}

        # Session ended flag
        self.ended = False

        # Account -> customer_id mapping
        self.account_customer: dict[str, str] = {}
        for acc in config.get("accounts", []):
            self.account_customer[acc["account_id"]] = acc["customer_id"]

    def update_ruleset(self, compiled_ruleset: dict):
        self.ruleset = compiled_ruleset

    def get_hold_capacity_key(self, ts: str) -> str:
        dt = datetime.fromisoformat(ts).astimezone(DHAKA)
        return f"{dt.year}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}"

    def hold_capacity_available(self, ts: str) -> bool:
        key = self.get_hold_capacity_key(ts)
        used = self.hold_capacity_used.get(key, 0)
        return used < self.hold_capacity_per_hour

    def consume_hold_capacity(self, ts: str):
        key = self.get_hold_capacity_key(ts)
        self.hold_capacity_used[key] = self.hold_capacity_used.get(key, 0) + 1

    def apply_money_effect(self, event: dict, decision: str, seq: int):
        account_id = event.get("account_id")
        amount = event.get("amount", 0)
        etype = event.get("type")

        if etype in MONEY_IN_TYPES:
            self.balances[account_id] = self.balances.get(account_id, 0) + amount
            # Credit receiving account for INTERNAL transfer (handled separately in ANALYST_VERDICT)
        elif decision == "APPROVE":
            self.balances[account_id] = self.balances.get(account_id, 0) - amount
            # Credit receiving account immediately for INTERNAL
            if etype == "TRANSFER" and event.get("rail") == "INTERNAL":
                cp_account = event.get("counterparty", {}).get("account_id")
                if cp_account and cp_account in self.balances:
                    self.balances[cp_account] += amount
        elif decision == "HOLD":
            self.balances[account_id] = self.balances.get(account_id, 0) - amount
            self.holds[seq] = {
                "account_id": account_id,
                "amount": amount,
                "event": event,
                "resolved": False,
            }

    def apply_analyst_verdict(self, verdict_event: dict) -> Optional[dict]:
        """
        Process ANALYST_VERDICT. Returns money effect info or None.
        """
        ref_seq = verdict_event.get("ref_seq")
        verdict = verdict_event.get("verdict")

        hold = self.holds.get(ref_seq)
        if not hold or hold.get("resolved"):
            return None

        held_event = hold["event"]
        account_id = hold["account_id"]
        amount = hold["amount"]

        if verdict == "FRAUD":
            # Release: return reserved amount to sender
            self.balances[account_id] = self.balances.get(account_id, 0) + amount
            hold["resolved"] = True

            # Mark payee as confirmed fraudster
            cp_account = held_event.get("counterparty", {}).get("account_id")
            if cp_account:
                self.confirmed_fraud_payees.add(cp_account)

        elif verdict == "LEGIT":
            # Capture: reservation becomes final debit (already debited from balance)
            # Credit receiving account if INTERNAL
            if held_event.get("type") == "TRANSFER" and held_event.get("rail") == "INTERNAL":
                cp_account = held_event.get("counterparty", {}).get("account_id")
                if cp_account and cp_account in self.balances:
                    self.balances[cp_account] += amount
            hold["resolved"] = True

        return hold

    def add_to_history(self, event: dict):
        self.history.append(event)
        # Keep sorted by seq
        self.history.sort(key=lambda e: e.get("seq", 0))

    def get_history_before(self, event: dict) -> list:
        """History events with seq < current event's seq."""
        seq = event.get("seq", 0)
        return [h for h in self.history if h.get("seq", 0) < seq]

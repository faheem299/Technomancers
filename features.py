"""Built-in facts and all 45 historical feature computations for Night Watch."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from models import (
    BUILTIN_FACTS,
    DHAKA_TZ,
    MONEY_OUT_TYPES,
    is_strict_int,
    parse_date,
    parse_ts,
)

MISSING = object()


def get_event_path(event: dict, path: str) -> Any:
    """
    Resolve a dotted path on an event dict (without leading 'event.').
    Returns MISSING if absent or None. Empty string "" is present.
    """
    cur: Any = event
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
            if cur is None:
                return MISSING
        else:
            return MISSING
    return cur


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    kind: str  # "count", "sum", "max", "distinct", "last", "mins_since"
    event_types: Set[str]
    key_path: str  # dotted path on event (without 'event.')
    window_mins: Optional[int] = None
    include_current: bool = False
    value_path: Optional[str] = None  # for sum, max, distinct, last
    filter_fn: Optional[Callable[[dict], bool]] = None


def _filter_success_false(ev: dict) -> bool:
    return ev.get("success") is False


def _filter_success_true(ev: dict) -> bool:
    return ev.get("success") is True


def _filter_amount_gte_10000(ev: dict) -> bool:
    amt = ev.get("amount")
    return is_strict_int(amt) and amt >= 10000


def _filter_amount_lte_100(ev: dict) -> bool:
    amt = ev.get("amount")
    return is_strict_int(amt) and amt <= 100


def _filter_counterparty_first_seen_missing(ev: dict) -> bool:
    cp = ev.get("counterparty")
    if not isinstance(cp, dict):
        return True
    return cp.get("first_seen") is None


def _build_feature_specs() -> Dict[str, FeatureSpec]:
    specs: List[FeatureSpec] = [
        # f.agents_90m
        FeatureSpec(
            "f.agents_90m", "distinct", {"MFS_CASHOUT"}, "account_id",
            window_mins=90, include_current=True, value_path="agent_id",
        ),
        # f.bills_20m
        FeatureSpec(
            "f.bills_20m", "count", {"BILL_PAY"}, "account_id",
            window_mins=20, include_current=False,
        ),
        # f.card_30m, f.card_cnt_5m, f.card_count_10m, f.card_txn_15m
        FeatureSpec("f.card_30m", "count", {"CARD_TXN"}, "card_id", window_mins=30),
        FeatureSpec("f.card_cnt_5m", "count", {"CARD_TXN"}, "card_id", window_mins=5),
        FeatureSpec("f.card_count_10m", "count", {"CARD_TXN"}, "card_id", window_mins=10),
        FeatureSpec("f.card_txn_15m", "count", {"CARD_TXN"}, "card_id", window_mins=15),
        # f.card_max_120m (include_current=True), f.card_max_30m
        FeatureSpec(
            "f.card_max_120m", "max", {"CARD_TXN"}, "card_id",
            window_mins=120, include_current=True, value_path="amount",
        ),
        FeatureSpec(
            "f.card_max_30m", "max", {"CARD_TXN"}, "card_id",
            window_mins=30, include_current=False, value_path="amount",
        ),
        # f.cash_count_60m, f.cash_max_45m, f.cashouts_10m
        FeatureSpec("f.cash_count_60m", "count", {"MFS_CASHOUT"}, "customer.id", window_mins=60),
        FeatureSpec(
            "f.cash_max_45m", "max", {"MFS_CASHOUT"}, "account_id",
            window_mins=45, value_path="amount",
        ),
        FeatureSpec("f.cashouts_10m", "count", {"MFS_CASHOUT"}, "account_id", window_mins=10),
        # f.cp_senders_30m (include_current=True)
        FeatureSpec(
            "f.cp_senders_30m", "distinct", {"TRANSFER"}, "counterparty.account_id",
            window_mins=30, include_current=True, value_path="account_id",
        ),
        # f.cust_amt_60m
        FeatureSpec(
            "f.cust_amt_60m", "sum", {"TRANSFER", "LOGIN"}, "customer.id",
            window_mins=60, value_path="amount",
        ),
        # f.dev_big_60m
        FeatureSpec(
            "f.dev_big_60m", "count", {"TRANSFER", "MFS_CASHOUT"}, "device_id",
            window_mins=60, filter_fn=_filter_amount_gte_10000,
        ),
        # f.dev_fail_30m
        FeatureSpec(
            "f.dev_fail_30m", "count", {"LOGIN"}, "device_id",
            window_mins=30, filter_fn=_filter_success_false,
        ),
        # f.dev_people_60m
        FeatureSpec(
            "f.dev_people_60m", "distinct", {"LOGIN", "TRANSFER"}, "device_id",
            window_mins=60, value_path="customer.id",
        ),
        # f.devices_60m
        FeatureSpec(
            "f.devices_60m", "distinct", {"LOGIN"}, "customer.id",
            window_mins=60, value_path="device_id",
        ),
        # f.failed_25m + f.failed_logins_{20,30,45,60}m
        FeatureSpec(
            "f.failed_25m", "count", {"LOGIN"}, "customer.id",
            window_mins=25, filter_fn=_filter_success_false,
        ),
        # f.last_memo, f.last_out_memo, f.last_reset_method, f.new_device
        FeatureSpec("f.last_memo", "last", {"TRANSFER"}, "account_id", value_path="memo"),
        FeatureSpec(
            "f.last_out_memo", "last", {"TRANSFER", "MFS_CASHOUT"}, "account_id",
            value_path="memo",
        ),
        FeatureSpec("f.last_reset_method", "last", {"PASSWORD_RESET"}, "customer.id", value_path="method"),
        FeatureSpec("f.new_device", "last", {"DEVICE_CHANGE"}, "customer.id", value_path="new_device_id"),
        # mins_since_*
        FeatureSpec("f.mins_since_device_change", "mins_since", {"DEVICE_CHANGE"}, "customer.id"),
        FeatureSpec(
            "f.mins_since_fail", "mins_since", {"LOGIN"}, "customer.id",
            filter_fn=_filter_success_false,
        ),
        FeatureSpec(
            "f.mins_since_login", "mins_since", {"LOGIN"}, "customer.id",
            filter_fn=_filter_success_true,
        ),
        FeatureSpec("f.mins_since_out", "mins_since", MONEY_OUT_TYPES, "account_id"),
        FeatureSpec("f.mins_since_reset", "mins_since", {"PASSWORD_RESET"}, "customer.id"),
        FeatureSpec("f.mins_since_sim_swap", "mins_since", {"SIM_SWAP"}, "customer.id"),
        # f.out_cnt_60m
        FeatureSpec("f.out_cnt_60m", "count", MONEY_OUT_TYPES, "account_id", window_mins=60),
        # f.out_new_sum_90m
        FeatureSpec(
            "f.out_new_sum_90m", "sum", {"TRANSFER"}, "account_id",
            window_mins=90, value_path="amount",
            filter_fn=_filter_counterparty_first_seen_missing,
        ),
        # f.out_sum_30m_inc (include_current=True)
        FeatureSpec(
            "f.out_sum_30m_inc", "sum", MONEY_OUT_TYPES, "account_id",
            window_mins=30, include_current=True, value_path="amount",
        ),
        # f.payers_60m, f.senders_15m, f.senders_to_cp_60m
        FeatureSpec(
            "f.payers_60m", "distinct", {"TRANSFER"}, "counterparty.account_id",
            window_mins=60, include_current=False, value_path="account_id",
        ),
        FeatureSpec(
            "f.senders_15m", "distinct", {"TRANSFER"}, "counterparty.account_id",
            window_mins=15, include_current=True, value_path="account_id",
        ),
        FeatureSpec(
            "f.senders_to_cp_60m", "distinct", {"TRANSFER"}, "counterparty.account_id",
            window_mins=60, include_current=True, value_path="account_id",
        ),
        # f.small_card_10m
        FeatureSpec(
            "f.small_card_10m", "count", {"CARD_TXN"}, "card_id",
            window_mins=10, filter_fn=_filter_amount_lte_100,
        ),
        # f.tr_max_60m
        FeatureSpec(
            "f.tr_max_60m", "max", {"TRANSFER"}, "account_id",
            window_mins=60, value_path="amount",
        ),
    ]

    for n in (20, 30, 45, 60):
        specs.append(
            FeatureSpec(
                f"f.failed_logins_{n}m", "count", {"LOGIN"}, "customer.id",
                window_mins=n, filter_fn=_filter_success_false,
            )
        )
    for n in (10, 15, 20, 25, 30):
        specs.append(
            FeatureSpec(
                f"f.out_count_{n}m", "count", MONEY_OUT_TYPES, "account_id",
                window_mins=n,
            )
        )
    for n in (15, 30, 60, 90):
        specs.append(
            FeatureSpec(
                f"f.out_sum_{n}m", "sum", MONEY_OUT_TYPES, "account_id",
                window_mins=n, value_path="amount",
            )
        )

    return {s.name: s for s in specs}


FEATURE_SPECS: Dict[str, FeatureSpec] = _build_feature_specs()
ALL_GRADED_FACT_NAMES: Set[str] = BUILTIN_FACTS | set(FEATURE_SPECS.keys())


def compute_builtin_fact(
    name: str,
    event: dict,
    event_ts: datetime,
    account_balance: int,
    confirmed_fraud_payees: Set[str],
    beneficiary_add_ts: Dict[Tuple[str, str], datetime],
) -> Any:
    """Compute one of the 8 built-in facts. Returns MISSING if not applicable."""
    etype = event["type"]
    if etype not in MONEY_OUT_TYPES:
        return MISSING

    if name == "account.balance":
        return account_balance

    if name == "txn.hour":
        return event_ts.astimezone(DHAKA_TZ).hour

    if name == "txn.geo_is_home":
        geo = get_event_path(event, "geo")
        home = get_event_path(event, "customer.home_geo")
        if geo is MISSING or home is MISSING:
            return MISSING
        return geo == home

    if name == "txn.amount_pct_of_monthly_avg":
        amount = event["amount"]
        avg_out = event["customer"]["avg_monthly_out"]
        return (amount * 100) // max(1, avg_out)

    # Remaining 4 built-in facts are TRANSFER only
    if etype != "TRANSFER":
        return MISSING

    cp = event["counterparty"]
    if name == "counterparty.is_new":
        return cp["first_seen"] is None

    if name == "counterparty.first_seen_days":
        fs = cp["first_seen"]
        if fs is None:
            return MISSING
        fs_date = parse_date(fs)
        if fs_date is None:
            return MISSING
        event_date = event_ts.astimezone(DHAKA_TZ).date()
        return (event_date - fs_date.date()).days

    if name == "counterparty.confirmed_fraud":
        return cp["account_id"] in confirmed_fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        key = (event["customer"]["id"], cp["account_id"])
        last_ts = beneficiary_add_ts.get(key)
        if last_ts is None:
            return MISSING
        return int((event_ts - last_ts).total_seconds()) // 60

    return MISSING


def compute_feature(
    name: str,
    event: dict,
    event_ts: datetime,
    history: List[Tuple[datetime, dict]],
) -> Any:
    """Compute a feature from the keyword table. Returns MISSING if key missing or undefined."""
    spec = FEATURE_SPECS.get(name)
    if spec is None:
        return MISSING

    cur_key = get_event_path(event, spec.key_path)
    if cur_key is MISSING:
        return MISSING

    def _matches(ev: dict) -> bool:
        if ev.get("type") not in spec.event_types:
            return False
        k = get_event_path(ev, spec.key_path)
        if k is MISSING or type(k) is not type(cur_key) or k != cur_key:
            return False
        if spec.filter_fn is not None and not spec.filter_fn(ev):
            return False
        return True

    if spec.kind in ("last", "mins_since"):
        # Scan backwards through history (seq order == chronological order)
        for past_ts, past_ev in reversed(history):
            if _matches(past_ev):
                if spec.kind == "mins_since":
                    return int((event_ts - past_ts).total_seconds()) // 60
                # kind == "last"
                assert spec.value_path is not None
                val = get_event_path(past_ev, spec.value_path)
                return val  # MISSING if absent/None
        return MISSING

    # Windowed aggregations: [t - W, t] inclusive on both ends
    assert spec.window_mins is not None
    window_secs = spec.window_mins * 60
    candidates: List[dict] = []
    for past_ts, past_ev in reversed(history):
        delta = (event_ts - past_ts).total_seconds()
        if delta > window_secs:
            break
        if delta >= 0 and _matches(past_ev):
            candidates.append(past_ev)

    if spec.include_current and _matches(event):
        candidates.append(event)

    if spec.kind == "count":
        return len(candidates)

    if spec.kind == "sum":
        assert spec.value_path is not None
        total = 0
        for ev in candidates:
            v = get_event_path(ev, spec.value_path)
            if v is not MISSING and is_strict_int(v):
                total += v
        return total

    if spec.kind == "max":
        assert spec.value_path is not None
        best: Optional[int] = None
        for ev in candidates:
            v = get_event_path(ev, spec.value_path)
            if v is not MISSING and is_strict_int(v):
                if best is None or v > best:
                    best = v
        return best if best is not None else MISSING

    if spec.kind == "distinct":
        assert spec.value_path is not None
        seen: Set[Tuple[type, Any]] = set()
        for ev in candidates:
            v = get_event_path(ev, spec.value_path)
            if v is not MISSING:
                # Hashable check; JSON scalars (str, int, bool) are hashable
                seen.add((type(v), v))
        return len(seen)

    return MISSING

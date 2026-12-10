"""Constants, enums, schemas, and strict request validation for Night Watch."""
from __future__ import annotations

import re
from datetime import datetime, timezone, timedelta
from typing import Any, Optional, Tuple

DHAKA_TZ = timezone(timedelta(hours=6))

# Strict timestamp format: YYYY-MM-DDTHH:MM:SS+06:00
TS_REGEX = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_REGEX = re.compile(r"^\d{4}-\d{2}-\d{2}$")

EVENT_TYPES = {
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
}

MONEY_IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}

DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
DECISION_RANK = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}

FRAUD_REASONS = {
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
}

OPERATORS = {
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains_any",
    "is_missing",
}

BUILTIN_FACTS = {
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

KNOWN_EVENT_FIELDS = {
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
}


def is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def is_strict_bool(val: Any) -> bool:
    return isinstance(val, bool)


def is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and len(val) > 0


def parse_ts(val: Any) -> Optional[datetime]:
    """Parse strict YYYY-MM-DDTHH:MM:SS+06:00 timestamp."""
    if not isinstance(val, str) or not TS_REGEX.match(val):
        return None
    try:
        dt = datetime.fromisoformat(val)
        return dt
    except ValueError:
        return None


def parse_date(val: Any) -> Optional[datetime]:
    """Parse strict YYYY-MM-DD date string."""
    if not isinstance(val, str) or not DATE_REGEX.match(val):
        return None
    try:
        return datetime.strptime(val, "%Y-%m-%d")
    except ValueError:
        return None


def _check_required_str(obj: dict, key: str) -> Optional[Tuple[int, str]]:
    if key not in obj or obj[key] is None:
        return (400, "MISSING_FIELD")
    if not isinstance(obj[key], str):
        return (400, "INVALID_FIELD")
    return None


def _check_customer(event: dict) -> Optional[Tuple[int, str]]:
    if "customer" not in event or event["customer"] is None:
        return (400, "MISSING_FIELD")
    c = event["customer"]
    if not isinstance(c, dict):
        return (400, "INVALID_FIELD")
    req_fields = [
        "id",
        "segment",
        "age_band",
        "account_age_days",
        "last_active_days",
        "avg_monthly_out",
        "home_geo",
    ]
    for f in req_fields:
        if f not in c or c[f] is None:
            return (400, "MISSING_FIELD")
    if not is_nonempty_str(c["id"]):
        return (400, "INVALID_FIELD")
    if c["segment"] not in SEGMENTS:
        return (400, "INVALID_FIELD")
    if c["age_band"] not in AGE_BANDS:
        return (400, "INVALID_FIELD")
    if not is_strict_int(c["account_age_days"]) or c["account_age_days"] < 0:
        return (400, "INVALID_FIELD")
    if not is_strict_int(c["last_active_days"]) or c["last_active_days"] < 0:
        return (400, "INVALID_FIELD")
    if not is_strict_int(c["avg_monthly_out"]) or c["avg_monthly_out"] < 0:
        return (400, "INVALID_FIELD")
    if not isinstance(c["home_geo"], str):
        return (400, "INVALID_FIELD")
    return None


def _check_amount(event: dict) -> Optional[Tuple[int, str]]:
    if "amount" not in event or event["amount"] is None:
        return (400, "MISSING_FIELD")
    if not is_strict_int(event["amount"]) or event["amount"] <= 0:
        return (400, "INVALID_FIELD")
    return None


def _check_memo(event: dict) -> Optional[Tuple[int, str]]:
    if "memo" in event and event["memo"] is not None:
        if not isinstance(event["memo"], str):
            return (400, "INVALID_FIELD")
    return None


def validate_envelope_and_fields(
    event: Any,
    known_sessions: set[str],
    session_accounts: Optional[set[str]] = None,
) -> Optional[Tuple[int, str]]:
    """
    Validate an incoming event according to Problem Statement §7 & §8.4.
    Returns (status_code, error_code) on failure, or None if valid.
    """
    if not isinstance(event, dict):
        return (400, "MALFORMED_JSON")

    # 1. Envelope required fields
    for f in ("session_id", "seq", "type", "ts", "received_at"):
        if f not in event or event[f] is None:
            return (400, "MISSING_FIELD")

    if not is_nonempty_str(event["session_id"]):
        return (400, "INVALID_FIELD")
    if not is_strict_int(event["seq"]) or event["seq"] < 1:
        return (400, "INVALID_FIELD")
    if not isinstance(event["type"], str):
        return (400, "INVALID_FIELD")
    if event["type"] not in EVENT_TYPES:
        return (400, "UNKNOWN_TYPE")
    if parse_ts(event["ts"]) is None:
        return (400, "INVALID_FIELD")
    if parse_ts(event["received_at"]) is None:
        return (400, "INVALID_FIELD")

    etype = event["type"]
    sid = event["session_id"]

    # 2. Session existence check
    if etype != "SESSION_START" and sid not in known_sessions:
        return (400, "UNKNOWN_SESSION")

    # 3. Type-specific validation
    if etype == "SESSION_START":
        if "config" not in event or event["config"] is None:
            return (400, "MISSING_FIELD")
        cfg = event["config"]
        if not isinstance(cfg, dict):
            return (400, "INVALID_FIELD")
        for f in ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"):
            if f not in cfg or cfg[f] is None:
                return (400, "MISSING_FIELD")
        if parse_ts(cfg["night_start"]) is None or parse_ts(cfg["night_end"]) is None:
            return (400, "INVALID_FIELD")
        if not is_strict_int(cfg["hold_capacity_per_hour"]) or cfg["hold_capacity_per_hour"] < 0:
            return (400, "INVALID_FIELD")
        if not is_strict_int(cfg["gap_timeout_ms"]) or cfg["gap_timeout_ms"] < 0:
            return (400, "INVALID_FIELD")
        if not isinstance(cfg["accounts"], list):
            return (400, "INVALID_FIELD")
        for acc in cfg["accounts"]:
            if not isinstance(acc, dict):
                return (400, "INVALID_FIELD")
            for af in ("account_id", "customer_id", "balance"):
                if af not in acc or acc[af] is None:
                    return (400, "MISSING_FIELD")
            if not is_nonempty_str(acc["account_id"]) or not is_nonempty_str(acc["customer_id"]):
                return (400, "INVALID_FIELD")
            if not is_strict_int(acc["balance"]) or acc["balance"] < 0:
                return (400, "INVALID_FIELD")
        if not isinstance(cfg["rules"], dict):
            return (400, "INVALID_FIELD")
        return None

    if etype == "SESSION_END":
        return None

    if etype == "RULES_UPDATE":
        if "rules" not in event or event["rules"] is None:
            return (400, "MISSING_FIELD")
        if not isinstance(event["rules"], dict):
            return (400, "INVALID_FIELD")
        return None

    if etype == "ANALYST_VERDICT":
        if "ref_seq" not in event or event["ref_seq"] is None:
            return (400, "MISSING_FIELD")
        if "verdict" not in event or event["verdict"] is None:
            return (400, "MISSING_FIELD")
        if not is_strict_int(event["ref_seq"]) or event["ref_seq"] < 1:
            return (400, "INVALID_FIELD")
        if event["verdict"] not in VERDICTS:
            return (400, "INVALID_FIELD")
        return None

    # All remaining event types require customer
    err = _check_customer(event)
    if err:
        return err

    if etype == "SIM_SWAP":
        return None

    if etype == "LOGIN":
        for f in ("device_id", "geo"):
            err = _check_required_str(event, f)
            if err:
                return err
        if "success" not in event or event["success"] is None:
            return (400, "MISSING_FIELD")
        if not is_strict_bool(event["success"]):
            return (400, "INVALID_FIELD")
        return None

    if etype == "DEVICE_CHANGE":
        for f in ("old_device_id", "new_device_id"):
            err = _check_required_str(event, f)
            if err:
                return err
        return None

    if etype == "PASSWORD_RESET":
        for f in ("device_id", "method"):
            err = _check_required_str(event, f)
            if err:
                return err
        return None

    if etype == "BENEFICIARY_ADD":
        if "beneficiary" not in event or event["beneficiary"] is None:
            return (400, "MISSING_FIELD")
        ben = event["beneficiary"]
        if not isinstance(ben, dict):
            return (400, "INVALID_FIELD")
        for f in ("account_id", "bank", "name"):
            err = _check_required_str(ben, f)
            if err:
                return err
        return None

    # Money events: require account_id and positive integer amount
    err = _check_required_str(event, "account_id")
    if err:
        return err
    err = _check_amount(event)
    if err:
        return err

    if etype == "SALARY_CREDIT":
        err = _check_required_str(event, "source")
        if err:
            return err
    elif etype == "REMITTANCE_IN":
        err = _check_required_str(event, "source_country")
        if err:
            return err
    elif etype == "BILL_PAY":
        err = _check_required_str(event, "biller_category")
        if err:
            return err
    elif etype == "MFS_CASHOUT":
        for f in ("agent_id", "geo"):
            err = _check_required_str(event, f)
            if err:
                return err
        err = _check_memo(event)
        if err:
            return err
    elif etype == "CARD_TXN":
        err = _check_required_str(event, "card_id")
        if err:
            return err
        if "entry_mode" not in event or event["entry_mode"] is None:
            return (400, "MISSING_FIELD")
        if event["entry_mode"] not in ENTRY_MODES:
            return (400, "INVALID_FIELD")
        if "merchant" not in event or event["merchant"] is None:
            return (400, "MISSING_FIELD")
        m = event["merchant"]
        if not isinstance(m, dict):
            return (400, "INVALID_FIELD")
        for f in ("id", "category", "country"):
            err = _check_required_str(m, f)
            if err:
                return err
    elif etype == "TRANSFER":
        if "rail" not in event or event["rail"] is None:
            return (400, "MISSING_FIELD")
        if event["rail"] not in RAILS:
            return (400, "INVALID_FIELD")
        for f in ("device_id", "geo"):
            err = _check_required_str(event, f)
            if err:
                return err
        err = _check_memo(event)
        if err:
            return err
        if "counterparty" not in event or event["counterparty"] is None:
            return (400, "MISSING_FIELD")
        cp = event["counterparty"]
        if not isinstance(cp, dict):
            return (400, "INVALID_FIELD")
        for f in ("account_id", "bank", "name"):
            err = _check_required_str(cp, f)
            if err:
                return err
        # first_seen key is REQUIRED, value may be null or YYYY-MM-DD
        if "first_seen" not in cp:
            return (400, "MISSING_FIELD")
        if cp["first_seen"] is not None and parse_date(cp["first_seen"]) is None:
            return (400, "INVALID_FIELD")

    # Session existence check (after field validation so INVALID_FIELD/MISSING_FIELD win)
    if etype != "SESSION_START" and sid not in known_sessions:
        return (400, "UNKNOWN_SESSION")

    # Account membership check for money events
    if session_accounts is not None:
        if event["account_id"] not in session_accounts:
            return (400, "UNKNOWN_ACCOUNT")
        if etype == "TRANSFER" and event["rail"] == "INTERNAL":
            if event["counterparty"]["account_id"] not in session_accounts:
                return (400, "UNKNOWN_ACCOUNT")

    return None

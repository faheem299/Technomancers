"""Request validation -> (event, None) or (None, ERROR_CODE). Problem Statement §7, §8.4.

Session/account checks (UNKNOWN_SESSION, UNKNOWN_ACCOUNT) are done in main.py
because they need session state.
"""
import json
import re
from datetime import datetime, date

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

EVENT_TYPES = {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN",
    "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT",
    "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
}
MONEY_TYPES = {"BILL_PAY", "CARD_TXN", "MFS_CASHOUT", "REMITTANCE_IN", "SALARY_CREDIT", "TRANSFER"}
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}


class Invalid(Exception):
    def __init__(self, code):
        self.code = code


# ---- type predicates ----
def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_str(v):
    return isinstance(v, str)


def is_ts(v):
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def is_date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        date.fromisoformat(v)
        return True
    except ValueError:
        return False


def enum(values):
    return lambda v: isinstance(v, str) and v in values


pos_int = lambda v: is_int(v) and v > 0
nonneg_int = lambda v: is_int(v) and v >= 0


def need(obj, field, pred):
    """Field must be present and non-null (MISSING_FIELD), and satisfy pred (INVALID_FIELD)."""
    if field not in obj or obj[field] is None:
        raise Invalid("MISSING_FIELD")
    if not pred(obj[field]):
        raise Invalid("INVALID_FIELD")
    return obj[field]


def need_obj(obj, field):
    return need(obj, field, lambda v: isinstance(v, dict))


# ---- blocks ----
def check_customer(ev):
    c = need_obj(ev, "customer")
    need(c, "id", is_str)
    need(c, "segment", enum(SEGMENTS))
    need(c, "age_band", enum(AGE_BANDS))
    need(c, "account_age_days", nonneg_int)
    need(c, "last_active_days", nonneg_int)
    need(c, "avg_monthly_out", nonneg_int)
    need(c, "home_geo", is_str)


def check_memo(ev):
    if ev.get("memo") is not None and not is_str(ev["memo"]):
        raise Invalid("INVALID_FIELD")


def check_money(ev):
    check_customer(ev)
    need(ev, "account_id", is_str)
    need(ev, "amount", pos_int)


def check_ruleset(rs):
    need(rs, "version", is_str)
    d = need_obj(rs, "default")
    need(d, "decision", enum(DECISIONS))
    need(d, "reason", enum(REASONS))
    rules = need(rs, "rules", lambda v: isinstance(v, list))
    for r in rules:
        if not isinstance(r, dict):
            raise Invalid("INVALID_FIELD")
        need(r, "id", is_str)
        need(r, "priority", is_int)
        need(r, "enabled", lambda v: isinstance(v, bool))
        need(r, "text", is_str)


def check_config(ev):
    cfg = need_obj(ev, "config")
    need(cfg, "night_start", is_ts)
    need(cfg, "night_end", is_ts)
    need(cfg, "hold_capacity_per_hour", nonneg_int)
    need(cfg, "gap_timeout_ms", pos_int)
    accounts = need(cfg, "accounts", lambda v: isinstance(v, list))
    for a in accounts:
        if not isinstance(a, dict):
            raise Invalid("INVALID_FIELD")
        need(a, "account_id", is_str)
        need(a, "customer_id", is_str)
        need(a, "balance", is_int)
    check_ruleset(need_obj(cfg, "rules"))


def check_transfer(ev):
    check_money(ev)
    need(ev, "rail", enum(RAILS))
    need(ev, "device_id", is_str)
    need(ev, "geo", is_str)
    cp = need_obj(ev, "counterparty")
    need(cp, "account_id", is_str)
    need(cp, "bank", is_str)
    need(cp, "name", is_str)
    if "first_seen" not in cp:
        raise Invalid("MISSING_FIELD")
    if cp["first_seen"] is not None and not is_date(cp["first_seen"]):
        raise Invalid("INVALID_FIELD")
    check_memo(ev)


def check_card(ev):
    check_money(ev)
    need(ev, "card_id", is_str)
    m = need_obj(ev, "merchant")
    need(m, "id", is_str)
    need(m, "category", is_str)
    need(m, "country", is_str)
    need(ev, "entry_mode", enum(ENTRY_MODES))


def check_cashout(ev):
    check_money(ev)
    need(ev, "agent_id", is_str)
    need(ev, "geo", is_str)
    check_memo(ev)


def check_bill(ev):
    check_money(ev)
    need(ev, "biller_category", is_str)


def check_salary(ev):
    check_money(ev)
    need(ev, "source", is_str)


def check_remit(ev):
    check_money(ev)
    need(ev, "source_country", is_str)


def check_login(ev):
    check_customer(ev)
    need(ev, "device_id", is_str)
    need(ev, "geo", is_str)
    need(ev, "success", lambda v: isinstance(v, bool))


def check_device_change(ev):
    check_customer(ev)
    need(ev, "old_device_id", is_str)
    need(ev, "new_device_id", is_str)


def check_reset(ev):
    check_customer(ev)
    need(ev, "device_id", is_str)
    need(ev, "method", is_str)


def check_beneficiary(ev):
    check_customer(ev)
    b = need_obj(ev, "beneficiary")
    need(b, "account_id", is_str)
    need(b, "bank", is_str)
    need(b, "name", is_str)


def check_verdict(ev):
    need(ev, "ref_seq", pos_int)
    need(ev, "verdict", enum(VERDICTS))


TYPE_CHECKS = {
    "ANALYST_VERDICT": check_verdict,
    "BENEFICIARY_ADD": check_beneficiary,
    "BILL_PAY": check_bill,
    "CARD_TXN": check_card,
    "DEVICE_CHANGE": check_device_change,
    "LOGIN": check_login,
    "MFS_CASHOUT": check_cashout,
    "PASSWORD_RESET": check_reset,
    "REMITTANCE_IN": check_remit,
    "RULES_UPDATE": lambda ev: check_ruleset(need_obj(ev, "rules")),
    "SALARY_CREDIT": check_salary,
    "SESSION_END": lambda ev: None,
    "SESSION_START": check_config,
    "SIM_SWAP": check_customer,
    "TRANSFER": check_transfer,
}


def parse_and_validate(raw: bytes):
    """Returns (event, None) or (None, error_code). Session-independent checks only."""
    try:
        ev = json.loads(raw.decode("utf-8"))
    except Exception:
        return None, "MALFORMED_JSON"
    if not isinstance(ev, dict):
        return None, "MALFORMED_JSON"
    try:
        for f in ("session_id", "seq", "type", "ts", "received_at"):
            if f not in ev or ev[f] is None:
                raise Invalid("MISSING_FIELD")
        if not is_str(ev["session_id"]) or not pos_int(ev["seq"]) or not is_str(ev["type"]):
            raise Invalid("INVALID_FIELD")
        if not isinstance(ev["ts"], str) or not isinstance(ev["received_at"], str):
            raise Invalid("INVALID_FIELD")
        if ev["type"] not in EVENT_TYPES:
            raise Invalid("UNKNOWN_TYPE")
        if not is_ts(ev["ts"]) or not is_ts(ev["received_at"]):
            raise Invalid("INVALID_FIELD")
        if ev["received_at"] < ev["ts"]:  # same fixed format/offset -> string order == time order
            raise Invalid("INVALID_FIELD")
        TYPE_CHECKS[ev["type"]](ev)
    except Invalid as e:
        return None, e.code
    return ev, None

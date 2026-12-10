"""Bank state, facts, features, operators and rule evaluation for one night.

Everything here is synchronous and deterministic. main.py calls Night.process()
for each event strictly in seq order.
"""
import unicodedata
from datetime import datetime, date

MISSING = object()  # sentinel: fact has no value

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
OUT4 = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


# Fields each event type really has (Problem Statement §7.3-7.6). Anything else
# ("fields not listed in this document may appear on any event. Ignore them")
# is dropped before facts/features read the event. Envelope fields other than
# type (seq, ts, session_id, received_at) are not keywords, so they read missing.
CUSTOMER_KEYS = ("id", "segment", "age_band", "account_age_days", "last_active_days",
                 "avg_monthly_out", "home_geo")
BLOCK_KEYS = {
    "customer": CUSTOMER_KEYS,
    "counterparty": ("account_id", "bank", "name", "first_seen"),
    "merchant": ("id", "category", "country"),
    "beneficiary": ("account_id", "bank", "name"),
}
TYPE_FIELDS = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo", "memo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": (),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (),
    "SESSION_START": (),
    "SIM_SWAP": ("customer",),
    "TRANSFER": ("customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty", "memo"),
}


def event_view(ev):
    """The event as rules see it: only documented fields of its type."""
    v = {"type": ev["type"]}
    for f in TYPE_FIELDS.get(ev["type"], ()):
        if f not in ev:
            continue
        val = ev[f]
        if f in BLOCK_KEYS and isinstance(val, dict):
            val = {k: val[k] for k in BLOCK_KEYS[f] if k in val}
        v[f] = val
    return v


def ts_epoch(ts: str) -> int:
    return int(datetime.fromisoformat(ts).timestamp())


def get_path(obj, path):
    """Dotted lookup; dicts only. Absent or null -> MISSING."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


# --------------------------------------------------------------------------
# Features (Rule Language §2), as data.
# spec: types, key path, aggregate, field, window minutes (None = no window),
#       include current event, filter(event) -> bool
# --------------------------------------------------------------------------
def _is_false(e):
    return e.get("success") is False


def _is_true(e):
    return e.get("success") is True


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def F(types, key, agg, field=None, window=None, inc=False, filt=None):
    return dict(types=tuple(types), key=key, agg=agg, field=field, window=window, inc=inc, filt=filt)


FEATURES = {
    "f.agents_90m": F(["MFS_CASHOUT"], "account_id", "distinct", "agent_id", 90, inc=True),
    "f.bills_20m": F(["BILL_PAY"], "account_id", "count", None, 20),
    "f.card_30m": F(["CARD_TXN"], "card_id", "count", None, 30),
    "f.card_cnt_5m": F(["CARD_TXN"], "card_id", "count", None, 5),
    "f.card_count_10m": F(["CARD_TXN"], "card_id", "count", None, 10),
    "f.card_max_120m": F(["CARD_TXN"], "card_id", "max", "amount", 120, inc=True),
    "f.card_max_30m": F(["CARD_TXN"], "card_id", "max", "amount", 30),
    "f.card_txn_15m": F(["CARD_TXN"], "card_id", "count", None, 15),
    "f.cash_count_60m": F(["MFS_CASHOUT"], "customer.id", "count", None, 60),
    "f.cash_max_45m": F(["MFS_CASHOUT"], "account_id", "max", "amount", 45),
    "f.cashouts_10m": F(["MFS_CASHOUT"], "account_id", "count", None, 10),
    "f.cp_senders_30m": F(["TRANSFER"], "counterparty.account_id", "distinct", "account_id", 30, inc=True),
    "f.cust_amt_60m": F(["TRANSFER", "LOGIN"], "customer.id", "sum", "amount", 60),
    "f.dev_big_60m": F(["TRANSFER", "MFS_CASHOUT"], "device_id", "count", None, 60,
                       filt=lambda e: _int(e.get("amount")) and e["amount"] >= 10000),
    "f.dev_fail_30m": F(["LOGIN"], "device_id", "count", None, 30, filt=_is_false),
    "f.dev_people_60m": F(["LOGIN", "TRANSFER"], "device_id", "distinct", "customer.id", 60),
    "f.devices_60m": F(["LOGIN"], "customer.id", "distinct", "device_id", 60),
    "f.failed_25m": F(["LOGIN"], "customer.id", "count", None, 25, filt=_is_false),
    "f.last_memo": F(["TRANSFER"], "account_id", "latest", "memo"),
    "f.last_out_memo": F(["TRANSFER", "MFS_CASHOUT"], "account_id", "latest", "memo"),
    "f.last_reset_method": F(["PASSWORD_RESET"], "customer.id", "latest", "method"),
    "f.mins_since_device_change": F(["DEVICE_CHANGE"], "customer.id", "mins_since"),
    "f.mins_since_fail": F(["LOGIN"], "customer.id", "mins_since", filt=_is_false),
    "f.mins_since_login": F(["LOGIN"], "customer.id", "mins_since", filt=_is_true),
    "f.mins_since_out": F(OUT4, "account_id", "mins_since"),
    "f.mins_since_reset": F(["PASSWORD_RESET"], "customer.id", "mins_since"),
    "f.mins_since_sim_swap": F(["SIM_SWAP"], "customer.id", "mins_since"),
    "f.new_device": F(["DEVICE_CHANGE"], "customer.id", "latest", "new_device_id"),
    "f.out_cnt_60m": F(OUT4, "account_id", "count", None, 60),
    "f.out_new_sum_90m": F(["TRANSFER"], "account_id", "sum", "amount", 90,
                           filt=lambda e: get_path(e, "counterparty.first_seen") is MISSING),
    "f.out_sum_30m_inc": F(OUT4, "account_id", "sum", "amount", 30, inc=True),
    "f.payers_60m": F(["TRANSFER"], "counterparty.account_id", "distinct", "account_id", 60),
    "f.senders_15m": F(["TRANSFER"], "counterparty.account_id", "distinct", "account_id", 15, inc=True),
    "f.senders_to_cp_60m": F(["TRANSFER"], "counterparty.account_id", "distinct", "account_id", 60, inc=True),
    "f.small_card_10m": F(["CARD_TXN"], "card_id", "count", None, 10,
                          filt=lambda e: _int(e.get("amount")) and e["amount"] <= 100),
    "f.tr_max_60m": F(["TRANSFER"], "account_id", "max", "amount", 60),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = F(["LOGIN"], "customer.id", "count", None, _n, filt=_is_false)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = F(OUT4, "account_id", "count", None, _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = F(OUT4, "account_id", "sum", "amount", _n)

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


def is_reported_fact(name):
    """Facts echoed in responses: built-ins and table features (not event.*, not unknown)."""
    return name in BUILTINS or name in FEATURES


def _tkey(v):
    """Distinct-value key: values of different JSON types differ."""
    return (type(v).__name__, repr(v))


def compute_feature(spec, history, ev, t):
    """history: list of (epoch, event) already processed, in seq order."""
    key_val = get_path(ev, spec["key"])
    if key_val is MISSING:
        return MISSING
    kk = _tkey(key_val)

    def qualifies(e):
        if e.get("type") not in spec["types"]:
            return False
        kv = get_path(e, spec["key"])
        if kv is MISSING or _tkey(kv) != kk:
            return False
        return spec["filt"] is None or spec["filt"](e)

    agg = spec["agg"]
    if agg in ("latest", "mins_since"):
        for et, e in reversed(history):
            if qualifies(e):
                if agg == "mins_since":
                    return (t - et) // 60
                return get_path(e, spec["field"])
        return MISSING

    lo = t - spec["window"] * 60
    rows = [e for et, e in history if lo <= et <= t and qualifies(e)]
    if spec["inc"] and qualifies(ev):
        rows.append(ev)
    if agg == "count":
        return len(rows)
    if agg == "distinct":
        vals = {_tkey(v) for v in (get_path(e, spec["field"]) for e in rows) if v is not MISSING}
        return len(vals)
    amounts = [e.get("amount") for e in rows if _int(e.get("amount"))]
    if agg == "sum":
        return sum(amounts)
    if agg == "max":
        return max(amounts) if amounts else MISSING
    raise ValueError(agg)


# --------------------------------------------------------------------------
# Operators (Rule Language §1.4)
# --------------------------------------------------------------------------
def _jtype(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "obj"
    return "other"


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def apply_op(op, fact, value):
    if op == "is_missing":
        return fact is MISSING or fact is None
    if fact is MISSING or fact is None:
        return False
    ft = _jtype(fact)
    if op in ("eq", "neq"):
        if ft != _jtype(value):
            return False
        return (fact == value) if op == "eq" else (fact != value)
    if op in ("gt", "gte", "lt", "lte"):
        if ft != "num" or _jtype(value) != "num":
            return False
        return {"gt": fact > value, "gte": fact >= value, "lt": fact < value, "lte": fact <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(_jtype(x) == ft and x == fact for x in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if ft != "str" or not isinstance(value, list):
            return False
        f = _norm(fact)
        return any(isinstance(x, str) and _norm(x) in f for x in value)
    return False


def eval_cond(cond, get_fact):
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(eval_cond(c, get_fact) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, get_fact) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], get_fact)
    return apply_op(cond.get("op"), get_fact(cond.get("fact")), cond.get("value"))


def facts_read(cond, out):
    """Append fact names read by a condition, in order, no duplicates."""
    if not isinstance(cond, dict):
        return
    for k in ("all", "any"):
        if k in cond:
            for c in cond[k]:
                facts_read(c, out)
            return
    if "not" in cond:
        facts_read(cond["not"], out)
        return
    f = cond.get("fact")
    if isinstance(f, str) and f not in out:
        out.append(f)


def combine(matched):
    """How matched rules combine into one outcome (organizers' clarification):
    the strictest decision wins (DECLINE > HOLD > APPROVE); reason_codes come only
    from matched rules whose decision is that winning decision, in evaluation order,
    deduplicated, NONE dropped (["NONE"] if nothing is left)."""
    decision = max((r["then"]["decision"] for r in matched), key=lambda d: SEVERITY[d])
    reasons = []
    for r in matched:
        if r["then"]["decision"] != decision:
            continue
        rc = r["then"]["reason"]
        if rc != "NONE" and rc not in reasons:
            reasons.append(rc)
    return decision, reasons or ["NONE"]


def _fmt(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return '"' + v + '"'
    return str(v)


# --------------------------------------------------------------------------
# Night state
# --------------------------------------------------------------------------
class Night:
    def __init__(self, config):
        self.config = config
        self.balances = {}
        for a in config["accounts"]:
            self.balances[a["account_id"]] = a["balance"]
        self.hold_capacity = config["hold_capacity_per_hour"]
        self.frozen = set()
        self.history = []          # (epoch, view) of every processed event, in seq order
        self.by_seq = {}           # seq -> view (processed)
        self.decisions = {}        # seq -> final decision (money-out)
        self.holds = {}            # seq -> dict(account, amount, open, internal_to)
        self.hold_used = {}        # "YYYY-MM-DDTHH" (Dhaka) -> final HOLDs that hour
        self.fraud_payees = set()
        self.rules = []            # compiled, enabled, sorted by (priority, id)
        # A failed SESSION_START leaves the night with no rules but still with the
        # ruleset's default (Rule Language §1.8).
        self.default = dict(config["rules"]["default"])

    def set_ruleset(self, compiled_rules, default):
        self.rules = sorted(compiled_rules, key=lambda r: (r["priority"], r["id"]))
        self.default = dict(default)

    # ---- facts ----
    def builtin(self, name, v, ts, t):
        typ = v["type"]
        if typ not in MONEY_OUT:
            return MISSING
        if name == "account.balance":
            return self.balances.get(v["account_id"], MISSING)
        if name == "txn.hour":
            return int(ts[11:13])  # ts is always +06:00, i.e. the Dhaka clock
        if name == "txn.geo_is_home":
            geo = get_path(v, "geo")
            if not isinstance(geo, str):
                return MISSING
            home = get_path(v, "customer.home_geo")
            return isinstance(home, str) and geo == home
        if name == "txn.amount_pct_of_monthly_avg":
            avg = get_path(v, "customer.avg_monthly_out")
            avg = avg if _int(avg) else 0
            return v["amount"] * 100 // max(1, avg)
        if typ != "TRANSFER":
            return MISSING
        cp = v.get("counterparty") or {}
        if name == "counterparty.is_new":
            return cp.get("first_seen") is None
        if name == "counterparty.first_seen_days":
            fs = cp.get("first_seen")
            if not isinstance(fs, str):
                return MISSING
            try:
                return (date.fromisoformat(ts[:10]) - date.fromisoformat(fs)).days
            except ValueError:
                return MISSING
        if name == "counterparty.confirmed_fraud":
            return cp.get("account_id") in self.fraud_payees
        if name == "counterparty.mins_since_beneficiary_add":
            cust = get_path(v, "customer.id")
            target = cp.get("account_id")
            if cust is MISSING or target is None:
                return MISSING
            for et, e in reversed(self.history):
                if (e.get("type") == "BENEFICIARY_ADD" and get_path(e, "customer.id") == cust
                        and get_path(e, "beneficiary.account_id") == target):
                    return (t - et) // 60
            return MISSING
        return MISSING

    def fact(self, name, v, ts, t, cache):
        if name in cache:
            return cache[name]
        if not isinstance(name, str):
            val = MISSING
        elif name.startswith("event."):
            # Only keyword-table event fields exist; the view already dropped
            # undocumented fields, and envelope fields other than type are not keywords.
            path = name[6:]
            head = path.split(".", 1)[0]
            val = MISSING if head in ("seq", "ts", "received_at", "session_id") else get_path(v, path)
        elif name in BUILTINS:
            val = self.builtin(name, v, ts, t)
        elif name in FEATURES:
            val = compute_feature(FEATURES[name], self.history, v, t)
        else:
            val = MISSING
        cache[name] = val
        return val

    # ---- pipeline ----
    def process(self, ev):
        """Process one valid event in seq order. Returns response body (dict)."""
        t = ts_epoch(ev["ts"])
        v = event_view(ev)
        typ = ev["type"]
        if typ in MONEY_IN:
            body = self._money_in(ev)
        elif typ in MONEY_OUT:
            body = self._money_out(ev, v, t)
        else:
            if typ == "ANALYST_VERDICT":
                self._verdict(ev)
            body = dict(ACK)
        self.history.append((t, v))
        self.by_seq[ev["seq"]] = v
        return body

    def _money_in(self, ev):
        acc = ev["account_id"]
        self.balances[acc] = self.balances.get(acc, 0) + ev["amount"]
        return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                "balance_after": self.balances[acc],
                "explanation": f"APPROVE: {ev['type']} of {ev['amount']} Taka credited to {acc}; "
                               f"money coming in is always credited and no rules run."}

    def _money_out(self, ev, v, t):
        acc, amount, seq = ev["account_id"], ev["amount"], ev["seq"]
        avail = self.balances.get(acc, 0)
        if acc in self.frozen:
            self.decisions[seq] = "DECLINE"
            return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [],
                    "actions": [], "balance_after": avail, "facts": {},
                    "explanation": f"DECLINE: account {acc} is frozen, so the rules were not evaluated."}
        if avail < amount:
            self.decisions[seq] = "DECLINE"
            return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [],
                    "actions": [], "balance_after": avail, "facts": {},
                    "explanation": f"DECLINE: available balance {avail} is lower than the amount {amount}."}

        # Step 4: rule engine. Facts are computed before any money effect.
        cache = {}
        get = lambda name: self.fact(name, v, ev["ts"], t, cache)
        matched = []
        for r in self.rules:
            if eval_cond(r["when"], get):
                matched.append(r)
                if r["stop"]:
                    break
        names = []
        for r in self.rules:          # every enabled rule of the live ruleset, matched or not
            facts_read(r["when"], names)
        facts = {}
        for n in names:
            if is_reported_fact(n):
                val = get(n)
                facts[n] = None if val is MISSING else val

        if matched:
            decision, reasons = combine(matched)
        else:
            decision, reasons = self.default["decision"], [self.default["reason"]]
        matched_ids = [r["id"] for r in matched]
        by = f"{decision} by {', '.join(matched_ids)} ({', '.join(reasons)})" if matched \
            else f"{decision} by the ruleset default ({reasons[0]}), no rule matched"

        # Step 5: hold capacity (per Dhaka clock hour in which the event happened).
        if decision == "HOLD":
            hour = ev["ts"][:13]
            if self.hold_used.get(hour, 0) >= self.hold_capacity:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                by += "; analyst hold capacity for this hour is used up, so APPROVE"
            else:
                self.hold_used[hour] = self.hold_used.get(hour, 0) + 1

        # Step 6: freeze.
        actions = []
        if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"].get("freeze")
                                         for r in matched):
            actions = [{"type": "FREEZE", "account_id": acc}]
            self.frozen.add(acc)
            by += "; account frozen"

        # Step 7: money effect.
        internal_to = None
        if ev["type"] == "TRANSFER" and ev.get("rail") == "INTERNAL":
            cp = get_path(ev, "counterparty.account_id")
            internal_to = None if cp is MISSING else cp
        if decision == "APPROVE":
            self.balances[acc] = avail - amount
            if internal_to is not None:
                self.balances[internal_to] = self.balances.get(internal_to, 0) + amount
        elif decision == "HOLD":
            self.balances[acc] = avail - amount
            self.holds[seq] = {"account": acc, "amount": amount, "open": True, "internal_to": internal_to}
        self.decisions[seq] = decision

        fact_txt = ", ".join(f"{k}={_fmt(val)}" for k, val in facts.items())
        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
                "actions": actions, "balance_after": self.balances[acc], "facts": facts,
                "explanation": f"{by}; facts: {fact_txt or 'none'}."}

    def _verdict(self, ev):
        ref, verdict = ev["ref_seq"], ev["verdict"]
        hold = self.holds.get(ref)
        if hold and hold["open"]:
            hold["open"] = False
            if verdict == "FRAUD":
                self.balances[hold["account"]] += hold["amount"]          # released
            elif hold["internal_to"] is not None:                          # LEGIT: captured
                self.balances[hold["internal_to"]] = self.balances.get(hold["internal_to"], 0) + hold["amount"]
        ref_ev = self.by_seq.get(ref)
        if verdict == "FRAUD" and ref_ev is not None and ref_ev.get("type") == "TRANSFER":
            cp = get_path(ref_ev, "counterparty.account_id")
            if cp is not MISSING:
                self.fraud_payees.add(cp)

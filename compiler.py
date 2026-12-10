"""English rule text -> compiled JSON rule, via an OpenAI-compatible chat API.

Env: LLM_BASE_URL (e.g. https://api.groq.com/openai/v1), LLM_API_KEY, LLM_MODEL,
     LLM_JSON_MODE=1 to send response_format json_object,
     RULE_CACHE_FILE (optional JSON {text: compiled}) preloaded at startup.
"""
import asyncio
import json
import os
import time

import httpx

from engine import FEATURES, BUILTINS

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}

LLM_CALL_TIMEOUT = float(os.getenv("LLM_CALL_TIMEOUT", "6.8"))  # total per batch

CACHE: dict = {}        # text -> compiled rule (without id/priority)
INFLIGHT: dict = {}     # text -> asyncio.Task

if os.getenv("RULE_CACHE_FILE"):
    with open(os.getenv("RULE_CACHE_FILE"), encoding="utf-8") as fh:
        CACHE.update(json.load(fh))

KEYWORDS = r"""
EVENT TYPES (plain name -> keyword): login=LOGIN (success says whether it worked), device change=DEVICE_CHANGE,
SIM swap=SIM_SWAP, password reset=PASSWORD_RESET, beneficiary add (saved a new payee)=BENEFICIARY_ADD,
transfer=TRANSFER, MFS cash-out=MFS_CASHOUT, card payment=CARD_TXN, bill payment=BILL_PAY,
salary credit=SALARY_CREDIT, incoming remittance=REMITTANCE_IN, analyst verdict=ANALYST_VERDICT.
"Outgoing payments" always means the four kinds TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY.

EVENT FIELDS of the CURRENT event (fact "event.<path>"; missing if the event has no such field):
event.type; event.amount (whole Taka); event.account_id (customer's own account); event.customer.id;
event.customer.segment (STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL);
event.customer.age_band ("18-25","26-35","36-45","46-59","60+"); event.customer.account_age_days (days since account opened);
event.customer.last_active_days (days since last active before tonight); event.customer.avg_monthly_out (avg monthly outgoing Taka);
event.customer.home_geo (usual city/district); event.geo (where this event was made); event.device_id (device used);
event.rail (NPSB, BEFTN, RTGS, INTERNAL); event.memo (free text on transfer / MFS cash-out);
event.counterparty.account_id / .bank / .name (payee's account, bank, name); event.counterparty.first_seen (date first paid this payee, or null);
event.agent_id (MFS agent); event.card_id; event.merchant.id; event.merchant.category (what merchant sells, e.g. GROCERY);
event.merchant.country (e.g. BD); event.entry_mode (ONLINE, POS); event.biller_category (kind of bill, e.g. ELECTRICITY);
event.source (who paid the salary); event.source_country (where the remittance came from); event.success (login worked, boolean);
event.old_device_id; event.new_device_id; event.method (how password was reset, e.g. SMS_OTP, CALL_CENTER);
event.beneficiary.account_id / .bank / .name; event.ref_seq; event.verdict (FRAUD, LEGIT).

BUILT-IN FACTS:
account.balance = what the customer could still spend from the account just before this event (integer).
txn.hour = hour on the Dhaka clock when the event happened, 0-23.
txn.geo_is_home = boolean, whether the event's geo is exactly the customer's home geo.
txn.amount_pct_of_monthly_avg = floor(amount*100/max(1,avg_monthly_out)), i.e. the amount as a percentage of the customer's average monthly outgoing.
counterparty.is_new = boolean, transfer to a payee this customer has never paid before (first_seen is null).
counterparty.first_seen_days = how many days ago (Dhaka calendar) the customer first paid this payee.
counterparty.confirmed_fraud = boolean, the bank's analysts confirmed this payee as a fraudster (FRAUD verdict on an earlier transfer to it).
counterparty.mins_since_beneficiary_add = full minutes since this customer last added this payee as a beneficiary.

FEATURES (computed from the night's history). "Window W" = events whose time is in the W minutes before this event, both ends included.
"excl current" = the current event does NOT count; "INCL current" = the current event also counts if it qualifies.
f.agents_90m = number of different agent_id values among MFS cash-outs of the same account, window 90, INCL current.
f.bills_20m = number of bill payments of the same account, window 20, excl current.
f.card_30m = number of card payments of the same card, window 30, excl current.
f.card_cnt_5m = number of card payments of the same card, window 5, excl current.
f.card_count_10m = number of card payments of the same card, window 10, excl current.
f.card_max_120m = largest amount among card payments of the same card, window 120, INCL current.
f.card_max_30m = largest amount among card payments of the same card, window 30, excl current.
f.card_txn_15m = number of card payments of the same card, window 15, excl current.
f.cash_count_60m = number of MFS cash-outs of the same CUSTOMER, window 60, excl current.
f.cash_max_45m = largest amount among MFS cash-outs of the same account, window 45, excl current.
f.cashouts_10m = number of MFS cash-outs of the same account, window 10, excl current.
f.cp_senders_30m = number of different sending accounts (account_id) among transfers to the same payee account, window 30, INCL current.
f.cust_amt_60m = sum of amount over transfers or logins of the same CUSTOMER, window 60, excl current.
f.dev_big_60m = number of transfers or MFS cash-outs from the same DEVICE with amount at least 10000, window 60, excl current.
f.dev_fail_30m = number of failed logins (success false) on the same DEVICE, window 30, excl current.
f.dev_people_60m = number of different customers among logins or transfers on the same DEVICE, window 60, excl current.
f.devices_60m = number of different devices among logins of the same CUSTOMER, window 60, excl current.
f.failed_25m = number of failed logins of the same customer, window 25, excl current.
f.failed_logins_20m, f.failed_logins_30m, f.failed_logins_45m, f.failed_logins_60m = number of failed logins (success false) of the same customer in the 20/30/45/60 minutes before this event, excl current. Only these four windows exist (25 minutes is f.failed_25m).
f.last_memo = memo of the latest earlier transfer of the same account.
f.last_out_memo = memo of the latest earlier transfer or MFS cash-out of the same account.
f.last_reset_method = method of the latest earlier password reset of the same customer.
f.mins_since_device_change = whole minutes since the customer's latest earlier device change.
f.mins_since_fail = whole minutes since the customer's latest earlier FAILED login.
f.mins_since_login = whole minutes since the customer's latest earlier SUCCESSFUL login.
f.mins_since_out = whole minutes since the latest earlier outgoing payment (transfer, MFS cash-out, card payment or bill payment) of the same account.
f.mins_since_reset = whole minutes since the customer's latest earlier password reset.
f.mins_since_sim_swap = whole minutes since the customer's latest earlier SIM swap ("SIM was swapped X minutes ago").
f.new_device = the new_device_id of the customer's latest earlier device change.
f.out_cnt_60m = number of outgoing payments (4 kinds) of the same account, window 60, excl current.
f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m, f.out_count_30m = number of outgoing payments (4 kinds) of the same account in the 10/15/20/25/30 minutes before this event, excl current.
f.out_new_sum_90m = sum of amount over transfers of the same account whose payee was new (first_seen missing or null), window 90, excl current.
f.out_sum_30m_inc = sum of amount over outgoing payments (4 kinds) of the same account, window 30, INCL current.
f.out_sum_15m, f.out_sum_30m, f.out_sum_60m, f.out_sum_90m = sum of amount over outgoing payments (4 kinds) of the same account in the 15/30/60/90 minutes before this event, excl current.
f.payers_60m = number of different sending accounts among transfers to the same payee account, window 60, excl current.
f.senders_15m = number of different sending accounts among transfers to the same payee account, window 15, INCL current.
f.senders_to_cp_60m = number of different sending accounts among transfers to the same payee account, window 60, INCL current.
f.small_card_10m = number of card payments of the same card with amount at most 100, window 10, excl current.
f.tr_max_60m = largest amount among transfers of the same account, window 60, excl current.
"""

SYSTEM_PROMPT = r"""You translate ONE fraud rule, spoken in English by a bank risk desk, into an exact JSON rule.

OUTPUT: a single JSON object, nothing else:
{"when": <condition>, "decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false, "stop": true|false}
condition := {"fact": <keyword>, "op": <op>, "value": <value>} | {"all": [condition, ...]} | {"any": [condition, ...]} | {"not": condition}
ops: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing.
reason: ACCOUNT_TAKEOVER, MULE_ACTIVITY, SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION, NONE.

KEYWORD TABLE (the ONLY facts that exist):
""" + KEYWORDS + r"""

HOW THE DESK SPEAKS (follow exactly):
- Things are named by meaning, never by code name. Pick the ONE keyword whose meaning matches EVERY detail (event kinds, same account vs same customer vs same card/device/payee, window length, whether the current event counts, failed vs successful). Never substitute a near keyword. If no keyword matches every detail (e.g. a window that is not listed, a risk score, anything not in the table), use the fact "undefined.<short_snake_name>" for that leaf, keeping the operator and value as said.
- "a transfer to a payee they have never paid before" / "a new payee" = {"fact":"counterparty.is_new","op":"eq","value":true} ONLY.
- NEVER add an event.type condition just because the text says "the transfer", "the cash-out", "the card", "this payment" etc. while describing a fact. Only add event.type when the text states the kind of event as a separate condition of its own ("the event is a card payment", "it is an MFS cash-out").
- Features are matched by meaning, not by name. Map the description to the table row: e.g. "the payee's account has received transfers from N or more different accounts in the 30 minutes before this event, counting this transfer too" = f.cp_senders_30m (same for 15 -> f.senders_15m, 60 -> f.senders_to_cp_60m; without "counting this one" over 60 -> f.payers_60m). "card payments of at most 100 Taka in the 10 minutes before" = f.small_card_10m. Use undefined.* ONLY when no table row matches every detail.
- "the payee" on a transfer is the COUNTERPARTY: the payee's account/bank/name = event.counterparty.account_id/.bank/.name. event.beneficiary.* is ONLY the payee saved by a beneficiary-add event. "the payee was added (saved) as a beneficiary N minutes ago" = counterparty.mins_since_beneficiary_add.
- Use the boundary word exactly: "less than" is lt (never lte), "more than" is gt (never gte).
- A single condition is written as the leaf itself, not wrapped in "all"/"any".
- "the amount" = event.amount. Numbers are written in digits exactly as in the rule; copy them as JSON integers.
- Boundaries: "X or more", "at least X" -> gte. "X or less", "no more than X" -> lte. "more than X" -> gt. "less than X" -> lt. "X minutes ago or less" on a minutes-since fact -> lte X.
- "is not equal to" / "is something other than" -> neq. "it is not the case that ..." -> {"not": ...} over exactly the group it covers. "is missing or null" -> is_missing (value null).
- "is one of" -> in with the array; "is none of" -> not_in with the array (also for one element). "contains any of these, ignoring case: ..." -> contains_any with the array of strings.
- "one of an empty list of values, which is never true" -> in with []. "none of an empty list" -> not_in with []. "all of an empty list of conditions, which is always true" -> {"all": []}. "any of an empty list of conditions" -> {"any": []}.
- Open text values are in double quotes: copy them EXACTLY (case, spacing, punctuation, Bangla script) as JSON strings.
- Types: booleans are true/false; null is null. When the desk names a type, keep it: "the number 1" -> 1 (integer), "the string \"7000\"" -> "7000" (string), "the boolean true" -> true. Never convert between types.
- Published enum values said in plain words map to the exact enum: "sent by RTGS" -> event.rail eq "RTGS"; "elderly customers" -> event.customer.segment eq "ELDERLY"; "aged 60 or more" -> event.customer.age_band eq "60+"; "expat family" -> "EXPAT_FAMILY"; "online" card use -> event.entry_mode eq "ONLINE"; "at a point of sale" -> "POS"; verdict FRAUD/LEGIT.
- Grouping: "both ... and ..." -> all; "either ... or ..." -> any; "all of these: ..." / "three things come together: ..." -> all; "any one of these: ..." -> any. Nest exactly as spoken. A top-level list of conditions joined by "and" -> all.
- Outcome words: "approve it" -> APPROVE, "hold it (for the analysts)" -> HOLD, "decline it" -> DECLINE. Reason: "as an account takeover" -> ACCOUNT_TAKEOVER, "as mule activity" -> MULE_ACTIVITY, "as a social engineering scam" -> SOCIAL_ENGINEERING_SCAM, "as card testing" -> CARD_TESTING, "as a dormant reactivation" -> DORMANT_REACTIVATION, "with no fraud reason" -> NONE.
- "freeze the account" -> freeze true; not said -> false (freeze only with DECLINE).
- "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.
- Nothing extra: every part of the condition is said, add NO condition that is not said. Memo/reason hints are context only; translate the text literally even if it looks like a mistake.
"""

FEW_SHOT = [
    ("Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules.",
     {"when": {"all": [
         {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
         {"fact": "counterparty.is_new", "op": "eq", "value": True},
         {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
                  {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
      "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True, "stop": True}),
    ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.",
     {"when": {"all": [
         {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
         {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
      "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False}),
]


class BadOutput(Exception):
    pass


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def check_cond(c, depth=0):
    if not isinstance(c, dict) or depth > 12:
        raise BadOutput("condition not object")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if len(c) != 1 or not isinstance(c[k], list):
            raise BadOutput(f"bad {k}")
        for x in c[k]:
            check_cond(x, depth + 1)
        if len(c[k]) == 1:  # all[x] == any[x] == x: store the canonical form
            only = c.pop(k)[0]
            c.update(only)
        return
    if "not" in c:
        if len(c) != 1:
            raise BadOutput("bad not")
        check_cond(c["not"], depth + 1)
        return
    fact, op = c.get("fact"), c.get("op")
    if not isinstance(fact, str) or op not in OPS:
        raise BadOutput(f"bad leaf {c}")
    v = c.get("value")
    if isinstance(v, float):
        if v != int(v):
            raise BadOutput("float value")
        c["value"] = v = int(v)
    if op in ("in", "not_in", "contains_any"):
        if not isinstance(v, list):
            raise BadOutput(f"{op} needs array")
        if op == "contains_any" and not all(isinstance(x, str) for x in v):
            raise BadOutput("contains_any needs strings")
        if any(isinstance(x, float) for x in v):
            raise BadOutput("float in list")
    elif op in ("gt", "gte", "lt", "lte"):
        if not _is_int(v):
            raise BadOutput(f"{op} needs integer")
    elif op in ("eq", "neq"):
        if "value" not in c or isinstance(v, (list, dict)):
            raise BadOutput("eq/neq needs scalar")
    else:  # is_missing
        c["value"] = None
    # facts not in the table must be marked undefined.*; known names are kept as-is
    if not (fact.startswith("event.") or fact in BUILTINS or fact in FEATURES or fact.startswith("undefined.")):
        c["fact"] = "undefined." + fact


def check_rule(obj):
    if not isinstance(obj, dict):
        raise BadOutput("not object")
    out = {
        "when": obj.get("when"),
        "decision": obj.get("decision"),
        "reason": obj.get("reason"),
        "freeze": obj.get("freeze", False),
        "stop": obj.get("stop"),
    }
    check_cond(out["when"])
    if out["decision"] not in DECISIONS or out["reason"] not in REASONS:
        raise BadOutput("bad decision/reason")
    if not isinstance(out["freeze"], bool) or not isinstance(out["stop"], bool):
        raise BadOutput("bad freeze/stop")
    if out["decision"] != "DECLINE":
        out["freeze"] = False
    return out


_client = None


def client():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=LLM_CALL_TIMEOUT)
    return _client


def _messages(texts):
    """One call compiles a whole batch of rule texts (system prompt paid once)."""
    msgs = [{"role": "system", "content": SYSTEM_PROMPT + BATCH_NOTE}]
    shots = [t for t, _ in FEW_SHOT]
    msgs.append({"role": "user", "content": _numbered(shots)})
    msgs.append({"role": "assistant", "content": json.dumps({"rules": [o for _, o in FEW_SHOT]}, ensure_ascii=False)})
    msgs.append({"role": "user", "content": _numbered(texts)})
    return msgs


BATCH_NOTE = """
INPUT/OUTPUT FORMAT: you receive N numbered rule texts. Translate each one independently.
Answer with ONE JSON object {"rules": [rule_1, ..., rule_N]}: exactly N rule objects, in the same order.
"""


def _numbered(texts):
    return "\n\n".join(f"RULE {i + 1}:\n{t}" for i, t in enumerate(texts))


def _extract_json(s):
    s = s.strip()
    if s.startswith("```"):
        s = s.strip("`")
        s = s[s.find("{"):]
    i = s.find("{")
    if i < 0:
        raise BadOutput("no json")
    obj, _ = json.JSONDecoder().raw_decode(s[i:])  # first JSON object; ignore trailing text
    return obj


MODELS = [m.strip() for m in os.getenv("LLM_MODEL", "").split(",") if m.strip()]
COOLDOWN = {}  # model -> monotonic time until which it is rate-limited


class RateLimited(Exception):
    pass


async def _llm_batch(model, texts, timeout):
    """One LLM call. Returns list (same length as texts) of compiled rule or None if that one was bad."""
    base = os.environ["LLM_BASE_URL"].rstrip("/")
    payload = {"model": model, "messages": _messages(texts), "temperature": 0}
    if os.getenv("LLM_JSON_MODE") == "1":
        payload["response_format"] = {"type": "json_object"}
    if os.getenv("LLM_REASONING_EFFORT") and "gpt-oss" in model:  # reasoning models only
        payload["reasoning_effort"] = os.environ["LLM_REASONING_EFFORT"]
    r = await client().post(f"{base}/chat/completions", json=payload, timeout=timeout,
                            headers={"Authorization": f"Bearer {os.environ.get('LLM_API_KEY', '')}"})
    if r.status_code == 429:
        try:
            wait = float(r.headers.get("retry-after", "10"))
        except ValueError:
            wait = 10.0
        COOLDOWN[model] = time.monotonic() + wait
        raise RateLimited(f"{model} rate-limited for {wait}s")
    r.raise_for_status()
    rules = _extract_json(r.json()["choices"][0]["message"]["content"]).get("rules")
    if not isinstance(rules, list) or len(rules) != len(texts):
        raise BadOutput(f"expected {len(texts)} rules, got {len(rules) if isinstance(rules, list) else rules!r}")
    out = []
    for t, obj in zip(texts, rules):
        try:
            out.append(check_rule(obj))
        except BadOutput as e:
            print(f"[compiler] {model} bad rule output ({e}) for: {t[:80]}", flush=True)
            out.append(None)
    return out


async def _compile_batch(texts):
    """Compile texts with as few calls as possible: try models in order, skipping rate-limited ones,
    retrying only the texts whose output was bad. Fills CACHE."""
    start = time.monotonic()
    todo = list(texts)
    attempts = 0
    while todo and attempts < 4:
        left = LLM_CALL_TIMEOUT - (time.monotonic() - start)
        if left < 0.7:
            break
        now = time.monotonic()
        ready = [m for m in MODELS if COOLDOWN.get(m, 0) <= now]
        if not ready:
            soonest = min(COOLDOWN[m] for m in MODELS) - now
            if soonest > left - 1.5:
                break
            await asyncio.sleep(soonest)
            continue
        model = ready[0]
        attempts += 1
        try:
            res = await _llm_batch(model, todo, left)
        except Exception as e:  # noqa: BLE001
            print(f"[compiler] {type(e).__name__}: {e}", flush=True)
            if not isinstance(e, RateLimited):
                COOLDOWN[model] = time.monotonic() + 2  # try another model next
            continue
        for t, rule in zip(todo, res):
            if rule is not None:
                CACHE[t] = rule
        todo = [t for t, rule in zip(todo, res) if rule is None]
    if todo:
        raise BadOutput(f"{len(todo)} rule(s) not compiled")


def compile_texts(texts):
    """Returns {text: awaitable compiled rule}. Uncached texts not already in flight go in ONE batch."""
    loop = asyncio.get_running_loop()
    out, missing = {}, []
    for t in dict.fromkeys(texts):
        if t in CACHE:
            fut = loop.create_future()
            fut.set_result(CACHE[t])
            out[t] = fut
        elif t in INFLIGHT:
            out[t] = INFLIGHT[t]
        else:
            missing.append(t)
    if missing:
        batch = asyncio.ensure_future(_compile_batch(missing))

        async def pick(t):
            try:
                await batch
            finally:
                INFLIGHT.pop(t, None)
            if t not in CACHE:
                raise BadOutput("not compiled")
            return CACHE[t]
        for t in missing:
            out[t] = INFLIGHT[t] = asyncio.ensure_future(pick(t))
            out[t].add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
    return out


async def compile_text(text):
    return await compile_texts([text])[text]


def start_ruleset(ruleset):
    """Begin compiling every enabled rule now (prefetch). Returns a task -> list of compiled rules."""
    enabled = [r for r in ruleset["rules"] if r["enabled"]]
    futs = compile_texts([r["text"] for r in enabled])

    async def gather():
        compiled = await asyncio.gather(*(futs[r["text"]] for r in enabled))
        return [dict(id=r["id"], priority=r["priority"], when=c["when"],
                     then={"decision": c["decision"], "reason": c["reason"], "freeze": c["freeze"]},
                     stop=c["stop"])
                for r, c in zip(enabled, compiled)]

    task = asyncio.ensure_future(gather())
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)  # silence warnings
    return task

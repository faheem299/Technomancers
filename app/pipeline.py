"""
Decision pipeline for money events.
"""
from app.session import Session, MONEY_OUT_TYPES, MONEY_IN_TYPES
from app.features import compute_builtin_facts, compute_features, compute_counterparty_mins_since_beneficiary_add
from app.rule_engine import evaluate_ruleset
from app.rule_compiler import extract_fact_keywords


NON_MONEY_RESPONSE = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}

SYSTEM_FACT_KEYWORDS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


def build_facts(event: dict, session: Session, fact_keywords: set) -> dict:
    """Build the facts dict from event + history."""
    history = session.get_history_before(event)
    balance_before = session.balances.get(event.get("account_id"), 0)

    facts = {}

    # Built-in facts
    builtin = compute_builtin_facts(event, balance_before, session.confirmed_fraud_payees)
    for k, v in builtin.items():
        if k in fact_keywords:
            facts[k] = v

    # counterparty.mins_since_beneficiary_add
    if "counterparty.mins_since_beneficiary_add" in fact_keywords:
        v = compute_counterparty_mins_since_beneficiary_add(event, history)
        facts["counterparty.mins_since_beneficiary_add"] = v

    # f.* features
    feature_keywords = {k for k in fact_keywords if k.startswith("f.")}
    if feature_keywords:
        feature_vals = compute_features(event, history, feature_keywords)
        facts.update(feature_vals)

    return facts


def process_money_event(event: dict, session: Session) -> dict:
    etype = event.get("type")
    account_id = event.get("account_id")
    amount = event.get("amount", 0)
    seq = event.get("seq")
    ts = event.get("ts")

    # Step 1: Money IN
    if etype in MONEY_IN_TYPES:
        session.apply_money_effect(event, "APPROVE", seq)
        balance_after = session.balances.get(account_id, 0)
        return {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": balance_after,
            "facts": {},
            "explanation": f"Money in: {etype} credited {amount} Taka.",
        }

    # Step 2: Frozen account
    if account_id in session.frozen:
        return {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": session.balances.get(account_id, 0),
            "facts": {},
            "explanation": "Account is frozen.",
        }

    # Step 3: Insufficient funds
    available = session.balances.get(account_id, 0)
    if available < amount:
        return {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": available,
            "facts": {},
            "explanation": f"Insufficient funds: balance {available}, amount {amount}.",
        }

    # Step 4: Rule engine
    fact_keywords = extract_fact_keywords(session.ruleset)
    facts = build_facts(event, session, fact_keywords)

    rule_result = evaluate_ruleset(session.ruleset, facts)
    decision = rule_result["decision"]
    reason = rule_result["reason"]
    freeze = rule_result.get("freeze", False)
    matched_rules = rule_result["matched_rules"]

    # Step 5: Hold capacity
    if decision == "HOLD":
        if not session.hold_capacity_available(ts):
            decision = "APPROVE"
            reason = "HOLD_CAPACITY_EXCEEDED"
            # matched_rules unchanged

    # Step 6: Freeze
    actions = []
    if decision == "DECLINE" and freeze:
        session.frozen.add(account_id)
        actions = [{"type": "FREEZE", "account_id": account_id}]

    # Step 7: Apply and store
    if decision == "HOLD":
        session.consume_hold_capacity(ts)
    session.apply_money_effect(event, decision, seq)
    balance_after = session.balances.get(account_id, 0)
    if decision == "DECLINE":
        balance_after = available  # unchanged

    # Build facts response (only keywords the live rules read, null for missing)
    facts_response = {}
    for k in fact_keywords:
        if k.startswith("event."):
            continue  # never echo event.* fields
        facts_response[k] = facts.get(k)

    return {
        "decision": decision,
        "reason_codes": [reason] if reason else ["NONE"],
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": balance_after,
        "facts": facts_response,
        "explanation": (
            f"{decision} ({reason}); matched: {matched_rules}; "
            f"facts: {facts_response}"
        ),
    }

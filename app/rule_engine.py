"""
Evaluate compiled rules against a set of facts.
"""
import unicodedata


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def _eval_leaf(fact_val, op: str, value) -> bool:
    MISSING = object()

    if op == "is_missing":
        return fact_val is None

    # For all other ops: missing/null = false
    if fact_val is None:
        return False

    if op == "eq":
        if type(fact_val) != type(value):
            return False
        return fact_val == value

    if op == "neq":
        if type(fact_val) != type(value):
            return False
        return fact_val != value

    if op == "gt":
        if not isinstance(fact_val, (int, float)) or isinstance(fact_val, bool):
            return False
        return fact_val > value

    if op == "gte":
        if not isinstance(fact_val, (int, float)) or isinstance(fact_val, bool):
            return False
        return fact_val >= value

    if op == "lt":
        if not isinstance(fact_val, (int, float)) or isinstance(fact_val, bool):
            return False
        return fact_val < value

    if op == "lte":
        if not isinstance(fact_val, (int, float)) or isinstance(fact_val, bool):
            return False
        return fact_val <= value

    if op == "in":
        if not isinstance(value, list) or len(value) == 0:
            return False
        for elem in value:
            if type(fact_val) == type(elem) and fact_val == elem:
                return True
        return False

    if op == "not_in":
        if not isinstance(value, list) or len(value) == 0:
            return True
        for elem in value:
            if type(fact_val) == type(elem) and fact_val == elem:
                return False
        return True

    if op == "contains_any":
        if not isinstance(fact_val, str):
            return False
        if not isinstance(value, list) or len(value) == 0:
            return False
        fact_norm = _nfc_lower(fact_val)
        for elem in value:
            if not isinstance(elem, str):
                continue
            elem_norm = _nfc_lower(elem)
            if elem_norm in fact_norm:
                return True
        return False

    return False


def _get_fact(facts: dict, fact_key: str):
    """Return fact value or None if missing."""
    return facts.get(fact_key)


def evaluate_condition(condition: dict, facts: dict) -> bool:
    if condition is None:
        return False

    if "fact" in condition:
        fact_val = _get_fact(facts, condition["fact"])
        return _eval_leaf(fact_val, condition["op"], condition.get("value"))

    if "all" in condition:
        children = condition["all"]
        if len(children) == 0:
            return True
        return all(evaluate_condition(c, facts) for c in children)

    if "any" in condition:
        children = condition["any"]
        if len(children) == 0:
            return False
        return any(evaluate_condition(c, facts) for c in children)

    if "not" in condition:
        return not evaluate_condition(condition["not"], facts)

    return False


def evaluate_ruleset(compiled_ruleset: dict, facts: dict) -> dict:
    """
    Evaluate rules in priority order.
    Returns {decision, reason, freeze, matched_rules, stop}
    """
    rules = compiled_ruleset.get("compiled_rules", [])
    default = compiled_ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"})

    # Sort by priority asc, then id asc (codepoint order)
    enabled_rules = [r for r in rules if r.get("enabled", True) and r.get("compiled")]
    enabled_rules.sort(key=lambda r: (r["priority"], r["id"]))

    matched_rules = []
    final_decision = None
    final_reason = None
    final_freeze = False
    stopped = False

    for rule in enabled_rules:
        compiled = rule["compiled"]
        when = compiled.get("when", {})

        if evaluate_condition(when, facts):
            then = compiled.get("then", {})
            decision = then.get("decision")
            reason = then.get("reason", "NONE")
            freeze = then.get("freeze", False)
            stop = compiled.get("stop", False)

            matched_rules.append(rule["id"])

            if final_decision is None:
                final_decision = decision
                final_reason = reason
                final_freeze = freeze

            if stop:
                stopped = True
                break

    if final_decision is None:
        final_decision = default.get("decision", "APPROVE")
        final_reason = default.get("reason", "NONE")
        final_freeze = False

    return {
        "decision": final_decision,
        "reason": final_reason,
        "freeze": final_freeze,
        "matched_rules": matched_rules,
    }

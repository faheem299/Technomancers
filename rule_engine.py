"""Strict AST rule evaluator and multi-rule aggregation for Night Watch."""
from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Any, Dict, List, Set, Tuple

from features import (
    ALL_GRADED_FACT_NAMES,
    FEATURE_SPECS,
    MISSING,
    compute_builtin_fact,
    compute_feature,
    get_event_path,
)
from models import BUILTIN_FACTS, DECISION_RANK, is_strict_int


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def collect_referenced_facts(cond: dict, out: List[str], seen: Set[str]) -> None:
    """Collect all fact keywords referenced in a condition tree in left-to-right order."""
    if "fact" in cond:
        f = cond["fact"]
        if isinstance(f, str) and f not in seen:
            seen.add(f)
            out.append(f)
    elif "all" in cond:
        for child in cond["all"]:
            collect_referenced_facts(child, out, seen)
    elif "any" in cond:
        for child in cond["any"]:
            collect_referenced_facts(child, out, seen)
    elif "not" in cond:
        collect_referenced_facts(cond["not"], out, seen)


def eval_leaf(fact_val: Any, op: str, target_val: Any) -> bool:
    """Evaluate a single leaf condition with strict JSON typing (Rule Language §1.4)."""
    if op == "is_missing":
        return fact_val is MISSING or fact_val is None

    if fact_val is MISSING or fact_val is None:
        return False

    if op == "eq":
        return type(fact_val) is type(target_val) and fact_val == target_val

    if op == "neq":
        return type(fact_val) is type(target_val) and fact_val != target_val

    if op in ("gt", "gte", "lt", "lte"):
        if not (is_strict_int(fact_val) and is_strict_int(target_val)):
            return False
        if op == "gt":
            return fact_val > target_val
        if op == "gte":
            return fact_val >= target_val
        if op == "lt":
            return fact_val < target_val
        return fact_val <= target_val

    if op in ("in", "not_in"):
        if not isinstance(target_val, list):
            return False
        found = any(type(el) is type(fact_val) and el == fact_val for el in target_val)
        return found if op == "in" else not found

    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(target_val, list):
            return False
        if not target_val:
            return False
        fact_norm = _nfc_lower(fact_val)
        for el in target_val:
            if isinstance(el, str) and _nfc_lower(el) in fact_norm:
                return True
        return False

    return False


def eval_condition(cond: dict, fact_resolver, depth: int = 0) -> bool:
    """Recursively evaluate a compiled condition AST with depth guard."""
    if depth > 12 or not isinstance(cond, dict):
        return False
    if "fact" in cond:
        val = fact_resolver(cond["fact"])
        return eval_leaf(val, cond["op"], cond.get("value"))
    if "all" in cond:
        return all(eval_condition(c, fact_resolver, depth + 1) for c in cond["all"])
    if "any" in cond:
        return any(eval_condition(c, fact_resolver, depth + 1) for c in cond["any"])
    if "not" in cond:
        return not eval_condition(cond["not"], fact_resolver, depth + 1)
    return False


def evaluate_ruleset(
    compiled_ruleset: dict,
    event: dict,
    event_ts: datetime,
    account_balance: int,
    confirmed_fraud_payees: Set[str],
    beneficiary_add_ts: Dict[Tuple[str, str], datetime],
    history: List[Tuple[datetime, dict]],
) -> Tuple[str, List[str], List[str], bool, Dict[str, Any]]:
    """
    Evaluate all enabled rules in priority order.
    Returns (decision, reason_codes, matched_rules, should_freeze, facts_dict).
    """
    enabled_rules = sorted(
        (r for r in compiled_ruleset.get("rules", []) if r.get("enabled", True)),
        key=lambda r: (r["priority"], r["id"]),
    )

    # Collect all facts read by any enabled rule in order
    ref_order: List[str] = []
    ref_seen: Set[str] = set()
    for r in enabled_rules:
        collect_referenced_facts(r["when"], ref_order, ref_seen)

    computed_cache: Dict[str, Any] = {}
    facts_out: Dict[str, Any] = {}

    def resolve_fact(name: str) -> Any:
        if name in computed_cache:
            return computed_cache[name]
        if name.startswith("event."):
            val = get_event_path(event, name[len("event."):])
        elif name in BUILTIN_FACTS:
            val = compute_builtin_fact(
                name,
                event,
                event_ts,
                account_balance,
                confirmed_fraud_payees,
                beneficiary_add_ts,
            )
        elif name in FEATURE_SPECS:
            val = compute_feature(name, event, event_ts, history)
        else:
            val = MISSING
        computed_cache[name] = val
        return val

    # Populate facts_out with every built-in fact and feature referenced by enabled rules
    for name in ref_order:
        if name in ALL_GRADED_FACT_NAMES:
            val = resolve_fact(name)
            facts_out[name] = None if val is MISSING else val

    matched_rules: List[str] = []
    matched_objs: List[dict] = []

    for r in enabled_rules:
        if eval_condition(r["when"], resolve_fact):
            matched_rules.append(r["id"])
            matched_objs.append(r)
            if r.get("stop", False):
                break

    if not matched_objs:
        default = compiled_ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"})
        return default["decision"], [default["reason"]], [], False, facts_out

    # Aggregate decision: highest severity wins (DECLINE > HOLD > APPROVE)
    best_decision = max(
        (r["then"]["decision"] for r in matched_objs),
        key=lambda d: DECISION_RANK[d],
    )

    # Collect reason_codes in evaluation order, deduplicated, omitting NONE unless empty
    reasons: List[str] = []
    seen_reasons: Set[str] = set()
    for r in matched_objs:
        if r["then"]["decision"] == best_decision:
            rc = r["then"]["reason"]
            if rc != "NONE" and rc not in seen_reasons:
                seen_reasons.add(rc)
                reasons.append(rc)
    if not reasons:
        reasons = ["NONE"]

    should_freeze = best_decision == "DECLINE" and any(
        r["then"]["decision"] == "DECLINE" and r["then"].get("freeze", False)
        for r in matched_objs
    )

    return best_decision, reasons, matched_rules, should_freeze, facts_out

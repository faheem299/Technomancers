"""
Compile English rule text → structured condition using Claude API.
"""
import json
import os
import anthropic

_client = None

KEYWORD_TABLE_SUMMARY = """
FACTS (use exactly these keywords):

Event fields: event.type, event.amount, event.account_id, event.customer.id,
event.customer.segment (STUDENT/SALARIED/BUSINESS/ELDERLY/EXPAT_FAMILY/GENERAL),
event.customer.age_band (18-25/26-35/36-45/46-59/60+),
event.customer.account_age_days, event.customer.last_active_days,
event.customer.avg_monthly_out, event.customer.home_geo,
event.geo, event.device_id, event.rail (NPSB/BEFTN/RTGS/INTERNAL),
event.memo, event.counterparty.account_id, event.counterparty.bank,
event.counterparty.name, event.counterparty.first_seen,
event.agent_id, event.card_id, event.merchant.id, event.merchant.category,
event.merchant.country, event.entry_mode (ONLINE/POS),
event.biller_category, event.source, event.source_country,
event.success, event.old_device_id, event.new_device_id, event.method,
event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name,
event.ref_seq, event.verdict (FRAUD/LEGIT)

Built-in facts:
account.balance - integer, available balance before this event (money-out only)
txn.hour - integer 0-23, Dhaka hour (money-out only)
txn.geo_is_home - boolean, geo==customer.home_geo (money-out with geo)
txn.amount_pct_of_monthly_avg - integer, floor(amount*100/max(1,avg_monthly_out)) (money-out only)
counterparty.is_new - boolean, first_seen is null (TRANSFER only)
counterparty.first_seen_days - integer, days since first payment to payee (TRANSFER, missing if new)
counterparty.confirmed_fraud - boolean, analysts confirmed payee as fraudster (TRANSFER only)
counterparty.mins_since_beneficiary_add - integer, full minutes since customer added this payee as beneficiary (TRANSFER only, missing if never)

Features (f.*):
f.agents_90m - distinct MFS agents for same account in 90min window (current counts)
f.bills_20m - earlier BILL_PAY same account in 20min
f.card_30m - earlier CARD_TXN same card in 30min
f.card_cnt_5m - earlier CARD_TXN same card in 5min
f.card_count_10m - earlier CARD_TXN same card in 10min
f.card_max_120m - largest amount CARD_TXN same card in 120min (current counts), missing if none
f.card_max_30m - largest amount CARD_TXN same card in 30min, missing if none
f.card_txn_15m - earlier CARD_TXN same card in 15min
f.cash_count_60m - earlier MFS_CASHOUT same customer in 60min
f.cash_max_45m - largest amount MFS_CASHOUT same account in 45min, missing if none
f.cashouts_10m - earlier MFS_CASHOUT same account in 10min
f.cp_senders_30m - distinct senders to same payee in 30min (current counts)
f.cust_amt_60m - sum amount TRANSFER+LOGIN same customer in 60min (skip events without amount)
f.dev_big_60m - earlier TRANSFER+MFS_CASHOUT same device amount>=10000 in 60min
f.dev_fail_30m - earlier failed LOGIN same device in 30min
f.dev_people_60m - distinct customers LOGIN+TRANSFER same device in 60min
f.devices_60m - distinct devices LOGIN same customer in 60min
f.failed_25m - earlier failed LOGIN same customer in 25min
f.failed_logins_20m, f.failed_logins_30m, f.failed_logins_45m, f.failed_logins_60m - earlier failed LOGIN same customer in Nm
f.last_memo - memo of latest earlier TRANSFER same account
f.last_out_memo - memo of latest earlier TRANSFER+MFS_CASHOUT same account
f.last_reset_method - method of latest earlier PASSWORD_RESET same customer
f.mins_since_device_change - whole minutes since latest earlier DEVICE_CHANGE same customer
f.mins_since_fail - whole minutes since latest earlier failed LOGIN same customer
f.mins_since_login - whole minutes since latest earlier successful LOGIN same customer
f.mins_since_out - whole minutes since latest earlier TRANSFER/MFS_CASHOUT/CARD_TXN/BILL_PAY same account
f.mins_since_reset - whole minutes since latest earlier PASSWORD_RESET same customer
f.mins_since_sim_swap - whole minutes since latest earlier SIM_SWAP same customer
f.new_device - new_device_id from latest earlier DEVICE_CHANGE same customer
f.out_cnt_60m - earlier TRANSFER+MFS_CASHOUT+CARD_TXN+BILL_PAY same account in 60min
f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m, f.out_count_30m - earlier outgoing payments same account in Nm
f.out_new_sum_90m - sum amount TRANSFER to new payees (first_seen null) same account in 90min
f.out_sum_30m_inc - sum amount outgoing same account in 30min (current counts)
f.out_sum_15m, f.out_sum_30m, f.out_sum_60m, f.out_sum_90m - sum amount outgoing same account in Nm
f.payers_60m - distinct senders to same payee in 60min (current does NOT count)
f.senders_15m - distinct senders to same payee in 15min (current counts)
f.senders_to_cp_60m - distinct senders to same payee in 60min (current counts)
f.small_card_10m - earlier CARD_TXN same card amount<=100 in 10min
f.tr_max_60m - largest amount TRANSFER same account in 60min, missing if none

OPERATORS: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing

DECISIONS: APPROVE, HOLD, DECLINE
REASONS: ACCOUNT_TAKEOVER, MULE_ACTIVITY, SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION, NONE

WORDING CONVENTIONS:
- "X or more" / "at least X" = gte
- "X or less" / "no more than X" = lte
- "more than X" = gt
- "less than X" = lt
- "is not equal to" = neq
- "it is not the case that" = not
- "is missing or null" = is_missing
- "is one of" = in
- "is none of" = not_in
- "contains any of these, ignoring case" = contains_any
- "both A and B" / "all of these" = all
- "either A or B" / "any one of these" = any
- "approve it" = APPROVE, "hold it for the analysts" = HOLD, "decline it" = DECLINE
- "as an account takeover" = ACCOUNT_TAKEOVER reason
- "as mule activity" = MULE_ACTIVITY
- "as a social engineering scam" = SOCIAL_ENGINEERING_SCAM
- "as card testing" = CARD_TESTING
- "as a dormant reactivation" = DORMANT_REACTIVATION
- "with no fraud reason" = NONE reason
- "freeze the account" = freeze: true
- "don't check any further rules" = stop: true
- "keep checking the rest" = stop: false
- Outgoing payments = transfers, MFS cash-outs, card payments, bill payments
"""

SYSTEM_PROMPT = f"""You are a rule compiler for a bank fraud detection system.
Convert English rule text to exact JSON structure.

{KEYWORD_TABLE_SUMMARY}

Output ONLY valid JSON with this exact structure:
{{
  "when": <condition>,
  "then": {{"decision": "APPROVE|HOLD|DECLINE", "reason": "REASON_CODE", "freeze": false}},
  "stop": true|false
}}

Where condition is one of:
- {{"fact": "keyword", "op": "operator", "value": <value>}}
- {{"all": [<condition>, ...]}}
- {{"any": [<condition>, ...]}}
- {{"not": <condition>}}

freeze field: only include if true (freeze: true means decline + freeze account).
If a rule mentions something not in the keyword table, use {{"fact": "UNKNOWN", "op": "is_missing", "value": null}} for that part.
Output ONLY the JSON object, no markdown, no explanation."""


def get_client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))
    return _client


def compile_rule_text(rule_text: str) -> dict:
    """Call Claude to compile English rule text to structured JSON."""
    client = get_client()
    message = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=1024,
        messages=[
            {
                "role": "user",
                "content": f"Compile this rule to JSON:\n\n{rule_text}"
            }
        ],
        system=SYSTEM_PROMPT,
    )
    text = message.content[0].text.strip()
    # Strip markdown code blocks if present
    if text.startswith("```"):
        lines = text.split("\n")
        text = "\n".join(lines[1:-1])
    return json.loads(text)


def compile_ruleset(ruleset: dict) -> dict:
    """
    Compile all rules in a ruleset.
    Returns compiled ruleset with 'compiled_rules' list added.
    Raises ValueError if any rule fails to compile.
    """
    compiled_rules = []
    for rule in ruleset.get("rules", []):
        if not rule.get("enabled", True):
            compiled_rules.append({**rule, "compiled": None})
            continue
        try:
            compiled = compile_rule_text(rule["text"])
            compiled_rules.append({**rule, "compiled": compiled})
        except Exception as e:
            raise ValueError(f"Failed to compile rule {rule['id']}: {e}")

    return {**ruleset, "compiled_rules": compiled_rules}


def extract_fact_keywords(ruleset: dict) -> set:
    """Extract all fact keywords used by enabled rules in the compiled ruleset."""
    keywords = set()

    def walk_condition(cond):
        if not cond:
            return
        if "fact" in cond:
            keywords.add(cond["fact"])
        elif "all" in cond:
            for c in cond["all"]:
                walk_condition(c)
        elif "any" in cond:
            for c in cond["any"]:
                walk_condition(c)
        elif "not" in cond:
            walk_condition(cond["not"])

    for rule in ruleset.get("compiled_rules", []):
        if not rule.get("enabled", True):
            continue
        compiled = rule.get("compiled")
        if compiled:
            walk_condition(compiled.get("when"))

    return keywords

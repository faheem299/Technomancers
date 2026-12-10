"""
Compute all f.* features and built-in facts from event history.
Every feature defined in the keyword table is implemented here.
"""
from datetime import datetime, timezone, timedelta
import unicodedata

DHAKA = timezone(timedelta(hours=6))


def to_dhaka(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts)
    return dt.astimezone(DHAKA)


def _in_window(event_ts: str, current_ts: str, window_minutes: int) -> bool:
    t = to_dhaka(current_ts).timestamp()
    e = to_dhaka(event_ts).timestamp()
    return (t - window_minutes * 60) <= e <= t


def _whole_minutes(earlier_ts: str, later_ts: str) -> int:
    e = to_dhaka(earlier_ts).timestamp()
    l = to_dhaka(later_ts).timestamp()
    return int((l - e) // 60)


def _calendar_days_dhaka(earlier_date_str: str, current_ts: str) -> int:
    current_date = to_dhaka(current_ts).date()
    earlier_date = datetime.strptime(earlier_date_str, "%Y-%m-%d").date()
    return (current_date - earlier_date).days


def compute_builtin_facts(event: dict, balance_before: int, confirmed_fraud_payees: set) -> dict:
    facts = {}
    etype = event.get("type")
    money_out_types = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}

    if etype in money_out_types or etype in {"SALARY_CREDIT", "REMITTANCE_IN"}:
        if etype in money_out_types:
            facts["account.balance"] = balance_before
            ts = event["ts"]
            hour = to_dhaka(ts).hour
            facts["txn.hour"] = hour

            geo = event.get("geo")
            home_geo = event.get("customer", {}).get("home_geo")
            if geo is not None and etype in {"TRANSFER", "MFS_CASHOUT"}:
                facts["txn.geo_is_home"] = (geo == home_geo)
            # txn.geo_is_home missing on events without geo

            amount = event.get("amount", 0)
            avg = event.get("customer", {}).get("avg_monthly_out", 0)
            facts["txn.amount_pct_of_monthly_avg"] = int(amount * 100 // max(1, avg))

    if etype == "TRANSFER":
        cp = event.get("counterparty", {})
        first_seen = cp.get("first_seen")
        facts["counterparty.is_new"] = (first_seen is None)
        if first_seen is not None:
            facts["counterparty.first_seen_days"] = _calendar_days_dhaka(first_seen, event["ts"])
        # else missing (we won't include it, caller filters None)

        cp_account = cp.get("account_id")
        facts["counterparty.confirmed_fraud"] = (cp_account in confirmed_fraud_payees)

    return facts


def compute_counterparty_mins_since_beneficiary_add(event: dict, history: list) -> int | None:
    if event.get("type") != "TRANSFER":
        return None
    cp_account = event.get("counterparty", {}).get("account_id")
    customer_id = event.get("customer", {}).get("id")
    current_ts = to_dhaka(event["ts"]).timestamp()

    latest = None
    for h in history:
        if h.get("type") != "BENEFICIARY_ADD":
            continue
        if h.get("customer", {}).get("id") != customer_id:
            continue
        b_account = h.get("beneficiary", {}).get("account_id")
        if b_account != cp_account:
            continue
        h_ts = to_dhaka(h["ts"]).timestamp()
        if latest is None or h_ts > latest:
            latest = h_ts

    if latest is None:
        return None
    return int((current_ts - latest) // 60)


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def compute_features(event: dict, history: list, keywords_needed: set) -> dict:
    """Compute only the f.* features that are in keywords_needed."""
    result = {}
    ts = event["ts"]
    etype = event.get("type")
    customer_id = event.get("customer", {}).get("id")
    account_id = event.get("account_id")
    card_id = event.get("card_id")
    device_id = event.get("device_id")
    cp_account = event.get("counterparty", {}).get("account_id") if etype == "TRANSFER" else None

    def need(key: str) -> bool:
        return key in keywords_needed

    # f.agents_90m
    if need("f.agents_90m"):
        agents = set()
        for h in history:
            if h.get("type") != "MFS_CASHOUT":
                continue
            if h.get("account_id") != account_id:
                continue
            if _in_window(h["ts"], ts, 90):
                a = h.get("agent_id")
                if a is not None:
                    agents.add((type(a).__name__, a))
        # current event counts if it qualifies
        if etype == "MFS_CASHOUT" and account_id:
            a = event.get("agent_id")
            if a is not None:
                agents.add((type(a).__name__, a))
        result["f.agents_90m"] = len(agents)

    # f.bills_20m
    if need("f.bills_20m"):
        count = sum(
            1 for h in history
            if h.get("type") == "BILL_PAY"
            and h.get("account_id") == account_id
            and _in_window(h["ts"], ts, 20)
        )
        result["f.bills_20m"] = count

    # f.card_30m
    if need("f.card_30m"):
        count = sum(
            1 for h in history
            if h.get("type") == "CARD_TXN"
            and h.get("card_id") == card_id
            and _in_window(h["ts"], ts, 30)
        )
        result["f.card_30m"] = count

    # f.card_cnt_5m
    if need("f.card_cnt_5m"):
        count = sum(
            1 for h in history
            if h.get("type") == "CARD_TXN"
            and h.get("card_id") == card_id
            and _in_window(h["ts"], ts, 5)
        )
        result["f.card_cnt_5m"] = count

    # f.card_count_10m
    if need("f.card_count_10m"):
        count = sum(
            1 for h in history
            if h.get("type") == "CARD_TXN"
            and h.get("card_id") == card_id
            and _in_window(h["ts"], ts, 10)
        )
        result["f.card_count_10m"] = count

    # f.card_max_120m (current counts)
    if need("f.card_max_120m"):
        amounts = [
            h.get("amount") for h in history
            if h.get("type") == "CARD_TXN"
            and h.get("card_id") == card_id
            and _in_window(h["ts"], ts, 120)
            and h.get("amount") is not None
        ]
        # current event also counts
        if etype == "CARD_TXN" and card_id and event.get("amount") is not None:
            amounts.append(event["amount"])
        result["f.card_max_120m"] = max(amounts) if amounts else None

    # f.card_max_30m (current does NOT count)
    if need("f.card_max_30m"):
        amounts = [
            h.get("amount") for h in history
            if h.get("type") == "CARD_TXN"
            and h.get("card_id") == card_id
            and _in_window(h["ts"], ts, 30)
            and h.get("amount") is not None
        ]
        result["f.card_max_30m"] = max(amounts) if amounts else None

    # f.card_txn_15m
    if need("f.card_txn_15m"):
        count = sum(
            1 for h in history
            if h.get("type") == "CARD_TXN"
            and h.get("card_id") == card_id
            and _in_window(h["ts"], ts, 15)
        )
        result["f.card_txn_15m"] = count

    # f.cash_count_60m (by customer.id)
    if need("f.cash_count_60m"):
        count = sum(
            1 for h in history
            if h.get("type") == "MFS_CASHOUT"
            and h.get("customer", {}).get("id") == customer_id
            and _in_window(h["ts"], ts, 60)
        )
        result["f.cash_count_60m"] = count

    # f.cash_max_45m (by account_id, current does NOT count)
    if need("f.cash_max_45m"):
        amounts = [
            h.get("amount") for h in history
            if h.get("type") == "MFS_CASHOUT"
            and h.get("account_id") == account_id
            and _in_window(h["ts"], ts, 45)
            and h.get("amount") is not None
        ]
        result["f.cash_max_45m"] = max(amounts) if amounts else None

    # f.cashouts_10m
    if need("f.cashouts_10m"):
        count = sum(
            1 for h in history
            if h.get("type") == "MFS_CASHOUT"
            and h.get("account_id") == account_id
            and _in_window(h["ts"], ts, 10)
        )
        result["f.cashouts_10m"] = count

    # f.cp_senders_30m (current counts)
    if need("f.cp_senders_30m"):
        senders = set()
        for h in history:
            if h.get("type") != "TRANSFER":
                continue
            if h.get("counterparty", {}).get("account_id") != cp_account:
                continue
            if not _in_window(h["ts"], ts, 30):
                continue
            a = h.get("account_id")
            if a is not None:
                senders.add((type(a).__name__, a))
        if etype == "TRANSFER" and cp_account and account_id:
            senders.add((type(account_id).__name__, account_id))
        result["f.cp_senders_30m"] = len(senders)

    # f.cust_amt_60m (TRANSFER or LOGIN with amount, by customer.id, current does NOT count)
    if need("f.cust_amt_60m"):
        total = sum(
            h.get("amount", 0) or 0 for h in history
            if h.get("type") in {"TRANSFER", "LOGIN"}
            and h.get("customer", {}).get("id") == customer_id
            and _in_window(h["ts"], ts, 60)
            and h.get("amount") is not None
        )
        result["f.cust_amt_60m"] = total

    # f.dev_big_60m (TRANSFER or MFS_CASHOUT, same device, amount>=10000, current does NOT count)
    if need("f.dev_big_60m"):
        count = sum(
            1 for h in history
            if h.get("type") in {"TRANSFER", "MFS_CASHOUT"}
            and h.get("device_id") == device_id
            and _in_window(h["ts"], ts, 60)
            and (h.get("amount") or 0) >= 10000
        )
        result["f.dev_big_60m"] = count

    # f.dev_fail_30m (LOGIN, same device, success=false, current does NOT count)
    if need("f.dev_fail_30m"):
        count = sum(
            1 for h in history
            if h.get("type") == "LOGIN"
            and h.get("device_id") == device_id
            and h.get("success") is False
            and _in_window(h["ts"], ts, 30)
        )
        result["f.dev_fail_30m"] = count

    # f.dev_people_60m (LOGIN or TRANSFER, same device, distinct customer.id, current does NOT count)
    if need("f.dev_people_60m"):
        people = set()
        for h in history:
            if h.get("type") not in {"LOGIN", "TRANSFER"}:
                continue
            if h.get("device_id") != device_id:
                continue
            if not _in_window(h["ts"], ts, 60):
                continue
            cid = h.get("customer", {}).get("id")
            if cid is not None:
                people.add((type(cid).__name__, cid))
        result["f.dev_people_60m"] = len(people)

    # f.devices_60m (LOGIN, same customer, distinct device_id, current does NOT count)
    if need("f.devices_60m"):
        devices = set()
        for h in history:
            if h.get("type") != "LOGIN":
                continue
            if h.get("customer", {}).get("id") != customer_id:
                continue
            if not _in_window(h["ts"], ts, 60):
                continue
            did = h.get("device_id")
            if did is not None:
                devices.add((type(did).__name__, did))
        result["f.devices_60m"] = len(devices)

    # f.failed_25m
    if need("f.failed_25m"):
        count = sum(
            1 for h in history
            if h.get("type") == "LOGIN"
            and h.get("customer", {}).get("id") == customer_id
            and h.get("success") is False
            and _in_window(h["ts"], ts, 25)
        )
        result["f.failed_25m"] = count

    # f.failed_logins_{N}m for N in 20, 30, 45, 60
    for n in [20, 30, 45, 60]:
        key = f"f.failed_logins_{n}m"
        if need(key):
            count = sum(
                1 for h in history
                if h.get("type") == "LOGIN"
                and h.get("customer", {}).get("id") == customer_id
                and h.get("success") is False
                and _in_window(h["ts"], ts, n)
            )
            result[key] = count

    # f.last_memo (latest TRANSFER for same account, its memo)
    if need("f.last_memo"):
        candidates = [
            h for h in history
            if h.get("type") == "TRANSFER"
            and h.get("account_id") == account_id
            and h.get("memo") is not None
        ]
        if candidates:
            latest = max(candidates, key=lambda h: h["ts"])
            result["f.last_memo"] = latest.get("memo")
        else:
            result["f.last_memo"] = None

    # f.last_out_memo (latest TRANSFER or MFS_CASHOUT for same account, its memo)
    if need("f.last_out_memo"):
        candidates = [
            h for h in history
            if h.get("type") in {"TRANSFER", "MFS_CASHOUT"}
            and h.get("account_id") == account_id
            and h.get("memo") is not None
        ]
        if candidates:
            latest = max(candidates, key=lambda h: h["ts"])
            result["f.last_out_memo"] = latest.get("memo")
        else:
            result["f.last_out_memo"] = None

    # f.last_reset_method
    if need("f.last_reset_method"):
        candidates = [
            h for h in history
            if h.get("type") == "PASSWORD_RESET"
            and h.get("customer", {}).get("id") == customer_id
            and h.get("method") is not None
        ]
        if candidates:
            latest = max(candidates, key=lambda h: h["ts"])
            result["f.last_reset_method"] = latest.get("method")
        else:
            result["f.last_reset_method"] = None

    # f.mins_since_device_change
    if need("f.mins_since_device_change"):
        candidates = [
            h for h in history
            if h.get("type") == "DEVICE_CHANGE"
            and h.get("customer", {}).get("id") == customer_id
        ]
        if candidates:
            latest = max(candidates, key=lambda h: h["ts"])
            result["f.mins_since_device_change"] = _whole_minutes(latest["ts"], ts)
        else:
            result["f.mins_since_device_change"] = None

    # f.mins_since_fail
    if need("f.mins_since_fail"):
        candidates = [
            h for h in history
            if h.get("type") == "LOGIN"
            and h.get("customer", {}).get("id") == customer_id
            and h.get("success") is False
        ]
        if candidates:
            latest = max(candidates, key=lambda h: h["ts"])
            result["f.mins_since_fail"] = _whole_minutes(latest["ts"], ts)
        else:
            result["f.mins_since_fail"] = None

    # f.mins_since_login (successful login)
    if need("f.mins_since_login"):
        candidates = [
            h for h in history
            if h.get("type") == "LOGIN"
            and h.get("customer", {}).get("id") == customer_id
            and h.get("success") is True
        ]
        if candidates:
            latest = max(candidates, key=lambda h: h["ts"])
            result["f.mins_since_login"] = _whole_minutes(latest["ts"], ts)
        else:
            result["f.mins_since_login"] = None

    # f.mins_since_out (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, same account)
    if need("f.mins_since_out"):
        candidates = [
            h for h in history
            if h.get("type") in {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
            and h.get("account_id") == account_id
        ]
        if candidates:
            latest = max(candidates, key=lambda h: h["ts"])
            result["f.mins_since_out"] = _whole_minutes(latest["ts"], ts)
        else:
            result["f.mins_since_out"] = None

    # f.mins_since_reset
    if need("f.mins_since_reset"):
        candidates = [
            h for h in history
            if h.get("type") == "PASSWORD_RESET"
            and h.get("customer", {}).get("id") == customer_id
        ]
        if candidates:
            latest = max(candidates, key=lambda h: h["ts"])
            result["f.mins_since_reset"] = _whole_minutes(latest["ts"], ts)
        else:
            result["f.mins_since_reset"] = None

    # f.mins_since_sim_swap
    if need("f.mins_since_sim_swap"):
        candidates = [
            h for h in history
            if h.get("type") == "SIM_SWAP"
            and h.get("customer", {}).get("id") == customer_id
        ]
        if candidates:
            latest = max(candidates, key=lambda h: h["ts"])
            result["f.mins_since_sim_swap"] = _whole_minutes(latest["ts"], ts)
        else:
            result["f.mins_since_sim_swap"] = None

    # f.new_device
    if need("f.new_device"):
        candidates = [
            h for h in history
            if h.get("type") == "DEVICE_CHANGE"
            and h.get("customer", {}).get("id") == customer_id
            and h.get("new_device_id") is not None
        ]
        if candidates:
            latest = max(candidates, key=lambda h: h["ts"])
            result["f.new_device"] = latest.get("new_device_id")
        else:
            result["f.new_device"] = None

    # f.out_cnt_60m
    if need("f.out_cnt_60m"):
        count = sum(
            1 for h in history
            if h.get("type") in {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
            and h.get("account_id") == account_id
            and _in_window(h["ts"], ts, 60)
        )
        result["f.out_cnt_60m"] = count

    # f.out_count_{N}m for N in 10, 15, 20, 25, 30
    for n in [10, 15, 20, 25, 30]:
        key = f"f.out_count_{n}m"
        if need(key):
            count = sum(
                1 for h in history
                if h.get("type") in {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
                and h.get("account_id") == account_id
                and _in_window(h["ts"], ts, n)
            )
            result[key] = count

    # f.out_new_sum_90m (TRANSFER, same account, first_seen missing/null, current does NOT count)
    if need("f.out_new_sum_90m"):
        total = sum(
            h.get("amount", 0) or 0 for h in history
            if h.get("type") == "TRANSFER"
            and h.get("account_id") == account_id
            and h.get("counterparty", {}).get("first_seen") is None
            and _in_window(h["ts"], ts, 90)
            and h.get("amount") is not None
        )
        result["f.out_new_sum_90m"] = total

    # f.out_sum_30m_inc (current COUNTS)
    if need("f.out_sum_30m_inc"):
        total = sum(
            h.get("amount", 0) or 0 for h in history
            if h.get("type") in {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
            and h.get("account_id") == account_id
            and _in_window(h["ts"], ts, 30)
            and h.get("amount") is not None
        )
        # current event also counts
        if etype in {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"} and account_id and event.get("amount") is not None:
            total += event["amount"]
        result["f.out_sum_30m_inc"] = total

    # f.out_sum_{N}m for N in 15, 30, 60, 90 (current does NOT count)
    for n in [15, 30, 60, 90]:
        key = f"f.out_sum_{n}m"
        if need(key):
            total = sum(
                h.get("amount", 0) or 0 for h in history
                if h.get("type") in {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
                and h.get("account_id") == account_id
                and _in_window(h["ts"], ts, n)
                and h.get("amount") is not None
            )
            result[key] = total

    # f.payers_60m (distinct account_id sending to same cp_account, current does NOT count)
    if need("f.payers_60m"):
        senders = set()
        for h in history:
            if h.get("type") != "TRANSFER":
                continue
            if h.get("counterparty", {}).get("account_id") != cp_account:
                continue
            if not _in_window(h["ts"], ts, 60):
                continue
            a = h.get("account_id")
            if a is not None:
                senders.add((type(a).__name__, a))
        result["f.payers_60m"] = len(senders)

    # f.senders_15m (current counts)
    if need("f.senders_15m"):
        senders = set()
        for h in history:
            if h.get("type") != "TRANSFER":
                continue
            if h.get("counterparty", {}).get("account_id") != cp_account:
                continue
            if not _in_window(h["ts"], ts, 15):
                continue
            a = h.get("account_id")
            if a is not None:
                senders.add((type(a).__name__, a))
        if etype == "TRANSFER" and cp_account and account_id:
            senders.add((type(account_id).__name__, account_id))
        result["f.senders_15m"] = len(senders)

    # f.senders_to_cp_60m (current counts)
    if need("f.senders_to_cp_60m"):
        senders = set()
        for h in history:
            if h.get("type") != "TRANSFER":
                continue
            if h.get("counterparty", {}).get("account_id") != cp_account:
                continue
            if not _in_window(h["ts"], ts, 60):
                continue
            a = h.get("account_id")
            if a is not None:
                senders.add((type(a).__name__, a))
        if etype == "TRANSFER" and cp_account and account_id:
            senders.add((type(account_id).__name__, account_id))
        result["f.senders_to_cp_60m"] = len(senders)

    # f.small_card_10m (card payments, amount<=100, current does NOT count)
    if need("f.small_card_10m"):
        count = sum(
            1 for h in history
            if h.get("type") == "CARD_TXN"
            and h.get("card_id") == card_id
            and (h.get("amount") or 0) <= 100
            and _in_window(h["ts"], ts, 10)
        )
        result["f.small_card_10m"] = count

    # f.tr_max_60m (TRANSFER, same account, current does NOT count)
    if need("f.tr_max_60m"):
        amounts = [
            h.get("amount") for h in history
            if h.get("type") == "TRANSFER"
            and h.get("account_id") == account_id
            and _in_window(h["ts"], ts, 60)
            and h.get("amount") is not None
        ]
        result["f.tr_max_60m"] = max(amounts) if amounts else None

    return result

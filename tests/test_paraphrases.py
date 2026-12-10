import os, sys, json; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from ruleparser import parse_rule
O=" hold it for the analysts as mule activity and keep checking the rest."
T={
"f.out_sum_30m":["If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this account in the 30 minutes before this one is 50000 Taka or more,",
 "If the account has sent 50000 Taka or more in total in outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 30 minutes before this one,",
 "If the sum of the amounts of the outgoing payments (transfers, MFS cash-outs, card payments or bill payments) made from the same account in the 30 minutes before this one is at least 50000,",
 "If, in the 30 minutes before this one, the account's outgoing payments (transfers, MFS cash-outs, card payments or bill payments) add up to 50000 Taka or more,"],
"f.out_sum_30m_inc":["If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes up to and including this one is 50000 or more,",
 "If the total of the account's outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 30 minutes before this one, counting this one too, is 50000 or more,"],
"f.out_sum_60m":["If the account's outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 60 minutes before this one total 80000 Taka or more,"],
"f.out_new_sum_90m":["If the total amount the account sent by transfer to payees it had never paid before, in the 90 minutes before this one, is 60000 or more,",
 "If the sum of transfers from the same account to new payees in the 90 minutes before this one is more than 60000,"],
"f.tr_max_60m":["If the largest transfer from the same account in the 60 minutes before this one is 30000 Taka or more,",
 "If the biggest amount among the account's earlier transfers in the 60 minutes before this one is at least 30000,"],
"f.bills_20m":["If the account has paid 2 or more bills in the 20 minutes before this one,","If the number of bill payments from the same account in the 20 minutes before this one is 2 or more,"],
"f.card_max_30m":["If the largest card payment on the same card in the 30 minutes before this one is less than 200,"],
"f.cash_max_45m":["If the biggest MFS cash-out from the same account in the 45 minutes before this one is 20000 or more,"],
"f.dev_big_60m":["If the number of transfers or MFS cash-outs of 10000 Taka or more made from the same device in the 60 minutes before this one is 2 or more,",
 "If the same device was used for 2 or more transfers or MFS cash-outs of at least 10000 Taka each in the 60 minutes before this one,"],
"f.dev_fail_30m":["If there were 3 or more failed logins on the same device in the 30 minutes before this one,","If the device used has failed to log in 3 or more times in the 30 minutes before this one,"],
"f.dev_people_60m":["If 3 or more different customers used the same device for logins or transfers in the 60 minutes before this one,"],
"f.devices_60m":["If the customer logged in from 3 or more different devices in the 60 minutes before this one,","If the number of different devices the customer used for logins in the 60 minutes before this one is 3 or more,"],
"counterparty.first_seen_days":["If the customer first paid this payee 5 days ago or less,","If the number of days since the customer first paid this payee is 5 or less,","If this payee was first paid by the customer no more than 5 days ago,"],
"counterparty.mins_since_beneficiary_add":["If the customer added this payee as a beneficiary 30 minutes ago or less,","If the payee was saved as a beneficiary less than 30 minutes ago,","If the number of minutes since the customer last added this payee as a beneficiary is 30 or less,"],
"f.cust_amt_60m":["If the total amount of the customer's transfers or logins in the 60 minutes before this one is 70000 or more,"],
"f.payers_60m":["If 4 or more different accounts sent transfers to this payee in the 60 minutes before this one,"],
"f.cp_senders_30m":["If the number of different accounts that sent transfers to the same payee account in the 30 minutes before this one, including this one, is 3 or more,"],
"f.small_card_10m":["If the same card had 3 or more card payments of 100 Taka or less in the 10 minutes before this one,"],
"f.card_count_10m":["If the same card was used for 3 or more card payments in the 10 minutes before this one,"],
"f.agents_90m":["If the account's MFS cash-outs in the 90 minutes before this one, including this one, went through 3 or more different agents,"],
}
bad=0
for exp,ts in T.items():
    for t in ts:
        r,c=parse_rule(t+O); w=r["when"]
        got=w.get("fact")
        if got!=exp: bad+=1; print("X",exp,c,json.dumps(w)[:200],"|",t[:80])
print("bad",bad)
for t in ["If it's a transfer to a payee they have never paid before for 50000 Taka or more,","If the customer is sending 1000 Taka or more to a new payee,","If it's a transfer of 20000 Taka or more to a payee the customer has never paid before,"]:
    r,c=parse_rule(t+O); print(c,json.dumps(r["when"]))

import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ruleparser import parse_rule
from parser_cases import CASES
ok = bad = 0
for text, exp in CASES:
    try:
        got, conf = parse_rule(text)
    except Exception as e:
        got, conf = {"error": str(e)}, False
    if exp is None:
        print("[info] conf=%s %s\n   %s" % (conf, text[:90], json.dumps(got)))
        continue
    if got == exp:
        ok += 1
    else:
        bad += 1
        print("[FAIL] conf=%s %s\n   got %s\n   exp %s" % (conf, text[:100], json.dumps(got, ensure_ascii=False), json.dumps(exp, ensure_ascii=False)))
print("parser cases: %d ok, %d failed" % (ok, bad))

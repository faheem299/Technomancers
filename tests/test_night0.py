"""
Test against Night 0 (P-03) to verify correctness.
Run: python test_night0.py
"""
import json
import httplib2
import sys

BASE_URL = "http://localhost:8000"

def test():
    with open("Night_Watch_Night_0.json") as f:
        night = json.load(f)

    deliveries = night["deliveries"]
    passed = 0
    failed = 0

    import urllib.request

    for delivery in deliveries:
        event = delivery["event"]
        expected_status = delivery["status"]
        expected_body = delivery["body"]

        data = json.dumps(event).encode()
        req = urllib.request.Request(
            f"{BASE_URL}/decide",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req) as resp:
                status = resp.status
                body = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            status = e.code
            body = json.loads(e.read())

        seq = event["seq"]
        ok = True

        if status != expected_status:
            print(f"[FAIL] seq={seq} status: got {status}, expected {expected_status}")
            ok = False

        for key, exp_val in expected_body.items():
            got_val = body.get(key)
            if key == "facts":
                for fk, fv in exp_val.items():
                    gfv = got_val.get(fk) if got_val else None
                    if gfv != fv:
                        print(f"[FAIL] seq={seq} facts.{fk}: got {gfv}, expected {fv}")
                        ok = False
            elif key == "explanation":
                pass  # not scored
            elif got_val != exp_val:
                print(f"[FAIL] seq={seq} {key}: got {got_val}, expected {exp_val}")
                ok = False

        if ok:
            print(f"[PASS] seq={seq} {event['type']}")
            passed += 1
        else:
            failed += 1

    print(f"\nResults: {passed} passed, {failed} failed out of {len(deliveries)}")


if __name__ == "__main__":
    test()

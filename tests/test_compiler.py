"""Compiler routing: parser when confident, LLM (mocked) when not, parser guess when LLM fails."""
import asyncio, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["GROQ_API_KEY"] = "test"
import compiler

calls = []
async def fake(prov, text, timeout):
    calls.append(text)
    if "BROKEN" in text:
        raise RuntimeError("down")
    return {"when": {"fact": "f.agents_90m", "op": "gte", "value": 3}, "decision": "APPROVE", "reason": "NONE",
            "freeze": True, "stop": False}
compiler._llm_once = fake

async def main():
    ok = True
    sure = "If the amount is 5 or more, hold it for the analysts as mule activity and keep checking the rest."
    r = await compiler.compile_text(sure)
    ok &= not calls and r["decision"] == "HOLD"
    unsure = "If the account made 2 or more MFS cash-outs through 3 or more different agents in the 90 minutes before this one, decline it as mule activity, freeze the account, and keep checking the rest."
    r = await compiler.compile_text(unsure)
    ok &= len(calls) == 1 and r["when"]["fact"] == "f.agents_90m" and r["decision"] == "DECLINE" and r["freeze"] is True and r["reason"] == "MULE_ACTIVITY"
    broken = unsure.replace("agents", "agents BROKEN")
    r = await compiler.compile_text(broken)
    ok &= r["decision"] == "DECLINE"   # parser best guess
    print("compiler routing ok" if ok else "compiler routing FAILED", compiler.STATS)
    return ok

sys.exit(0 if asyncio.run(main()) else 1)

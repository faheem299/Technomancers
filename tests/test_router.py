"""LLM router: interleaving, 404 removal, 429 cooldown, RPM cap. Network mocked."""
import asyncio, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.update(GROQ_API_KEY="g", GEMINI_API_KEY="m", GROQ_MODELS="a,b", GEMINI_MODELS="c", LLM_RPM="2", LLM_TPM_GROQ="0")
import importlib, compiler
importlib.reload(compiler)
import httpx

class Resp:
    def __init__(self, code, body=""):
        self.status_code, self.text, self.headers = code, body, {}
    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(str(self.status_code), request=None, response=None)
    def json(self):
        return {"choices": [{"message": {"content": '{"when":{"fact":"event.amount","op":"gte","value":1},"decision":"HOLD","reason":"NONE","freeze":false,"stop":false}'}}]}

seen = []
class FakeClient:
    async def post(self, url, json=None, **kw):
        m = json["model"]; seen.append(m)
        if m == "a": return Resp(404, "model not found")
        if m == "c": return Resp(429)
        return Resp(200)
compiler._client = FakeClient()

async def main():
    order = [p[0] for p in compiler.providers()]
    ok = order == ["groq:a", "gemini:c", "groq:b"]
    r = await compiler._llm("x")
    ok &= seen == ["a", "c", "b"] and r["decision"] == "HOLD"
    ok &= "groq:a" in compiler._dead and compiler._cool_until.get("gemini:c", 0) > 0
    seen.clear(); await compiler._llm("y"); ok &= seen == ["b"]
    seen.clear()
    try:
        await compiler._llm("z")      # b has used its 2 requests this minute
        ok = False
    except Exception:
        ok &= seen == []
    print("router ok" if ok else f"router FAILED {order} {seen}")
    return ok
sys.exit(0 if asyncio.run(main()) else 1)

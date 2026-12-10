"""FastAPI HTTP server exposing GET /health and POST /decide for Night Watch."""
from __future__ import annotations

import asyncio
import json
import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from session_manager import NightWatchEngine

MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MB safety guard

app = FastAPI(
    title="Byte City Night Watch Engine",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
engine = NightWatchEngine()


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.exception_handler(Exception)
async def safe_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # Never leak internal tracebacks, file paths, or API keys
    return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR"})


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError, ValueError):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    try:
        status_code, body = await asyncio.wait_for(engine.handle_request(payload), timeout=7.5)
        return JSONResponse(status_code=status_code, content=body)
    except asyncio.TimeoutError:
        return JSONResponse(status_code=503, content={"error": "TIMEOUT"})


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    uvicorn.run(
        "app:app",
        host="0.0.0.0",
        port=port,
        workers=1,
        backlog=2048,
        timeout_keep_alive=30,
        server_header=False,
    )

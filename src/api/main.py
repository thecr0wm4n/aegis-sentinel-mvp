"""
main.py — AEGIS Sentinel FastAPI bridge.

Exposes the Python business logic (PrecedentMemory, evaluate_sandbox,
LangGraph, CalibrationRecalculator, dashboard_log) as a clean JSON API
consumed by the Next.js frontend on port 3000.

Run:
    cd aegis-sentinel-mvp
    .venv/Scripts/uvicorn src.api.main:app --reload --port 8000
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# ── Path bootstrap ────────────────────────────────────────────────────────────
_ROOT = Path(__file__).resolve().parent.parent.parent   # aegis-sentinel-mvp/
_SRC  = _ROOT / "src"
for _p in [str(_SRC), str(_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from dotenv import load_dotenv
load_dotenv(_ROOT / ".env")

# ── Proxy sanitization (same as Streamlit app) ────────────────────────────────
_bad_ipv6 = re.compile(r'^[0-9a-fA-F:]+:[0-9a-fA-F]*(/\d+)?$')
for _var in ("NO_PROXY", "no_proxy"):
    _val = os.environ.get(_var, "")
    if _val:
        _clean = ",".join(e for e in _val.split(",") if not _bad_ipv6.match(e.strip()))
        if _clean != _val:
            os.environ[_var] = _clean

# ── Routers ───────────────────────────────────────────────────────────────────
from api.routers import workspace, sandbox, resolution, dashboard, pipeline  # noqa: E402

app = FastAPI(
    title="AEGIS Sentinel API",
    description="FastAPI bridge between the Next.js UI and the Python AEGIS pipeline",
    version="1.0.0",
)

# Allow Next.js dev server and production build to call the API
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(workspace.router,   prefix="/api/workspace",   tags=["workspace"])
app.include_router(sandbox.router,     prefix="/api/sandbox",     tags=["sandbox"])
app.include_router(resolution.router,  prefix="/api/resolution",  tags=["resolution"])
app.include_router(dashboard.router,   prefix="/api/dashboard",   tags=["dashboard"])
app.include_router(pipeline.router,    prefix="/api/pipeline",    tags=["pipeline"])


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "service": "aegis-sentinel-api"}

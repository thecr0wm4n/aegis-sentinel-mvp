"""
sandbox.py — ETL simulation sandbox endpoint.
"""
from __future__ import annotations
import sys
from pathlib import Path

from fastapi import APIRouter
from api.models import SimulateRequest, SimulateResponse

_ROOT = Path(__file__).resolve().parents[3]
_SRC  = _ROOT / "src"
for _p in [str(_SRC), str(_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from gatekeeper import evaluate_sandbox  # noqa: E402

router = APIRouter()


@router.post("/simulate", response_model=SimulateResponse)
def simulate(req: SimulateRequest) -> SimulateResponse:
    """
    Run the proposed execution_logic through the same restricted Python sandbox
    as Stage A and return the computed result vs. the expected value.
    """
    result = evaluate_sandbox(req.execution_logic, req.legacy_row, req.column_flagged)
    return SimulateResponse(
        success=bool(result.get("success", False)),
        value=result.get("value"),
        error=result.get("error"),
    )

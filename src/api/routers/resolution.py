"""
resolution.py — Confirm / override / conflict-check endpoints.
All heavy ML imports (PrecedentMemory, sentence-transformers, faiss) are
deferred inside functions so they don't block server startup.
"""
from __future__ import annotations
import os
import sys
from pathlib import Path

from fastapi import APIRouter
from api.models import (
    ConfirmRequest, OverrideRequest, ResolutionResponse,
    ConflictCheckRequest, ConflictCheckResponse,
)

_ROOT = Path(__file__).resolve().parents[3]
_SRC  = _ROOT / "src"
for _p in [str(_SRC), str(_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

_ENV_FILE = _ROOT / ".env"

router = APIRouter()

# ── Lazy singletons ────────────────────────────────────────────────────────────
_memory = None

def _get_memory():
    global _memory
    if _memory is None:
        from memory.precedent_store import PrecedentMemory
        _memory = PrecedentMemory()
    return _memory


def _recalibrate_lambda() -> float | None:
    """Recompute lambda from human reviews and persist to .env."""
    from stage_b.dashboard_log import load_reviewed_history
    from stage_b.trust_gate import CalibrationRecalculator

    history = load_reviewed_history()
    if len(history) < 20:
        return None
    new_lambda = CalibrationRecalculator().recompute_lambda(history)
    rounded = round(new_lambda, 4)
    os.environ["STAGE_B_LAMBDA_THRESHOLD"] = str(rounded)
    try:
        from dotenv import set_key
        set_key(str(_ENV_FILE), "STAGE_B_LAMBDA_THRESHOLD", f"{rounded:.4f}")
    except Exception:
        pass
    return rounded


@router.post("/check-conflict", response_model=ConflictCheckResponse)
def check_conflict(req: ConflictCheckRequest) -> ConflictCheckResponse:
    """Semantic conflict check against precedent store."""
    mem = _get_memory()
    result = mem.check_for_conflict(
        proposed_correction=req.proposed_correction,
        execution_logic=req.execution_logic,
    )
    return ConflictCheckResponse(
        has_conflict=bool(result.get("has_conflict", False)),
        conflict_reason=result.get("conflict_reason", ""),
    )


@router.post("/confirm", response_model=ResolutionResponse)
def confirm(req: ConfirmRequest) -> ResolutionResponse:
    """Confirm AI verdict, save precedent, resume graph, recalibrate lambda."""
    from memory.precedent_store import PrecedentRecord
    from stage_b.dashboard_log import update_human_agreement
    from stage_b.graph import _GraphResources
    from api.routers.workspace import _mark_resolved
    import logging
    _log = logging.getLogger(__name__)

    mem = _get_memory()
    record = PrecedentRecord(
        packet_id=req.packet_id,
        reviewer_name=req.reviewer_name,
        execution_logic="",
        human_correction_note=(
            f"AI verdict CONFIRMED. Reviewer {req.reviewer_name} agreed with Stage B Judge analysis."
        ),
    )
    mem.save_precedent(record)

    # Always record human agreement — source of truth for lambda recalibration.
    try:
        update_human_agreement(req.packet_id, agreed=True)
        _log.info("[Resolution] human_agreement_flag=1 written for %s (confirm)", req.packet_id)
    except Exception as ua_err:
        _log.error("[Resolution] update_human_agreement failed for %s: %s", req.packet_id, ua_err)

    # Mark the packet as resolved so it leaves the Causal Workspace queue immediately.
    _mark_resolved(req.packet_id, agreed=True)

    try:
        config = {"configurable": {"thread_id": req.packet_id}}
        with _GraphResources() as res:
            res.graph.update_state(config, {
                "reviewer_name":       req.reviewer_name,
                "human_override_note": "",
            })
            res.graph.invoke(None, config)
    except Exception as exc:
        _log.warning("[Resolution] graph.invoke failed for %s (non-fatal): %s", req.packet_id, exc)

    new_lambda = _recalibrate_lambda()
    return ResolutionResponse(
        success=True,
        message=f"Verdict confirmed by {req.reviewer_name}.",
        new_lambda=new_lambda,
    )


@router.post("/override", response_model=ResolutionResponse)
def override(req: OverrideRequest) -> ResolutionResponse:
    """Save override correction, resume graph, recalibrate lambda."""
    from memory.precedent_store import PrecedentRecord
    from stage_b.dashboard_log import update_human_agreement
    from stage_b.graph import _GraphResources
    from api.routers.workspace import _mark_resolved
    import logging
    _log = logging.getLogger(__name__)

    mem = _get_memory()
    record = PrecedentRecord(
        packet_id=req.packet_id,
        reviewer_name=req.reviewer_name,
        execution_logic=req.execution_logic,
        human_correction_note=req.correction_text,
    )
    mem.save_precedent(record)

    # Always record human disagreement — source of truth for lambda recalibration.
    try:
        update_human_agreement(req.packet_id, agreed=False)
        _log.info("[Resolution] human_agreement_flag=0 written for %s (override)", req.packet_id)
    except Exception as ua_err:
        _log.error("[Resolution] update_human_agreement failed for %s: %s", req.packet_id, ua_err)

    # Mark the packet as resolved so it leaves the Causal Workspace queue immediately.
    _mark_resolved(req.packet_id, agreed=False)

    try:
        config = {"configurable": {"thread_id": req.packet_id}}
        with _GraphResources() as res:
            res.graph.update_state(config, {
                "reviewer_name":       req.reviewer_name,
                "human_override_note": req.correction_text,
            })
            res.graph.invoke(None, config)
    except Exception as exc:
        _log.warning("[Resolution] graph.invoke failed for %s (non-fatal): %s", req.packet_id, exc)

    new_lambda = _recalibrate_lambda()
    return ResolutionResponse(
        success=True,
        message=f"Override saved by {req.reviewer_name}.",
        new_lambda=new_lambda,
    )

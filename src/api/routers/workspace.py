"""
workspace.py — Review queue and packet detail endpoints.
Heavy imports (LangGraph, SQLite checkpointer) are deferred inside functions
so FastAPI starts instantly without loading the full ML stack.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

_ROOT = Path(__file__).resolve().parents[3]
_SRC  = _ROOT / "src"
for _p in [str(_SRC), str(_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from api.models import (  # noqa: E402
    PacketDetailResponse, QueueItem, QueueResponse,
    VerdictOut, EvidencePacketOut,
)

router = APIRouter()

_DATA         = _ROOT / "data"
_REVIEW_QUEUE = _DATA / "full_review_queue.json"
_ESCALATION_Q = _DATA / "escalation_queue.json"
_LEGACY_CSV   = _DATA / "legacy_db2_source.csv"


def _mark_resolved(packet_id: str, agreed: bool) -> None:
    """Mark a packet as resolved in full_review_queue.json so it leaves the workspace queue."""
    if not _REVIEW_QUEUE.exists():
        return
    try:
        records = json.loads(_REVIEW_QUEUE.read_text(encoding="utf-8"))
        changed = False
        for rec in records:
            if rec.get("packet_id") == packet_id and not rec.get("_resolved"):
                rec["_resolved"] = True
                rec["_human_agreed"] = agreed
                changed = True
        if changed:
            _REVIEW_QUEUE.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _load_review_queue() -> list[dict]:
    """Load review queue: combines full_review_queue.json and active SQLite checkpointer records."""
    records_by_id: dict[str, dict] = {}

    # 1. Base: load all review queue items from JSON (preserves all historical and Streamlit reviews)
    # Only include packets NOT yet resolved by a human reviewer.
    resolved_ids: set[str] = set()
    if _REVIEW_QUEUE.exists():
        try:
            with open(_REVIEW_QUEUE, "r", encoding="utf-8") as f:
                items = json.load(f)
                if isinstance(items, list):
                    for item in items:
                        pid = item.get("packet_id")
                        if not pid:
                            continue
                        if item.get("_resolved", False):
                            resolved_ids.add(pid)  # track resolved so SQLite overlay won't re-add
                        else:
                            records_by_id[pid] = item
        except Exception:
            pass

    # 2. Overlay: load any active / paused LangGraph SQLite checkpointer threads.
    # Skip thread IDs that have already been resolved via the JSON record.
    try:
        import sqlite3
        from stage_b.graph import _DB_PATH, _GraphResources

        if _DB_PATH.exists():
            conn = sqlite3.connect(str(_DB_PATH), check_same_thread=False)
            cur  = conn.cursor()
            cur.execute("SELECT DISTINCT thread_id FROM checkpoints")
            thread_ids = [r[0] for r in cur.fetchall() if r[0]]
            conn.close()

            with _GraphResources() as res:
                for tid in thread_ids:
                    if tid in resolved_ids:
                        continue  # already resolved — never re-add to queue
                    try:
                        config = {"configurable": {"thread_id": tid}}
                        snap   = res.graph.get_state(config)
                        if snap and snap.values and snap.values.get("final_outcome"):
                            records_by_id[tid] = _state_to_record(snap.values)
                    except Exception:
                        continue
    except Exception:
        pass

    # Sort packets naturally by packet_id (e.g. PKT-000001, PKT-000002...)
    return sorted(records_by_id.values(), key=lambda r: r.get("packet_id", ""))


def _state_to_record(state: dict) -> dict:
    return {
        "packet_id":             state.get("packet_id", ""),
        "reflection_outcome":    state.get("final_outcome", "UNKNOWN"),
        "trusted":               state.get("trusted", False),
        "lambda_threshold":      state.get("lambda_threshold", 0.75),
        "calibrated_confidence": state.get("calibrated_confidence") or {"final_calibrated_confidence": 0.0},
        "hypothesis":            state.get("hypothesis") or {},
        "verification_qa":       state.get("answered_qa") or [],
        "consistency_samples":   state.get("consistency_samples") or [],
        "cross_check_results":   state.get("cross_check_results") or [],
        "processing_notes":      state.get("processing_notes") or [],
        "_evidence_packet":      state.get("evidence_packet") or {},
        "pdj_debate":            state.get("pdj_debate"),
    }


def _load_escalation_index() -> dict[str, dict]:
    if not _ESCALATION_Q.exists():
        return {}
    with open(_ESCALATION_Q, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {r["packet_id"]: r for r in data}


def _load_legacy_lookup() -> dict[str, dict]:
    if not _LEGACY_CSV.exists():
        return {}
    import pandas as pd
    df = pd.read_csv(_LEGACY_CSV)
    if "account_id" in df.columns:
        return {str(row["account_id"]): row.to_dict() for _, row in df.iterrows()}
    return {}


@router.get("/queue", response_model=QueueResponse)
def get_queue() -> QueueResponse:
    """Return all packets currently awaiting human review."""
    records = _load_review_queue()
    items = [
        QueueItem(
            packet_id=r["packet_id"],
            reflection_outcome=r.get("reflection_outcome", "UNKNOWN"),
            trusted=bool(r.get("trusted", False)),
            confidence=float(
                (r.get("calibrated_confidence") or {}).get("final_calibrated_confidence", 0)
            ),
        )
        for r in records
    ]
    return QueueResponse(items=items, total=len(items))


@router.get("/{packet_id}", response_model=PacketDetailResponse)
def get_packet(packet_id: str) -> PacketDetailResponse:
    """Return full verdict + evidence packet + legacy row for a single packet."""
    records    = _load_review_queue()
    esc_index  = _load_escalation_index()
    legacy_lut = _load_legacy_lookup()

    verdict_raw = next((r for r in records if r["packet_id"] == packet_id), None)
    if verdict_raw is None:
        raise HTTPException(status_code=404, detail=f"Packet {packet_id!r} not in review queue")

    packet_raw = esc_index.get(packet_id, {})
    if not packet_raw:
        packet_raw = verdict_raw.get("_evidence_packet", {})

    anomaly = packet_raw.get("anomaly", {})
    acct_id = str(anomaly.get("account_id", ""))
    legacy_row = legacy_lut.get(acct_id)

    try:
        verdict = VerdictOut(**{k: v for k, v in verdict_raw.items() if not k.startswith("_")})
    except Exception:
        verdict = VerdictOut(packet_id=packet_id, reflection_outcome="UNKNOWN")

    try:
        packet = EvidencePacketOut(**packet_raw) if packet_raw else EvidencePacketOut(packet_id=packet_id)
    except Exception:
        packet = EvidencePacketOut(packet_id=packet_id)

    return PacketDetailResponse(verdict=verdict, packet=packet, legacy_row=legacy_row)

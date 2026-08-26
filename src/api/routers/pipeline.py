"""
pipeline.py — Pipeline Lab endpoints with Server-Sent Events log streaming.

Stages 1-5 (deterministic): SSE stream via /generate
Stage B (AI Judge):          SSE stream via /run-stage-b
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

_ROOT = Path(__file__).resolve().parents[3]
_SRC  = _ROOT / "src"
for _p in [str(_SRC), str(_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

router = APIRouter()

_DATA    = _ROOT / "data"
_VENV_PY = _ROOT / ".venv" / "Scripts" / "python.exe"
_PYTHON  = str(_VENV_PY) if _VENV_PY.exists() else sys.executable
_SCRIPTS = {
    "generate":   str(_SRC / "generate_data.py"),
    "etl":        str(_SRC / "flawed_etl_pipeline.py"),
    "reconciler": str(_SRC / "reconciler.py"),
    "localizer":  str(_SRC / "localizer.py"),
    "gatekeeper": str(_SRC / "gatekeeper.py"),
}

_QUEUE_PATHS = {
    "escalation": _DATA / "escalation_queue.json",
    "fast_track":  _DATA / "fast_track_queue.json",
    "manual":      _DATA / "manual_investigation_queue.json",
    "review":      _DATA / "full_review_queue.json",
}

# Maps UI bug IDs → ETL CLI flags (mirrors Streamlit's _BUG_FLAGS dict)
_BUG_FLAGS: dict[str, str] = {
    "vip_balance":            "--vip-bug",
    "fee_2024":               "--fee-bug",
    "blank_status":           "--blank-bug",
    "fee_double_vip":         "--fee-double-vip",
    "tier_case_fold":         "--tier-case-fold",
    "date_day_shift":         "--date-day-shift",
    "balance_precision_drop": "--balance-precision-drop",
    "customer_name_munge":    "--customer-name-munge",
}


class GenerateRequest(BaseModel):
    n_accounts: int = 500
    seed: int = 42
    bugs: list[str] = []


class StageBRequest(BaseModel):
    limit: int = 20
    done_pids: list[str] = []
    force_fresh: bool = True


def _count_queue(path: Path) -> int:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return len(data) if isinstance(data, list) else 0
    except Exception:
        return 0


def _queue_stats() -> dict:
    return {k: _count_queue(v) for k, v in _QUEUE_PATHS.items()}


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _clear_thread_checkpoints(thread_ids: list[str] | None = None) -> None:
    """Clear cached SQLite checkpoints so LangGraph runs fresh LLM evaluations."""
    db_path = _DATA / "aegis_checkpoints.db"
    if not db_path.exists():
        return
    try:
        conn = sqlite3.connect(str(db_path), timeout=10)
        cur = conn.cursor()
        if thread_ids:
            cur.executemany("DELETE FROM checkpoints WHERE thread_id = ?", [(tid,) for tid in thread_ids])
            cur.executemany("DELETE FROM writes WHERE thread_id = ?", [(tid,) for tid in thread_ids])
        else:
            cur.execute("DELETE FROM checkpoints")
            cur.execute("DELETE FROM writes")
        conn.commit()
        conn.close()
    except Exception:
        pass


async def _stream_stages(n_accounts: int, seed: int, bugs: list[str]) -> AsyncIterator[str]:
    """Stream SSE events as each pipeline stage (1-5) completes."""
    etl_args = [_PYTHON, _SCRIPTS["etl"]]
    for bug_id in bugs:
        flag = _BUG_FLAGS.get(bug_id)
        if flag:
            etl_args.append(flag)

    stages = [
        ("generate",   [_PYTHON, _SCRIPTS["generate"], "--n", str(n_accounts), "--seed", str(seed)]),
        ("etl",        etl_args),
        ("reconciler", [_PYTHON, _SCRIPTS["reconciler"]]),
        ("localizer",  [_PYTHON, _SCRIPTS["localizer"]]),
        ("gatekeeper", [_PYTHON, _SCRIPTS["gatekeeper"]]),
    ]

    for stage_name, cmd in stages:
        yield _sse("stage_start", {"stage": stage_name, "ts": _ts()})
        t0 = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(_ROOT),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            )
            stdout, _ = await proc.communicate()
            elapsed = round(time.monotonic() - t0, 1)
            lines = (stdout or b"").decode(errors="replace").splitlines()
            if proc.returncode == 0:
                yield _sse("stage_done", {
                    "stage": stage_name, "duration_s": elapsed,
                    "log": lines[-5:],
                })
            else:
                yield _sse("stage_error", {
                    "stage": stage_name, "duration_s": elapsed,
                    "log": lines[-10:],
                })
                yield _sse("pipeline_failed", {"stage": stage_name})
                return
        except Exception as e:
            yield _sse("stage_error", {"stage": stage_name, "error": str(e)})
            yield _sse("pipeline_failed", {"stage": stage_name})
            return

    # Clear old checkpoints for the fresh scenario queue
    _clear_thread_checkpoints()

    qs = _queue_stats()
    yield _sse("pipeline_complete", {"queue_stats": qs, "ts": _ts()})


def _append_to_full_review_queue(state: dict, raw_packet: dict) -> None:
    """Save/update packet record in full_review_queue.json so it reflects in Causal Workspace."""
    q_path = _QUEUE_PATHS["review"]
    records = []
    if q_path.exists():
        try:
            records = json.loads(q_path.read_text(encoding="utf-8"))
        except Exception:
            records = []

    rec = {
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
        "_evidence_packet":      raw_packet,
        "pdj_debate":            state.get("pdj_debate"),
    }
    idx = next((i for i, r in enumerate(records) if r.get("packet_id") == rec["packet_id"]), None)
    if idx is not None:
        records[idx] = rec
    else:
        records.append(rec)
    try:
        q_path.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _process_single_packet(raw: dict, force_fresh: bool = True) -> dict:
    """Synchronous worker that invokes the LangGraph AI Judge on a single packet."""
    from stage_b.graph import _GraphResources, make_initial_state

    pid = raw.get("packet_id", "PKT-UNKNOWN")
    t0  = time.monotonic()

    if force_fresh:
        _clear_thread_checkpoints([pid])

    initial_state = make_initial_state(raw)
    initial_state["elapsed_s"] = 0.0
    config = {"configurable": {"thread_id": pid}}

    with _GraphResources() as res:
        graph = res.graph

        existing      = graph.get_state(config)
        existing_next = tuple(existing.next) if (existing and existing.next) else ()
        is_complete   = (existing and existing.values and existing.values.get("final_outcome") and not existing_next)
        is_at_hitl    = (existing_next == ("node_save_memory",))
        is_mid_run    = (existing and existing.values and existing_next and not is_at_hitl)

        if not force_fresh and is_complete:
            state   = existing.values
            elapsed = state.get("elapsed_s") or 0.0
        elif not force_fresh and is_at_hitl:
            state   = existing.values
            elapsed = state.get("elapsed_s") or 0.0
        elif is_mid_run:
            graph.invoke(None, config)
            elapsed = time.monotonic() - t0
            graph.update_state(config, {"elapsed_s": elapsed})
            state = graph.get_state(config).values
        else:
            graph.invoke(initial_state, config)
            elapsed = time.monotonic() - t0
            graph.update_state(config, {"elapsed_s": elapsed})
            state = graph.get_state(config).values

        final_outcome = state.get("final_outcome", "UNKNOWN")
        trusted       = state.get("trusted", False)
        conf          = (state.get("calibrated_confidence") or {}).get("final_calibrated_confidence", 0.0)
        lambda_thr    = state.get("lambda_threshold", 0.0)
        cc            = state.get("cross_check_results") or []
        tiers_list    = ["1"] + [str(c.get("tier", "?")) for c in cc]
        tiers_str     = f"Tier {','.join(sorted(set(tiers_list)))}"

        snapshot  = graph.get_state(config)
        is_paused = bool(snapshot.next)

        # Update full_review_queue.json so Causal Workspace sees this newly processed packet
        _append_to_full_review_queue(state, raw)

        return {
            "packet_id":       pid,
            "outcome":         "AWAITING REVIEW" if is_paused else (final_outcome or "UNKNOWN"),
            "confidence":      round(conf, 3),
            "trusted":         trusted and not is_paused,
            "lambda_applied":  round(lambda_thr, 2),
            "tiers_used":      tiers_str,
            "processing_time": round(elapsed, 1),
        }


async def _stream_stage_b(limit: int, done_pids: list[str] = [], force_fresh: bool = True) -> AsyncIterator[str]:
    """
    Run Stage B AI Judge via LangGraph, skipping packets already processed in this session.
    """
    q_path = _QUEUE_PATHS["escalation"]
    if not q_path.exists() or _count_queue(q_path) == 0:
        yield _sse("stage_b_error", {"error": "Escalation queue is empty — run preparation first."})
        return

    all_raw: list[dict] = json.loads(q_path.read_text(encoding="utf-8"))
    done_set = set(done_pids)
    pending = [raw for raw in all_raw if raw.get("packet_id") not in done_set][:limit]

    if not pending:
        yield _sse("stage_b_error", {"error": "All packets in escalation queue have already been processed in this session."})
        return

    yield _sse("stage_b_start", {"total": len(pending), "ts": _ts()})

    for i, raw in enumerate(pending):
        pid = raw.get("packet_id", f"PKT-{len(done_set) + i + 1:06d}")
        yield _sse("packet_start", {"index": i, "total": len(pending), "packet_id": pid, "ts": _ts()})

        try:
            row = await asyncio.to_thread(_process_single_packet, raw, force_fresh)
            yield _sse("packet_done", {"index": i, "total": len(pending), "row": row})
        except Exception as exc:
            err_row = {
                "packet_id":       pid,
                "outcome":         "ERROR",
                "confidence":      0.0,
                "trusted":         False,
                "lambda_applied":  0.0,
                "tiers_used":      "-",
                "processing_time": 0.0,
                "error":           str(exc),
            }
            yield _sse("packet_done", {"index": i, "total": len(pending), "row": err_row, "error": str(exc)})

    yield _sse("stage_b_complete", {"ts": _ts()})


@router.post("/generate")
async def run_generate(req: GenerateRequest) -> StreamingResponse:
    """Stream SSE events as stages 1-5 run sequentially."""
    async def event_stream() -> AsyncIterator[bytes]:
        async for chunk in _stream_stages(req.n_accounts, req.seed, req.bugs):
            yield chunk.encode()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/run-stage-b")
async def run_stage_b(req: StageBRequest) -> StreamingResponse:
    """Stream SSE events as Stage B AI Judge processes pending packets one-by-one with live LLM calls."""
    async def event_stream() -> AsyncIterator[bytes]:
        async for chunk in _stream_stage_b(req.limit, req.done_pids, req.force_fresh):
            yield chunk.encode()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/inject-test-packets")
def inject_test_packets() -> dict:
    """Prepend AMB-000001…AMB-000004 to the escalation queue for Tier 3 testing."""
    amb_path   = _ROOT / "data" / "ambiguous_test_packets.json"
    queue_path = _QUEUE_PATHS["escalation"]

    if not amb_path.exists():
        return {"success": False, "count": 0, "error": "ambiguous_test_packets.json not found"}

    try:
        amb      = json.loads(amb_path.read_text(encoding="utf-8-sig"))
        existing = json.loads(queue_path.read_text(encoding="utf-8")) if queue_path.exists() else []
        existing = [p for p in existing if not p.get("packet_id", "").startswith("AMB-")]
        combined = amb + existing
        queue_path.write_text(json.dumps(combined, indent=2, ensure_ascii=False), encoding="utf-8")

        # Clear any checkpoints for the AMB packets so they evaluate freshly
        amb_pids = [p["packet_id"] for p in amb]
        _clear_thread_checkpoints(amb_pids)

        return {"success": True, "count": len(amb)}
    except Exception as e:
        return {"success": False, "count": 0, "error": str(e)}


@router.post("/reset-stage-b")
def reset_stage_b() -> dict:
    """Remove all AMB packets from the escalation queue and clear checkpoints to allow a fresh run."""
    queue_path = _QUEUE_PATHS["escalation"]
    if not queue_path.exists():
        return {"success": True, "message": "Queue already empty"}
    try:
        existing = json.loads(queue_path.read_text(encoding="utf-8"))
        remaining = [p for p in existing if not p.get("packet_id", "").startswith("AMB-")]
        queue_path.write_text(json.dumps(remaining, indent=2, ensure_ascii=False), encoding="utf-8")
        _clear_thread_checkpoints()
        return {"success": True, "message": f"Reset done. {len(remaining)} packets remain."}
    except Exception as e:
        return {"success": False, "message": str(e)}


@router.get("/queue-stats")
def queue_stats() -> dict:
    return _queue_stats()


@router.get("/results")
def pipeline_results() -> dict:
    log_path = _DATA / "accuracy_log.csv"
    if not log_path.exists():
        return {"rows": [], "total": 0}
    import pandas as pd
    try:
        df   = pd.read_csv(log_path)
        rows = df.tail(100).to_dict(orient="records")
        return {"rows": rows, "total": len(df)}
    except Exception:
        return {"rows": [], "total": 0}

"""
0_Pipeline_Lab.py
==================
AEGIS Sentinel — Pipeline Test Harness

Interactive Streamlit page that wraps the full validation pipeline
(synthetic data generation -> flawed ETL -> reconciliation -> causal
localization -> gatekeeper -> Stage B AI Judge) for controlled
end-to-end testing and accuracy-log accumulation.

Design:
  - Stages 1-5 (fast, deterministic) are launched as subprocesses so
    each script's own path constants resolve correctly with zero import
    friction or module-level state conflicts.
  - Stage B (slow, LLM-bound) runs in-process to enable per-packet
    progress rendering and live results table updates.
  - Clean-replace semantics: each "Generate & Prepare" run overwrites
    all intermediate queue files so scenarios are isolated and traceable.
  - The human review queue (full_review_queue.json) and accuracy log
    (accuracy_log.csv) are ALWAYS appended, never replaced, so that
    human decisions accumulate for lambda calibration.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

# ── Path bootstrap ──────────────────────────────────────────────────────────
_PAGE_DIR = Path(__file__).parent          # src/ui/pages/
_SRC_DIR  = _PAGE_DIR.parent.parent        # src/
_ROOT     = _SRC_DIR.parent                # aegis-sentinel-mvp/

if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

# Stage B imports (LangGraph graph replaces direct judge.evaluate() call)
from stage_b.graph    import _GraphResources, make_initial_state    # noqa: E402
from stage_b.schemas  import EvidencePacket, ReflectionOutcome      # noqa: E402

# ── Page config ─────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Pipeline Lab — AEGIS Sentinel",
    page_icon="🔬",
    layout="wide",
)

# ── CSS ─────────────────────────────────────────────────────────────────────
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500&display=swap');
html, body, [class*="css"] { font-family: 'Inter', system-ui, sans-serif !important; }

.stApp { background: #0B1120; color: #E2E8F0; }

section[data-testid="stSidebar"] { background: #0F1929; }

/* Stage pipeline nodes */
.stage-node {
    border: 1.5px solid rgba(100,116,139,0.25);
    border-radius: 12px;
    padding: 14px 10px;
    background: rgba(15,25,41,0.7);
    text-align: center;
    margin: 4px 2px;
    transition: all 0.3s ease;
}
.stage-done  { border-color: #10B981 !important; background: rgba(16,185,129,0.07) !important; }
.stage-ready { border-color: #06B6D4 !important; background: rgba(6,182,212,0.07) !important; }
.stage-wait  { opacity: 0.45; }

.stage-icon  { font-size: 1.4rem; }
.stage-label { font-size: 11px; font-weight: 600; color: #CBD5E1; margin-top: 6px; line-height: 1.4; }

/* Bug chip */
.bug-on  { display:inline-block; background:rgba(244,63,94,.12); border:1px solid rgba(244,63,94,.35);
           border-radius:20px; padding:2px 10px; color:#F43F5E; font-size:11px; font-weight:700; margin:2px; }
.bug-off { display:inline-block; background:rgba(100,116,139,.1); border:1px solid rgba(100,116,139,.2);
           border-radius:20px; padding:2px 10px; color:#475569; font-size:11px; font-weight:600; margin:2px;
           text-decoration:line-through; }

/* Section header */
.section-hdr {
    font-size: 13px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase;
    color: #06B6D4; margin: 0 0 12px;
}

div[data-testid="metric-container"] {
    background: rgba(15,25,41,0.75);
    border: 1px solid rgba(6,182,212,0.15);
    border-radius: 10px;
    padding: 12px 16px;
}
div[data-testid="stExpander"] { background: rgba(15,25,41,0.6); border-radius: 10px; }
</style>
""", unsafe_allow_html=True)


# ── Constants ────────────────────────────────────────────────────────────────
_SCRIPTS: dict[str, Path] = {
    "generate":   _SRC_DIR / "generate_data.py",
    "etl":        _SRC_DIR / "flawed_etl_pipeline.py",
    "reconciler": _SRC_DIR / "reconciler.py",
    "localizer":  _SRC_DIR / "localizer.py",
    "gatekeeper": _SRC_DIR / "gatekeeper.py",
}
_DATA = _ROOT / "data"
_QUEUE_PATHS: dict[str, Path] = {
    "escalation": _DATA / "escalation_queue.json",
    "fast_track":  _DATA / "fast_track_queue.json",
    "manual":      _DATA / "manual_investigation_queue.json",
    "review":      _DATA / "full_review_queue.json",
}
_CHECKPOINT_PATH = _DATA / "stage_b_checkpoint.json"


# ── Session state ────────────────────────────────────────────────────────────
def _init_state() -> None:
    defaults: dict = {
        "lab_prepared":        False,
        "lab_stage_b_done":    False,
        "lab_log":             [],
        "lab_stage_b_results": [],
        "lab_scenario_id":     None,
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v

    # On fresh page load (empty results), rebuild the table from the
    # LangGraph SQLite checkpointer so results survive page reloads.
    if not st.session_state.lab_stage_b_results:
        restored = _restore_results_from_checkpointer()
        if restored:
            st.session_state.lab_stage_b_results = restored
            st.session_state.lab_stage_b_done    = True   # enables "Run More" button
            st.session_state.lab_prepared        = True   # marks prep as done


# ── Helpers ──────────────────────────────────────────────────────────────────
def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _log(msg: str) -> None:
    st.session_state.lab_log.append(f"[{_ts()}] {msg}")


def _count_queue(path: Path) -> int:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return len(data) if isinstance(data, list) else 0
    except Exception:
        return 0


def _restore_results_from_checkpointer() -> list[dict]:
    """
    Rebuild the Pipeline Lab results table from the LangGraph SQLite checkpointer.

    Called once on page load when session state is empty.  Reads every thread
    that was ever processed and converts its final state into the same row
    format used by _run_stage_b().

    Returns the list of row dicts (may be empty if nothing has been processed yet).
    """
    from stage_b.graph import _GraphResources, _DB_PATH  # local import avoids circular
    import sqlite3 as _sqlite3

    if not _DB_PATH.exists():
        return []

    # Fast: grab only thread_ids from SQLite rather than scanning the queue
    try:
        _conn = _sqlite3.connect(str(_DB_PATH), check_same_thread=False)
        _cur  = _conn.cursor()
        _cur.execute("SELECT DISTINCT thread_id FROM checkpoints ORDER BY thread_id")
        thread_ids = [r[0] for r in _cur.fetchall() if r[0]]
        _conn.close()
    except Exception:
        return []

    if not thread_ids:
        return []

    rows: list[dict] = []
    try:
        with _GraphResources() as res:
            for tid in thread_ids:
                try:
                    config = {"configurable": {"thread_id": tid}}
                    snap   = res.graph.get_state(config)
                    if not snap or not snap.values:
                        continue
                    state = snap.values

                    final_outcome = state.get("final_outcome")
                    if not final_outcome:
                        continue  # never reached trust gate -- skip incomplete

                    conf       = (state.get("calibrated_confidence") or {}).get(
                        "final_calibrated_confidence", 0.0
                    )
                    trusted    = state.get("trusted", False)
                    lambda_thr = state.get("lambda_threshold", 0.0)
                    cc         = state.get("cross_check_results") or []
                    elapsed    = state.get("elapsed_s") or 0.0
                    tiers_list = ["1"] + [str(c.get("tier", "?")) for c in cc]
                    tiers_str  = f"Tier {','.join(sorted(set(tiers_list)))}"

                    # Determine display outcome
                    if snap.next == ("node_save_memory",):
                        # HITL interrupt fired -- genuinely awaiting human review
                        outcome_emoji = "\U0001f550"   # 🕐
                        outcome_label = f"{outcome_emoji} AWAITING REVIEW"
                    elif snap.next:  # paused at any other node = mid-processing error
                        outcome_emoji = "\u26d4"       # ⛔
                        outcome_label = f"{outcome_emoji} INTERRUPTED"
                    else:
                        # Graph completed normally
                        outcome_emoji = {
                            "CONFIRMED":         "\u2705",   # ✅
                            "AMBIGUOUS":         "\U0001f7e1",  # 🟡
                            "RESOLUTION_FAILED": "\u274c",   # ❌
                        }.get(final_outcome, "\u2753")       # ❓
                        outcome_label = f"{outcome_emoji} {final_outcome}"

                    rows.append({
                        "Packet ID":      tid,
                        "Outcome":        outcome_label,
                        "Confidence":     f"{conf:.3f}" if conf else "-",
                        "Trusted":        "Yes" if trusted else "No",
                        "lambda Applied": f"{lambda_thr:.2f}" if lambda_thr else "-",
                        "Tiers Used":     tiers_str,
                        "Time (s)":       round(elapsed, 1),
                    })
                except Exception:
                    continue
    except Exception:
        return []

    return rows


def _inject_test_packets() -> int:
    """
    Prepend the hand-crafted ambiguous test packets (AMB-000001 … AMB-000004)
    to data/escalation_queue.json so they are processed first by Stage B.

    Safe to call multiple times: stale AMB packets are removed before re-injection.
    Returns the number of packets injected.
    """
    amb_path   = _ROOT / "data" / "ambiguous_test_packets.json"
    queue_path = _QUEUE_PATHS["escalation"]

    if not amb_path.exists():
        return 0

    try:
        amb = json.loads(amb_path.read_text(encoding="utf-8-sig"))
    except Exception:
        try:
            amb = json.loads(amb_path.read_text(encoding="utf-8"))
        except Exception:
            return 0

    existing: list = []
    if queue_path.exists():
        try:
            existing = json.loads(queue_path.read_text(encoding="utf-8"))
        except Exception:
            existing = []

    # Remove any previously injected AMB packets to avoid duplicates
    existing = [p for p in existing if not p.get("packet_id", "").startswith("AMB-")]

    # Prepend so they are processed first
    combined = amb + existing
    queue_path.write_text(
        json.dumps(combined, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return len(amb)


def _queue_stats() -> dict[str, int]:
    return {k: _count_queue(v) for k, v in _QUEUE_PATHS.items()}


def _run_script(args: list[str], label: str) -> bool:
    """
    Run a pipeline script as a subprocess from the project root.
    Captures combined stdout/stderr and appends lines to the session log.
    Returns True on success.
    """
    import os as _os
    child_env = {**_os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    result = subprocess.run(
        [sys.executable] + args,
        capture_output=True,
        text=True,
        cwd=str(_ROOT),
        encoding="utf-8",
        errors="replace",
        env=child_env,
    )
    combined = result.stdout or ""
    if result.stderr and result.stderr.strip():
        combined += "\n" + result.stderr

    ok = result.returncode == 0
    badge = "✅" if ok else "❌"
    _log(f"{badge} {label} (exit={result.returncode})")
    for line in combined.strip().splitlines():
        stripped = line.strip()
        if stripped:
            _log(f"   {stripped}")
    return ok


# ── Preparation runner ───────────────────────────────────────────────────────
def _run_preparation(n_accounts: int, seed: int, bugs: dict[str, bool]) -> None:
    """Execute stages 1–5 (all deterministic, fast) via subprocess."""
    sid = f"n{n_accounts}_seed{seed}_{datetime.now().strftime('%H%M%S')}"
    st.session_state.lab_scenario_id = sid
    _log(f"═══ Scenario {sid} ═══")

    enabled = [k for k, v in bugs.items() if v]
    disabled = [k for k, v in bugs.items() if not v]
    _log(f"Bugs ON : {[k for k,v in bugs.items() if v] or ['none']}")
    _log(f"Bugs OFF: {[k for k,v in bugs.items() if not v] or ['none']}")

    # 1. Generate synthetic data
    _log("── Stage 1: Generating synthetic data ──")
    ok = _run_script(
        [str(_SCRIPTS["generate"]), "--n", str(n_accounts), "--seed", str(seed)],
        "Data Generator",
    )
    if not ok:
        st.error("Data generation failed — check the execution log.")
        return

    # 2. Flawed ETL
    _log("── Stage 2: Running flawed ETL pipeline ──")
    etl_args = [str(_SCRIPTS["etl"])]
    _BUG_FLAGS: dict[str, str] = {
        "vip_balance":           "--vip-bug",
        "fee_2024":              "--fee-bug",
        "blank_status":          "--blank-bug",
        "fee_double_vip":        "--fee-double-vip",
        "tier_case_fold":        "--tier-case-fold",
        "date_day_shift":        "--date-day-shift",
        "balance_precision_drop": "--balance-precision-drop",
        "customer_name_munge":   "--customer-name-munge",
    }
    for key, cli_flag in _BUG_FLAGS.items():
        if bugs.get(key, False):
            etl_args.append(cli_flag)
    ok = _run_script(etl_args, "Flawed ETL Pipeline")
    if not ok:
        st.error("ETL pipeline failed — check the execution log.")
        return

    # 3. Reconciler
    _log("── Stage 3: Reconciler (discrepancy detection) ──")
    ok = _run_script([str(_SCRIPTS["reconciler"])], "Reconciler")
    if not ok:
        st.error("Reconciler failed — check the execution log.")
        return

    # 4. Causal Localizer
    _log("── Stage 4: Causal Localizer (reverse BFS tracing) ──")
    ok = _run_script([str(_SCRIPTS["localizer"])], "Causal Localizer")
    if not ok:
        st.error("Causal Localizer failed — check the execution log.")
        return

    # 5. Stage A Gatekeeper
    _log("── Stage 5: Stage A Gatekeeper (sandbox + routing) ──")
    ok = _run_script([str(_SCRIPTS["gatekeeper"])], "Stage A Gatekeeper")
    if not ok:
        st.error("Gatekeeper failed — check the execution log.")
        return

    st.session_state.lab_prepared = True
    stats = _queue_stats()
    _log("═══ Preparation complete ═══")
    _log(f"   → Stage B (escalation) : {stats['escalation']} packets")
    _log(f"   → Fast Track (auto)    : {stats['fast_track']} packets")
    _log(f"   → Manual investigation : {stats['manual']} packets")


# ── Stage B runner ───────────────────────────────────────────────────────────
def _run_stage_b(
    limit: int,
    progress_ph,
    results_ph,
    status_ph,
) -> None:
    """
    Run Stage B AI Judge in-process via LangGraph for per-packet live progress.

    Each packet runs as a separate graph thread (thread_id = packet_id).
    Completed packets (CONFIRMED) write to accuracy_log immediately.
    Interrupted packets (AMBIGUOUS / RESOLUTION_FAILED) appear as
    AWAITING_REVIEW and are handled by the Causal Workspace review tab.
    """
    q_path = _QUEUE_PATHS["escalation"]

    if not q_path.exists() or _count_queue(q_path) == 0:
        st.warning("Escalation queue is empty — run preparation first.")
        return

    all_raw: list[dict] = json.loads(q_path.read_text(encoding="utf-8"))

    # If ALL previous results were errors or interruptions, clear them to restart fresh
    if st.session_state.lab_stage_b_results and all(
        ("ERROR" in r.get("Outcome", "") or "INTERRUPTED" in r.get("Outcome", ""))
        for r in st.session_state.lab_stage_b_results
    ):
        st.session_state.lab_stage_b_results = []

    # Skip already-displayed packets (from earlier runs in this session)
    done_pids = {r.get("Packet ID") for r in st.session_state.lab_stage_b_results}
    pending   = [raw for raw in all_raw if raw.get("packet_id") not in done_pids][:limit]
    already_done = len(done_pids)

    if not pending:
        st.info("No new packets to process. Re-run preparation to generate a fresh queue.")
        return

    _log(f"--- Stage B (LangGraph): processing {len(pending)} packets (already done {already_done}) ---")

    judge_err_count = 0
    new_results: list[dict] = list(st.session_state.lab_stage_b_results)

    with _GraphResources() as res:
        graph = res.graph
        for i, raw in enumerate(pending):
            pid = raw.get("packet_id", f"PKT-{already_done + i:06d}")
            status_ph.info(f"⚙️  Processing **{pid}** ({i + 1} / {len(pending)})…")

            t0 = time.perf_counter()
            try:
                # Build fresh state for this packet
                initial_state = make_initial_state(raw)
                initial_state["elapsed_s"] = 0.0  # will be updated after
                config = {"configurable": {"thread_id": pid}}

                # ── Checkpoint state detection (3-way) ───────────────────────────────
                # existing.next tells us exactly where the graph is paused:
                #   ()                      → fully complete (auto-saved CONFIRMED)
                #   ('node_save_memory',)   → HITL interrupt fired, awaiting review
                #   anything else           → crashed/interrupted mid-run, must resume
                existing      = graph.get_state(config)
                existing_next = tuple(existing.next) if (existing and existing.next) else ()

                is_complete  = (existing and existing.values
                                and existing.values.get("final_outcome")
                                and not existing_next)
                is_at_hitl   = (existing_next == ("node_save_memory",))
                is_mid_run   = (existing and existing.values and existing_next
                                and not is_at_hitl)

                if is_complete:
                    # Already fully processed — read from checkpoint (0 extra AI calls)
                    state   = existing.values
                    elapsed = state.get("elapsed_s") or 0.0
                    _log(f"   {pid} -> loaded from checkpoint (complete)")

                elif is_at_hitl:
                    # Already waiting at the HITL interrupt — read from checkpoint
                    state   = existing.values
                    elapsed = state.get("elapsed_s") or 0.0
                    _log(f"   {pid} -> already at HITL interrupt (awaiting review)")

                elif is_mid_run:
                    # Paused mid-run (e.g. node_tier3 after a previous crash) — resume
                    _log(f"   {pid} -> resuming from checkpoint (next={existing_next})")
                    graph.invoke(None, config)   # resume; None = continue from saved state
                    elapsed = time.perf_counter() - t0
                    graph.update_state(config, {"elapsed_s": elapsed})
                    state = graph.get_state(config).values

                else:
                    # No checkpoint yet — fresh run
                    _log(f"   {pid} -> fresh run")
                    graph.invoke(initial_state, config)
                    elapsed = time.perf_counter() - t0
                    graph.update_state(config, {"elapsed_s": elapsed})
                    state = graph.get_state(config).values

                # Determine outcome from state
                final_outcome = state.get("final_outcome")
                trusted       = state.get("trusted", False)
                conf          = (
                    state.get("calibrated_confidence") or {}
                ).get("final_calibrated_confidence", 0.0)
                lambda_thr    = state.get("lambda_threshold", 0.0)
                cc            = state.get("cross_check_results") or []

                # Check if graph is paused (awaiting human review)
                snapshot    = graph.get_state(config)
                is_paused   = bool(snapshot.next)  # non-empty means interrupted

                if is_paused:
                    # Packet hit the interrupt — needs human review in Causal Workspace
                    outcome_emoji = "🕐"
                    outcome_label = "AWAITING REVIEW"
                    tiers_list    = ["1"] + [str(c.get("tier")) for c in cc]
                    tiers_str     = f"Tier {','.join(sorted(set(tiers_list)))}"
                    new_results.append({
                        "Packet ID":  pid,
                        "Outcome":    f"{outcome_emoji} {outcome_label}",
                        "Confidence": f"{conf:.3f}" if conf else "-",
                        "Trusted":    "No",
                        "lambda Applied": f"{lambda_thr:.2f}" if lambda_thr else "-",
                        "Tiers Used": tiers_str,
                        "Time (s)":   round(elapsed, 1),
                    })
                    _log(f"   {pid} -> AWAITING_REVIEW | conf={conf:.3f} | paused before node_save_memory")
                else:
                    # Packet completed normally (CONFIRMED, auto-saved)
                    outcome_emoji = {
                        "CONFIRMED":        "✅",
                        "AMBIGUOUS":        "🟡",
                        "RESOLUTION_FAILED": "❌",
                    }.get(final_outcome or "", "❓")
                    tiers_list = ["1"] + [str(c.get("tier")) for c in cc]
                    tiers_str  = f"Tier {','.join(sorted(set(tiers_list)))}"
                    new_results.append({
                        "Packet ID":  pid,
                        "Outcome":    f"{outcome_emoji} {final_outcome}",
                        "Confidence": f"{conf:.3f}",
                        "Trusted":    "Yes" if trusted else "No",
                        "lambda Applied": f"{lambda_thr:.2f}",
                        "Tiers Used": tiers_str,
                        "Time (s)":   round(elapsed, 1),
                    })
                    _log(f"   {pid} -> {final_outcome} | conf={conf:.3f} | trusted={trusted}")

            except Exception as exc:
                import traceback as _tb
                elapsed = time.perf_counter() - t0
                tb_str  = _tb.format_exc()
                _log(f"   ERROR on {pid}: {type(exc).__name__}: {exc}")
                for line in tb_str.splitlines():
                    _log(f"      {line}")
                judge_err_count += 1
                new_results.append({
                    "Packet ID":  pid,
                    "Outcome":    "⛔ ERROR",
                    "Confidence": "-",
                    "Trusted":    "No",
                    "lambda Applied": "-",
                    "Tiers Used": "-",
                    "Time (s)":   round(elapsed, 1),
                })

            # Live UI updates
            pct = (i + 1) / len(pending)
            progress_ph.progress(pct, text=f"Processing {i + 1} of {len(pending)} packets")
            results_ph.dataframe(pd.DataFrame(new_results), use_container_width=True, hide_index=True)
            st.session_state.lab_stage_b_results = new_results

    status_ph.empty()
    st.session_state.lab_stage_b_done = True

    confirmed = sum(1 for r in new_results if "CONFIRMED" in r["Outcome"])
    awaiting  = sum(1 for r in new_results if "AWAITING REVIEW" in r["Outcome"])
    errors    = sum(
        1
        for r in new_results
        if "ERROR" in r["Outcome"] or "INTERRUPTED" in r["Outcome"]
    )
    _log("--- Stage B (LangGraph) complete ---")
    _log(
        f"   CONFIRMED={confirmed} | AWAITING_REVIEW={awaiting} |"
        f" ERROR/INTERRUPTED={errors}"
    )
    _log("   Interrupted packets available for review in Causal Workspace.")
    _log("   Confirmed packets written to accuracy_log.csv via node_auto_save.")


# ── Main layout ──────────────────────────────────────────────────────────────
def main() -> None:
    _init_state()

    # ── Header ────────────────────────────────────────────────────────────
    st.markdown(
        "<span style='font-size:10px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;"
        "color:#06B6D4;background:rgba(6,182,212,.1);border:1px solid rgba(6,182,212,.25);"
        "border-radius:20px;padding:3px 12px;'>🔬 Pipeline Test Harness</span>",
        unsafe_allow_html=True,
    )
    st.markdown(
        "<h1 style='font-size:2rem;font-weight:800;margin:8px 0 2px;'>AEGIS Pipeline Lab</h1>"
        "<p style='color:#64748B;margin:0 0 8px;font-size:14px;'>"
        "Generate synthetic data → inject bugs → run the full validation pipeline → accumulate human reviews</p>",
        unsafe_allow_html=True,
    )

    if st.session_state.lab_scenario_id:
        st.caption(f"🏷️ Active scenario: `{st.session_state.lab_scenario_id}`")

    st.divider()

    # ═══════════════════════════════════════════════════════════════════════
    # STEP 1 — Scenario Configuration
    # ═══════════════════════════════════════════════════════════════════════
    step1_label = "⚙️  Step 1 — Configure & Generate Scenario"
    if st.session_state.lab_prepared:
        step1_label += "  ✅"

    with st.expander(step1_label, expanded=not st.session_state.lab_prepared):
        mode = st.radio(
            "Data source",
            ["🔬 Generate synthetic data", "📂 Skip generation — use existing files in data/"],
            horizontal=True,
            label_visibility="collapsed",
        )

        if "Generate" in mode:
            col_n, col_s = st.columns([3, 1])
            with col_n:
                n_accounts = st.slider(
                    "Number of accounts",
                    min_value=100, max_value=10_000, value=500, step=100,
                    help="More accounts = more anomalies per run. 500 is fast (~30s); 5000 is thorough (~2 min).",
                )
            with col_s:
                seed = st.number_input("Seed", value=42, min_value=0, max_value=99_999, step=1,
                                       help="Fixing the seed makes this scenario fully reproducible.")

            # ── Bug Groups ───────────────────────────────────────────────
            st.markdown("**Inject ETL Bugs** — grouped by expected gatekeeper routing outcome:")

            # Group 1: Stage B
            st.markdown(
                "<div style='font-size:11px;font-weight:700;color:#F59E0B;letter-spacing:.06em;'"
                "text-transform:uppercase;margin:10px 0 4px;'>🟠 Routes to Stage B (AI Judge required)</div>",
                unsafe_allow_html=True,
            )
            b1, b2, b3, b4 = st.columns(4)
            with b1:
                bug_vip = st.checkbox(
                    "VIP Balance ×10",
                    value=True,
                    help="Node 1 · transform_types — VIP CURR_BAL divided by 10 instead of 100 → 10× inflated balance. HIGH sensitivity.",
                )
                st.caption("Node 1 · balance · HIGH")
            with b2:
                bug_fee = st.checkbox(
                    "Fee $15 for 2024",
                    value=True,
                    help="Node 2 · apply_monthly_fees — 2024 accounts charged $15 instead of $12. HIGH sensitivity.",
                )
                st.caption("Node 2 · balance · HIGH")
            with b3:
                bug_blank = st.checkbox(
                    "Blank Status → Active",
                    value=True,
                    help="Node 3 · map_status_flags — blank ACCT_STAT_CD maps to True instead of False. ROUTE_TO_STAGE_B tripwire.",
                )
                st.caption("Node 3 · is_active · tripwire")
            with b4:
                bug_double_fee = st.checkbox(
                    "VIP Double Fee ($24)",
                    value=False,
                    help="Node 2 · apply_monthly_fees — VIP accounts charged $24 instead of $12. HIGH sensitivity.",
                )
                st.caption("Node 2 · balance · HIGH")

            b5, b6, _, __ = st.columns(4)
            with b5:
                bug_date = st.checkbox(
                    "Date Day +1 Shift",
                    value=False,
                    help="Node 1 · transform_types — creation_date shifted forward by 1 day. Sandbox confirms transform_types → STAGE_B via HIGH.",
                )
                st.caption("Node 1 · creation_date · HIGH")
            with b6:
                bug_precision = st.checkbox(
                    "Balance Cents Dropped",
                    value=False,
                    help="Node 4 · enrich_account_tier — balance truncated to whole dollars (e.g. 1234.56 → 1234.00). Sandbox confirms transform_types → STAGE_B via HIGH.",
                )
                st.caption("Node 4 · balance · HIGH")

            st.markdown(
                "<div style='font-size:11px;font-weight:700;color:#10B981;letter-spacing:.06em;'"
                "text-transform:uppercase;margin:10px 0 4px;'>🟢 Routes to Fast Track (auto-resolved)</div>",
                unsafe_allow_html=True,
            )
            ft1, ft2, ft3, ft4 = st.columns(4)
            with ft1:
                bug_tier = st.checkbox(
                    "Tier Label Lowercase",
                    value=False,
                    help="Node 4 · enrich_account_tier — account_tier output in lowercase (vip/standard/basic). "
                         "Declared logic (str.upper()) confirms this node as single culprit. LOW sensitivity → FAST_TRACK.",
                )
                st.caption("Node 4 · account_tier · LOW")

            st.markdown(
                "<div style='font-size:11px;font-weight:700;color:#F43F5E;letter-spacing:.06em;'"
                "text-transform:uppercase;margin:10px 0 4px;'>🔴 Routes to Manual Investigation</div>",
                unsafe_allow_html=True,
            )
            mi1, mi2, mi3, mi4 = st.columns(4)
            with mi1:
                bug_name = st.checkbox(
                    "Customer Name Truncated",
                    value=False,
                    help="Node 4 · enrich_account_tier — customer_name truncated to 8 chars. "
                         "customer_name is NOT declared in any manifest node's target_fields → "
                         "suspect_trace=[] → reproduced_by=[] → MANUAL INVESTIGATION.",
                )
                st.caption("Undeclared field · no manifest node")

            active_bugs = {
                "vip_balance":           bug_vip,
                "fee_2024":              bug_fee,
                "blank_status":          bug_blank,
                "fee_double_vip":        bug_double_fee,
                "date_day_shift":        bug_date,
                "balance_precision_drop": bug_precision,
                "tier_case_fold":        bug_tier,
                "customer_name_munge":   bug_name,
            }
            total_active = sum(active_bugs.values())
            stage_b_count  = sum([bug_vip, bug_fee, bug_blank, bug_double_fee, bug_date, bug_precision])
            fast_count     = sum([bug_tier])
            manual_count   = sum([bug_name])
            st.caption(
                f"**{total_active}/8 bugs active** — "
                f"🟠 {stage_b_count} Stage B · "
                f"🟢 {fast_count} Fast Track · "
                f"🔴 {manual_count} Manual"
            )

            st.markdown("")
            if st.button(
                "▶  Generate & Prepare Full Pipeline",
                type="primary",
                use_container_width=True,
                help="Runs: data generator → flawed ETL → reconciler → localizer → gatekeeper (~20–120 s)",
            ):
                st.session_state.lab_prepared        = False
                st.session_state.lab_stage_b_done    = False
                st.session_state.lab_stage_b_results = []
                st.session_state.lab_log             = []

                with st.spinner("Running pipeline stages 1–5…"):
                    _run_preparation(
                        n_accounts=n_accounts,
                        seed=seed,
                        bugs=active_bugs,
                    )
                st.rerun()

        else:  # use existing files
            st.info(
                "Pipeline Lab will use whatever files already exist in `data/`. "
                "Ensure `data/escalation_queue.json` is populated before running Stage B.",
                icon="📂",
            )
            if st.button("✅ Mark preparation as complete", type="secondary"):
                st.session_state.lab_prepared     = True
                st.session_state.lab_scenario_id  = "existing_data"
                st.session_state.lab_stage_b_done = False
                st.session_state.lab_stage_b_results = []
                _log("Using existing data files — generation skipped.")
                st.rerun()

    # ═══════════════════════════════════════════════════════════════════════
    # Pipeline status strip
    # ═══════════════════════════════════════════════════════════════════════
    st.markdown("#### Pipeline Status")

    # Metric cards
    stats = _queue_stats()
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("→ Stage B (escalation)",     stats["escalation"],
              help="Tripwires or ambiguity detected — sent to AI Judge")
    m2.metric("Fast Track (auto-resolved)", stats["fast_track"],
              help="Math-confirmed, no tripwires — no AI needed")
    m3.metric("Manual Investigation",       stats["manual"],
              help="Zero causal nodes reproduced the anomaly")
    m4.metric("In Review Queue",            stats["review"],
              help="Stage B verdicts awaiting human confirmation")

    # Stage flow nodes
    prep_done  = st.session_state.lab_prepared
    stage_b_done = st.session_state.lab_stage_b_done

    stage_defs = [
        ("📊", "Data\nGenerator"),
        ("🔴", "Flawed\nETL"),
        ("🔍", "Reconciler"),
        ("🕸️", "Causal\nLocalizer"),
        ("⚙️", "Gatekeeper"),
        ("🤖", "Stage B\nAI Judge"),
    ]
    cols = st.columns(len(stage_defs))
    for idx, (col, (icon, label)) in enumerate(zip(cols, stage_defs)):
        is_last = idx == len(stage_defs) - 1
        if is_last:
            done = stage_b_done
            ready = prep_done and not stage_b_done
        else:
            done = prep_done
            ready = False

        css_class = "stage-done" if done else ("stage-ready" if ready else "stage-wait")
        status_icon = "✅" if done else ("🔵" if ready else "⏳")
        col.markdown(
            f"<div class='stage-node {css_class}'>"
            f"<div class='stage-icon'>{icon}</div>"
            f"<div class='stage-label' style='white-space:pre-line'>{label}</div>"
            f"<div style='font-size:16px;margin-top:6px'>{status_icon}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )

    st.divider()

    # ═══════════════════════════════════════════════════════════════════════
    # STEP 2 — Stage B Runner
    # ═══════════════════════════════════════════════════════════════════════
    st.markdown("#### 🤖 Step 2 — Stage B: AI Judge")

    if not prep_done:
        st.info("Complete Step 1 first to populate the escalation queue.", icon="🔒")
    else:
        esc_count = stats["escalation"]
        already_done = len(st.session_state.lab_stage_b_results)
        remaining    = max(0, esc_count - already_done)

        if esc_count == 0:
            st.warning(
                "The escalation queue is empty — all anomalies were either fast-tracked "
                "or sent to manual investigation. Try enabling more bug types in Step 1.",
                icon="⚠️",
            )
        elif remaining == 0:
            st.success(
                f"All {esc_count} packets in this scenario have been processed.",
                icon="✅",
            )
        else:
            max_limit = min(remaining, 200)
            lc, rc = st.columns([4, 1])
            with lc:
                limit = st.slider(
                    "Packets to process in this run",
                    min_value=1,
                    max_value=max_limit,
                    value=min(20, max_limit),
                    help=f"{remaining} unprocessed packets remaining in escalation queue.",
                )
            with rc:
                st.metric("Remaining", remaining)

            st.caption(
                f"**Estimated time:** {limit * 2}–{limit * 4} min "
                f"(~2–3 min per packet, single LLM call per step). "
                "Results appear packet-by-packet in real time."
            )

            col_run, col_retry, col_inject, col_reset = st.columns([3, 2, 2, 2])
            with col_run:
                if st.button(
                    "▶  Run Stage B AI Judge",
                    type="primary",
                    disabled=stage_b_done and remaining == 0,
                    use_container_width=True,
                ):
                    st.session_state.lab_stage_b_done = False
                    progress_ph = st.progress(0, text="Starting Stage B…")
                    results_ph  = st.empty()
                    status_ph   = st.empty()
                    _run_stage_b(limit, progress_ph, results_ph, status_ph)
                    progress_ph.empty()
                    st.rerun()
            with col_retry:
                def _needs_retry(r: dict) -> bool:
                    o = r.get("Outcome", "")
                    return "ERROR" in o or "INTERRUPTED" in o

                has_errors = any(_needs_retry(r) for r in st.session_state.lab_stage_b_results)
                if st.button(
                    "🔄 Retry Errors Only",
                    use_container_width=True,
                    disabled=not has_errors,
                    help="Re-run Stage B for packets that errored or were interrupted mid-processing.",
                ):
                    error_count = sum(1 for r in st.session_state.lab_stage_b_results if _needs_retry(r))
                    st.session_state.lab_stage_b_results = [
                        r for r in st.session_state.lab_stage_b_results if not _needs_retry(r)
                    ]
                    st.session_state.lab_stage_b_done = False
                    progress_ph = st.progress(0, text="Retrying failed packets…")
                    results_ph  = st.empty()
                    status_ph   = st.empty()
                    _run_stage_b(error_count, progress_ph, results_ph, status_ph)
                    progress_ph.empty()
                    st.rerun()
            with col_inject:
                if st.button(
                    "🧪 Inject Tier 3 Test Packets",
                    use_container_width=True,
                    help=(
                        "Prepend AMB-000001 … AMB-000004 (hand-crafted ambiguous packets) "
                        "to the escalation queue to test Tier 2/3 escalation. "
                        "Then set the slider to 4 and click Run Stage B."
                    ),
                ):
                    n = _inject_test_packets()
                    if n:
                        st.success(
                            f"✅ {n} ambiguous test packets injected at the top of the "
                            "escalation queue. Set slider to {n} and click ▶ Run Stage B."
                        )
                        _log(f"Injected {n} AMB test packets at top of escalation queue.")
                        st.rerun()
                    else:
                        st.error(
                            "data/ambiguous_test_packets.json not found. "
                            "Run the pipeline at least once to generate it."
                        )
            with col_reset:
                if st.button(
                    "🗑️ Reset Session",
                    use_container_width=True,
                    help="Clear session results table and restart Stage B from packet 1 of the queue.",
                ):
                    st.session_state.lab_stage_b_results = []
                    st.session_state.lab_stage_b_done    = False
                    st.rerun()

        # ── Results table (persisted in session state) ─────────────────
        if st.session_state.lab_stage_b_results:
            results = st.session_state.lab_stage_b_results
            r_confirmed = sum(1 for r in results if "CONFIRMED" in r.get("Outcome", ""))
            r_awaiting  = sum(1 for r in results if "AWAITING REVIEW" in r.get("Outcome", ""))
            r_errors    = sum(
                1 for r in results
                if "ERROR" in r.get("Outcome", "") or "INTERRUPTED" in r.get("Outcome", "")
            )

            st.markdown("##### Results This Session")
            ra, rb, rc_ = st.columns(3)
            ra.metric("CONFIRMED",           r_confirmed)
            rb.metric("AWAITING REVIEW",     r_awaiting)
            rc_.metric("ERROR / INTERRUPTED", r_errors)

            st.dataframe(
                pd.DataFrame(results),
                use_container_width=True,
                hide_index=True,
            )

            if stage_b_done:
                st.success(
                    f"✅ Stage B complete. {len(results)} verdict(s) written to "
                    "`data/full_review_queue.json` and `data/accuracy_log.csv`.",
                )
                st.info(
                    "Switch to the **Causal Workspace** (main app page in the sidebar) "
                    "to review verdicts, run What-If simulations, and submit human decisions.",
                    icon="🖥️",
                )

                bc1, bc2 = st.columns(2)
                with bc1:
                    if remaining > 0 and st.button("▶  Run More Packets", type="secondary"):
                        st.session_state.lab_stage_b_done = False
                        st.rerun()
                with bc2:
                    if st.button("🔄 New Scenario (reset Stage B)", type="secondary"):
                        st.session_state.lab_stage_b_done    = False
                        st.session_state.lab_stage_b_results = []
                        st.rerun()

    st.divider()

    # ═══════════════════════════════════════════════════════════════════════
    # Execution Log
    # ═══════════════════════════════════════════════════════════════════════
    log = st.session_state.lab_log
    log_label = f"📋 Execution Log  ({len(log)} lines)"
    with st.expander(log_label, expanded=bool(log)):
        if log:
            st.code("\n".join(log), language="log")
            if st.button("🗑️  Clear Log", type="secondary", key="clear_log"):
                st.session_state.lab_log = []
                st.rerun()
        else:
            st.caption("No activity yet. Run Step 1 to begin.")


if __name__ == "__main__":
    main()

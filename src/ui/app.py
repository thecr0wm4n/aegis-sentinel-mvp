"""
app.py
======
AEGIS Sentinel — Phase 6: Human-in-the-Loop Causal Workspace

A Streamlit application for data engineers to review AI-escalated
anomalies from Stage B, simulate code fixes in an isolated sandbox,
detect precedent conflicts, and commit final decisions back into the
self-healing FAISS Precedent Memory.

Run:
    cd d:\\AEGIS-Sentinel\\aegis-sentinel-mvp
    .venv\\Scripts\\streamlit.exe run src/ui/app.py
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import streamlit as st

# ── Path bootstrap ──────────────────────────────────────────────────────────
_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC  = _ROOT / "src"
for p in [str(_SRC), str(_ROOT)]:
    if p not in sys.path:
        sys.path.insert(0, p)

from dotenv import load_dotenv
load_dotenv(_ROOT / ".env")

# ── Proxy Sanitization ───────────────────────────────────────────────────────
# httpx 0.28 (used by openai and huggingface_hub) cannot parse bare IPv6
# entries (e.g. '::1') in NO_PROXY. It crashes trying to parse them as URLs.
# We must sanitize this globally before any library instantiates an httpx.Client.
_bad_ipv6 = re.compile(r'^[0-9a-fA-F:]+:[0-9a-fA-F]*(/\d+)?$')
for _var in ("NO_PROXY", "no_proxy"):
    _val = os.environ.get(_var, "")
    if _val:
        _clean = ",".join(e for e in _val.split(",") if not _bad_ipv6.match(e.strip()))
        if _clean != _val:
            os.environ[_var] = _clean

# ── Local imports ────────────────────────────────────────────────────────────
from gatekeeper import evaluate_sandbox                        # noqa: E402
from memory.precedent_store import PrecedentMemory, PrecedentRecord  # noqa: E402
from stage_b.dashboard_log import update_human_agreement, load_reviewed_history  # noqa: E402
from stage_b.trust_gate import CalibrationRecalculator          # noqa: E402
from stage_b.graph import _GraphResources                       # noqa: E402

# ── Data paths ───────────────────────────────────────────────────────────────
_DATA           = _ROOT / "data"
_REVIEW_QUEUE   = _DATA / "full_review_queue.json"
_ESCALATION_Q   = _DATA / "escalation_queue.json"
_LEGACY_CSV     = _DATA / "legacy_db2_source.csv"

# ── Streamlit page config ────────────────────────────────────────────────────
st.set_page_config(
    page_title="AEGIS Sentinel — Causal Workspace",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Custom CSS — dark enterprise theme ───────────────────────────────────────
st.markdown("""
<style>
/* Base theme overrides */
[data-testid="stAppViewContainer"] { background: #0d1117; }
[data-testid="stSidebar"]          { background: #161b22; border-right: 1px solid #30363d; }
[data-testid="stHeader"]           { background: transparent; }

/* Cards */
.card {
    background: #161b22;
    border: 1px solid #30363d;
    border-radius: 10px;
    padding: 1.2rem 1.5rem;
    margin-bottom: 1rem;
}
.card-red   { border-left: 4px solid #f85149; }
.card-green { border-left: 4px solid #3fb950; }
.card-amber { border-left: 4px solid #d29922; }
.card-blue  { border-left: 4px solid #388bfd; }
.card-grey  { border-left: 4px solid #484f58; }

/* Monospace code blocks */
.code-block {
    background: #0d1117;
    border: 1px solid #30363d;
    border-radius: 6px;
    padding: 1rem;
    font-family: 'JetBrains Mono', 'Fira Code', monospace;
    font-size: 0.82rem;
    color: #79c0ff;
    white-space: pre-wrap;
    overflow-x: auto;
}

/* Verdict badges */
.badge-confirmed  { background:#1a4429; color:#3fb950; padding:3px 10px; border-radius:12px; font-size:0.78rem; font-weight:700; }
.badge-ambiguous  { background:#3d2f07; color:#d29922; padding:3px 10px; border-radius:12px; font-size:0.78rem; font-weight:700; }
.badge-failed     { background:#3d0d0d; color:#f85149; padding:3px 10px; border-radius:12px; font-size:0.78rem; font-weight:700; }

/* Confidence bar */
.conf-bar-wrap { background:#21262d; border-radius:8px; height:10px; margin-top:6px; }
.conf-bar      { height:10px; border-radius:8px; }

/* Q&A blocks */
.qa-question { color:#8b949e; font-size:0.82rem; margin-bottom:4px; }
.qa-answer   { color:#c9d1d9; font-size:0.85rem; margin-left:12px; }
.qa-source   { color:#58a6ff; font-size:0.75rem; font-style:italic; margin-left:12px; }

/* Sidebar item */
.sidebar-item {
    padding: 10px 12px;
    border-radius: 8px;
    margin-bottom: 6px;
    cursor: pointer;
    border: 1px solid #30363d;
    background: #0d1117;
    transition: background 0.2s;
}
.sidebar-item:hover { background: #1c2128; }
.sidebar-item-active { background: #1c2128; border-color: #388bfd; }
</style>
""", unsafe_allow_html=True)


# ===========================================================================
# Data loaders (cached)
# ===========================================================================

@st.cache_data(ttl=10)
def load_review_queue() -> list[dict]:
    """
    Load packets currently awaiting human review in the LangGraph checkpointer.

    Strategy:
    1. Query the SQLite checkpoints DB directly for all distinct thread_ids
       (fast — only scans the 10-100 processed packets, not the full 1726-item
       escalation queue).
    2. For each thread, call graph.get_state().  A packet is "awaiting review"
       only when snap.next == ('node_save_memory',) — meaning the HITL interrupt
       fired correctly and the graph is paused exactly at the save step.
    3. Packets paused at other nodes (e.g. node_tier3) hit an error mid-run;
       they need the Pipeline Lab "Retry Errors" button, not this workspace.

    Falls back to full_review_queue.json for backward compatibility.
    """
    from stage_b.graph import _DB_PATH  # noqa: E402 (local import avoids circular)
    import sqlite3

    if not _DB_PATH.exists():
        # DB not yet created — fall back to legacy JSON
        if _REVIEW_QUEUE.exists():
            with open(_REVIEW_QUEUE, "r", encoding="utf-8") as f:
                return json.load(f)
        return []

    # ── Step 1: fast thread_id lookup from SQLite ────────────────────────────
    try:
        conn = sqlite3.connect(str(_DB_PATH), check_same_thread=False)
        cur  = conn.cursor()
        cur.execute("SELECT DISTINCT thread_id FROM checkpoints")
        thread_ids = [r[0] for r in cur.fetchall() if r[0]]
        conn.close()
    except Exception:
        thread_ids = []

    if not thread_ids:
        return []

    # ── Step 2: check each thread for HITL pause at node_save_memory ─────────
    paused: list[dict] = []
    try:
        with _GraphResources() as res:
            for tid in thread_ids:
                try:
                    config = {"configurable": {"thread_id": tid}}
                    snap   = res.graph.get_state(config)
                    # Only include if the graph is paused exactly at the HITL
                    # interrupt point (node_save_memory), not mid-processing.
                    if snap and snap.next == ("node_save_memory",):
                        paused.append(_state_to_record(snap.values))
                except Exception:
                    continue
    except Exception:
        # Fallback: read legacy full_review_queue.json
        if _REVIEW_QUEUE.exists():
            with open(_REVIEW_QUEUE, "r", encoding="utf-8") as f:
                return json.load(f)

    return paused


def _state_to_record(state: dict) -> dict:
    """
    Convert a raw AegisState dict to the flat verdict-like dict that the
    Causal Workspace UI expects (same shape as the old full_review_queue.json).
    """
    return {
        "packet_id":           state.get("packet_id", ""),
        "reflection_outcome":  state.get("final_outcome", "UNKNOWN"),
        "trusted":             state.get("trusted", False),
        "lambda_threshold":    state.get("lambda_threshold", 0.75),
        "calibrated_confidence": state.get("calibrated_confidence") or {
            "final_calibrated_confidence": 0.0
        },
        "hypothesis":          state.get("hypothesis") or {},
        "verification_qa":     state.get("answered_qa") or [],
        "consistency_samples": state.get("consistency_samples") or [],
        "cross_check_results": state.get("cross_check_results") or [],
        "processing_notes":    state.get("processing_notes") or [],
        # Pass through the raw packet for the Overview / Sandbox tabs
        "_evidence_packet":    state.get("evidence_packet") or {},
    }


@st.cache_data(ttl=300)
def load_escalation_index() -> dict[str, dict]:
    """Index escalation queue by packet_id for O(1) lookup."""
    if not _ESCALATION_Q.exists():
        return {}
    with open(_ESCALATION_Q, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {r["packet_id"]: r for r in data}


@st.cache_data(ttl=300)
def load_legacy_lookup() -> dict[str, dict]:
    """Load legacy_db2_source.csv indexed by account_id."""
    if not _LEGACY_CSV.exists():
        return {}
    import pandas as pd
    df = pd.read_csv(_LEGACY_CSV)
    if "account_id" in df.columns:
        return {str(row["account_id"]): row.to_dict() for _, row in df.iterrows()}
    return {}


@st.cache_resource
def get_precedent_memory() -> PrecedentMemory:
    return PrecedentMemory()


# ===========================================================================
# Session state initialisation
# ===========================================================================

def _init_state():
    defaults = {
        "selected_packet_id": None,
        "sim_logic":          None,
        "sim_result":         None,
        "resolution_mode":    None,   # "confirm" | "override"
        "override_text":      "",
        "conflict_result":    None,
        "force_override":     False,
        "dismissed":          set(),  # packet_ids resolved this session
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


_init_state()


# ===========================================================================
# Helpers
# ===========================================================================

def _outcome_badge(outcome: str) -> str:
    cls = {
        "CONFIRMED": "badge-confirmed",
        "AMBIGUOUS": "badge-ambiguous",
        "RESOLUTION_FAILED": "badge-failed",
    }.get(outcome, "badge-grey")
    return f'<span class="{cls}">{outcome}</span>'


def _confidence_bar(value: float, colour: str = "#388bfd") -> str:
    pct = max(0, min(100, round(value * 100)))
    return (
        f'<div class="conf-bar-wrap">'
        f'<div class="conf-bar" style="width:{pct}%;background:{colour};"></div>'
        f'</div>'
    )


def _card(content: str, card_class: str = "card") -> None:
    st.markdown(f'<div class="{card_class}">{content}</div>', unsafe_allow_html=True)


def _save_review_queue(records: list[dict]) -> None:
    """Legacy helper kept for backward compatibility. No-op when using LangGraph."""
    # Under LangGraph the checkpointer is the source of truth;
    # we only write the JSON file if records are non-empty (fallback support).
    if records:
        with open(_REVIEW_QUEUE, "w", encoding="utf-8") as f:
            json.dump(records, f, indent=2, default=str)
    load_review_queue.clear()


# ────────────────────────────────────────────────────────────────────────
# λ Recalibration
# ────────────────────────────────────────────────────────────────────────

def _maybe_recalibrate_lambda() -> None:
    """
    After a human commits a review decision, attempt to recalibrate the lambda
    threshold using CalibrationRecalculator.

    Requires >= 20 human-reviewed rows in accuracy_log.csv to proceed.

    The new lambda is written to BOTH os.environ (so trust_gate.py picks it up
    immediately in the current server process) AND persisted to the .env file
    (so the dashboard slider reflects it and it survives server restarts).
    A Streamlit toast notification informs the reviewer of the result.
    """
    history = load_reviewed_history()
    n = len(history)
    if n < 20:
        st.toast(
            f"λ recalibration deferred — {n}/20 human reviews collected so far.",
            icon="📊",
        )
        return

    new_lambda = CalibrationRecalculator().recompute_lambda(history)
    rounded = round(new_lambda, 4)

    # 1. Update live process environment — trust_gate reads this dynamically now
    os.environ["STAGE_B_LAMBDA_THRESHOLD"] = str(rounded)

    # 2. Persist to .env file — dashboard slider and server restarts will reflect this
    try:
        from dotenv import set_key
        _env_file = Path(__file__).resolve().parents[2] / ".env"
        set_key(str(_env_file), "STAGE_B_LAMBDA_THRESHOLD", f"{rounded:.4f}")
        persisted = True
    except Exception:
        persisted = False

    persist_note = " (persisted to .env)" if persisted else " (in-memory only — .env write failed)"
    st.toast(
        f"λ recalibrated to {new_lambda:.3f} from {n} genuine human reviews{persist_note}.",
        icon="📊",
    )


# ===========================================================================
# Sidebar — anomaly selector
# ===========================================================================

def _render_sidebar(queue: list[dict]) -> str | None:
    with st.sidebar:
        st.markdown("## 🛡️ AEGIS Sentinel")
        st.markdown("**Causal Workspace** — Human Review")
        st.divider()

        pending = [r for r in queue if r["packet_id"] not in st.session_state.dismissed]

        if not pending:
            st.success("✅ Review queue is empty.")
            return None

        st.markdown(f"**{len(pending)} anomal{'y' if len(pending)==1 else 'ies'} pending review**")
        st.caption("Select an anomaly to begin investigation.")
        st.markdown("")

        # Deduplicate pending records by packet_id (keep latest entry)
        seen_pids = set()
        deduped_pending = []
        for r in reversed(pending):
            pid = r.get("packet_id")
            if pid and pid not in seen_pids:
                seen_pids.add(pid)
                deduped_pending.append(r)
        deduped_pending.reverse()

        for idx, record in enumerate(deduped_pending):
            pid     = record["packet_id"]
            outcome = record.get("reflection_outcome", "UNKNOWN")
            trusted = record.get("trusted", False)

            icon = {"CONFIRMED": "🟢", "AMBIGUOUS": "🟡", "RESOLUTION_FAILED": "🔴"}.get(outcome, "⚪")
            conf = record.get("calibrated_confidence", {}).get("final_calibrated_confidence", 0)

            active_cls = "sidebar-item-active" if st.session_state.selected_packet_id == pid else ""
            label = f"{icon} **{pid}**"
            sub   = f"Conf: {conf:.0%}  ·  {outcome}"

            if st.button(
                f"{icon}  {pid}   {conf:.0%}",
                key=f"sel_{pid}_{idx}",
                use_container_width=True,
                type="secondary",
            ):
                # Reset sim and resolution state on new selection
                st.session_state.selected_packet_id = pid
                st.session_state.sim_logic   = None
                st.session_state.sim_result  = None
                st.session_state.resolution_mode = None
                st.session_state.conflict_result = None
                st.session_state.force_override  = False
                st.rerun()

        st.divider()
        st.caption("Phase 6 · AEGIS Sentinel MVP")
        return st.session_state.selected_packet_id


# ===========================================================================
# Tab 1 — Overview
# ===========================================================================

def _tab_overview(verdict: dict, packet: dict) -> None:
    anomaly   = packet.get("anomaly", {})
    enrich    = packet.get("gatekeeper_enrichment", {})
    outcome   = verdict.get("reflection_outcome", "UNKNOWN")
    conf      = verdict.get("calibrated_confidence", {}).get("final_calibrated_confidence", 0)
    trusted   = verdict.get("trusted", False)
    lam       = verdict.get("lambda_threshold", 0.75)

    conf_colour = "#3fb950" if conf >= lam else ("#d29922" if conf >= 0.5 else "#f85149")

    col1, col2, col3, col4 = st.columns(4)
    with col1:
        st.metric("Packet ID",   verdict.get("packet_id", "—"))
    with col2:
        st.metric("Account ID",  anomaly.get("account_id", "—"))
    with col3:
        st.metric("Column",      anomaly.get("column_flagged", "—"))
    with col4:
        st.metric("AI Verdict",  outcome,
                  delta="Trusted ✓" if trusted else "Needs Review",
                  delta_color="normal" if trusted else "inverse")

    st.markdown("")

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("#### 📋 Anomaly Detail")
        _card(f"""
<b>Expected value</b>&nbsp; <code style='color:#3fb950'>{anomaly.get('expected_value')}</code>
&nbsp;&nbsp;&nbsp;→&nbsp;&nbsp;&nbsp;
<b>Actual value</b>&nbsp; <code style='color:#f85149'>{anomaly.get('actual_value')}</code>
<br/><br/>
<b>Gatekeeper reason:</b><br/>
<span style='color:#8b949e;font-size:0.85rem'>{packet.get('gatekeeper_reason','—')}</span>
""", "card card-red")

    with c2:
        st.markdown("#### 🔍 Governance Flags")
        trip_hit = enrich.get("tripwire_hit", False)
        prec     = enrich.get("precedent_found", False)
        ambig    = enrich.get("ambiguity_detected", False)
        _card(f"""
<b>Tripwire hit</b>&nbsp; {'<span style="color:#f85149">⚠ YES</span>' if trip_hit else '<span style="color:#3fb950">No</span>'}<br/>
<span style='color:#8b949e;font-size:0.82rem'>{enrich.get('tripwire_reason','—')}</span>
<br/><br/>
<b>Precedent found</b>&nbsp; {'<span style="color:#d29922">✓ YES</span>' if prec else 'No'}<br/>
<span style='color:#8b949e;font-size:0.82rem'>{enrich.get('precedent_text','None')[:120]}{'…' if len(enrich.get('precedent_text',''))>120 else ''}</span>
<br/><br/>
<b>Math ambiguity</b>&nbsp; {'<span style="color:#d29922">⚠ YES</span>' if ambig else 'No'}
""", "card card-amber" if trip_hit else "card card-grey")

    st.markdown("#### 🏗️ Stage A Suspect Trace")
    for i, node in enumerate(packet.get("suspect_trace", []), 1):
        meta = node.get("metadata", {})
        gov  = meta.get("governance_tags", {})
        biz  = meta.get("business_context", {})
        trip = meta.get("routing_tripwires", {})
        with st.expander(f"Node {i}: `{node['node_id']}`  ·  {biz.get('intent','')[:60]}", expanded=(i == 1)):
            nc1, nc2 = st.columns([2, 1])
            with nc1:
                st.markdown("**Execution logic (declared):**")
                st.code(node.get("execution_logic", ""), language="python")
            with nc2:
                st.markdown(f"**Owner team:** `{biz.get('owner_team','—')}`")
                st.markdown(f"**Sensitivity:** `{gov.get('data_sensitivity','—')}`")
                st.markdown(f"**Regulatory:** `{gov.get('regulatory_scope','—')}`")
                st.markdown(f"**On unrecognised:** `{trip.get('unrecognized_value_action','—')}`")


# ===========================================================================
# Tab 2 — AI Transcript
# ===========================================================================

def _tab_transcript(verdict: dict) -> None:
    hyp  = verdict.get("hypothesis", {})
    qa   = verdict.get("verification_qa", [])
    samp = verdict.get("consistency_samples", [])
    cal  = verdict.get("calibrated_confidence", {})
    cc   = verdict.get("cross_check_results", [])
    outcome = verdict.get("reflection_outcome", "UNKNOWN")
    conf    = cal.get("final_calibrated_confidence", 0)
    lam     = verdict.get("lambda_threshold", 0.75)

    # Step 1 — Hypothesis
    st.markdown("### Step 1 — Hypothesis Draft")
    _card(f"""
<b>Proposed cause:</b><br/>
<span style='color:#c9d1d9'>{hyp.get('proposed_cause','—')}</span>
<br/><br/>
<b>Cited nodes:</b> <code>{', '.join(hyp.get('cited_node_ids',[]))}</code>
&nbsp;&nbsp;
<b>Cited precedents:</b> <code>{', '.join(hyp.get('cited_precedent_ids',[])) or 'None'}</code>
<br/>
<b>Initial confidence:</b> {hyp.get('initial_confidence',0):.1%}
<br/><br/>
<b>Assumed business rule violated:</b><br/>
<span style='color:#8b949e;font-size:0.83rem'>{hyp.get('assumed_business_rule','—')}</span>
""", "card card-blue")

    # Step 2 & 3 — Blind Q&A
    st.markdown("### Steps 2 & 3 — Blind Verification Q&A")
    st.caption("Questions were generated without access to the hypothesis. Answers were given without access to the hypothesis.")
    for q in qa:
        domain_colour = {
            "business_logic": "#3fb950",
            "data_lineage":   "#79c0ff",
            "precedent":      "#d29922",
            "governance":     "#c084fc",
        }.get(q.get("domain", ""), "#8b949e")
        with st.expander(
            f"**{q.get('question_id','?')}** — {q.get('question','')[:80]}…",
            expanded=False,
        ):
            st.markdown(
                f"<span style='color:{domain_colour};font-size:0.75rem;font-weight:700'>"
                f"[{q.get('domain','').upper()}]</span>",
                unsafe_allow_html=True,
            )
            st.markdown(f"**Q:** {q.get('question','—')}")
            st.markdown(f"**A:** {q.get('answer','—')}")
            st.caption(f"Source: `{q.get('answer_source','—')}`")

    # Step 4 — Self-consistency or PDJ debate
    pdj = verdict.get("pdj_debate")  # None in legacy mode
    step4_label = "Step 4b — Prosecutor / Defender / Judge Debate" if pdj else "Step 4 — Self-Consistency Vote"
    st.markdown(f"### {step4_label}")
    sc1, sc2, sc3 = st.columns(3)
    cols = [sc1, sc2, sc3]
    _role_label = {0: "Prosecutor", 1: "Defender", 2: "Judge"} if pdj else {}
    for i, s in enumerate(samp):
        v = s.get("verdict", "UNKNOWN")
        c = s.get("confidence", 0)
        colour = {"CONFIRMED": "#3fb950", "AMBIGUOUS": "#d29922", "RESOLUTION_FAILED": "#f85149"}.get(v, "#8b949e")
        label = _role_label.get(i, f"Sample {s.get('sample_index', i)}")
        with cols[i % 3]:
            _card(f"""
<center>
<div style='font-size:0.75rem;color:#8b949e'>{label}</div>
<div style='font-size:1.3rem;font-weight:700;color:{colour}'>{v}</div>
<div style='font-size:1rem;color:#c9d1d9'>{c:.0%}</div>
{f"<div style='font-size:0.72rem;color:#8b949e;margin-top:4px'>{s.get('deviation_note','')}</div>" if s.get('deviation_note') else ''}
</center>
""", "card")

    # PDJ debate transcript (only in PDJ mode)
    if pdj:
        st.markdown("")
        _DEBATE_COLOURS = {
            "PROSECUTOR": ("#f85149", "🔴"),
            "DEFENDER":   ("#79c0ff", "🔵"),
            "JUDGE":      ("#d29922", "⚖️"),
        }
        for role_key, participant in [
            ("PROSECUTOR", pdj.get("prosecutor", {})),
            ("DEFENDER",   pdj.get("defender",   {})),
            ("JUDGE",      pdj.get("judge",       {})),
        ]:
            colour, icon = _DEBATE_COLOURS.get(role_key, ("#8b949e", "•"))
            v = participant.get("verdict", "")
            c = participant.get("confidence", 0)
            v_colour = {"CONFIRMED": "#3fb950", "AMBIGUOUS": "#d29922", "RESOLUTION_FAILED": "#f85149"}.get(v, "#8b949e")
            title = f"{icon} **{role_key.title()}** — <span style='color:{v_colour}'>{v}</span> ({c:.0%})"
            with st.expander(title, expanded=(role_key == "JUDGE")):
                st.markdown(participant.get("argument", "—"))
                pts = participant.get("key_points", [])
                if pts:
                    st.markdown("**Key points:**")
                    for pt in pts:
                        st.markdown(f"- {pt}")

    # Step 5 — Calibration
    st.markdown("### Step 5 — Calibrated Confidence")
    conf_colour = "#3fb950" if conf >= lam else ("#d29922" if conf >= 0.5 else "#f85149")
    mc1, mc2, mc3 = st.columns(3)
    with mc1:
        st.metric("Agreement Rate",     f"{cal.get('agreement_rate',0):.1%}")
    with mc2:
        adj = cal.get("critique_adjustment", 0)
        st.metric("Critique Adjustment", f"{'+' if adj>=0 else ''}{adj:.3f}")
    with mc3:
        st.metric("Final Calibrated",   f"{conf:.1%}")
    st.markdown(_confidence_bar(conf, conf_colour), unsafe_allow_html=True)
    st.caption(f"λ threshold: **{lam:.1%}**  ·  Verdict: **{outcome}**")
    if cal.get("justification"):
        with st.expander("Model's calibration justification"):
            st.markdown(cal["justification"])

    # Step 6 — Cross-checks
    if cc:
        st.markdown("### Step 6 — Cross-Tier Cross-Checks")
        for check in cc:
            agrees  = check.get("agrees", False)
            _card(f"""
<b>Tier {check.get('tier')} ({check.get('model_id','—')})</b>
&nbsp;&nbsp;→&nbsp;&nbsp;
<b style='color:{"#3fb950" if agrees else "#f85149"}'>{check.get('verdict','—')}
{'✓ agrees' if agrees else '✗ disagrees'}</b>
""", f"card {'card-green' if agrees else 'card-red'}")

    # Processing notes
    with st.expander("📋 Full Processing Audit Trail"):
        for note in verdict.get("processing_notes", []):
            st.markdown(f"- `{note}`")


# ===========================================================================
# Tab 3 — Causal Graph
# ===========================================================================

def _tab_graph(packet: dict) -> None:
    try:
        from streamlit_agraph import agraph, Node, Edge, Config
    except ImportError:
        st.warning("streamlit-agraph not installed. Run: pip install streamlit-agraph")
        return

    suspect_ids = {n.get("node_id") for n in packet.get("suspect_trace", [])}
    enrich      = packet.get("gatekeeper_enrichment", {})
    culprits    = set(enrich.get("reproduced_by_nodes", []))
    anomaly     = packet.get("anomaly", {})

    nodes: list[Node] = []
    edges: list[Edge] = []

    # Source node (legacy system)
    source_id = "SOURCE_LEGACY"
    nodes.append(Node(
        id=source_id, label="Legacy DB2\nSource",
        size=22, color="#388bfd", font={"color": "#ffffff", "size": 11},
        shape="database",
    ))

    # Transformation nodes
    for node in packet.get("suspect_trace", []):
        nid   = node["node_id"]
        is_suspect = nid in suspect_ids
        is_culprit = nid in culprits
        color = "#f85149" if is_culprit else ("#d29922" if is_suspect else "#388bfd")
        label = nid + ("\n⚠ SUSPECT" if is_suspect and not is_culprit else ("\n🔴 CULPRIT" if is_culprit else ""))
        nodes.append(Node(
            id=nid, label=label,
            size=20 if is_suspect else 16,
            color=color,
            font={"color": "#ffffff", "size": 10},
            shape="box",
        ))
        edges.append(Edge(source=source_id, target=nid, color="#484f58", width=1.5))

    # Target node
    target_id = f"TARGET_{anomaly.get('column_flagged','output').upper()}"
    nodes.append(Node(
        id=target_id,
        label=f"Snowflake\n{anomaly.get('column_flagged','output')}",
        size=20, color="#3fb950", font={"color": "#ffffff", "size": 11},
        shape="database",
    ))
    for node in packet.get("suspect_trace", []):
        edges.append(Edge(source=node["node_id"], target=target_id, color="#484f58", width=1.5))

    config = Config(
        width="100%", height=400,
        directed=True, physics=True,
        hierarchical=False,
        nodeHighlightBehavior=True,
        node={"color": "#388bfd"},
        link={"color": "#484f58", "renderLabel": False},
    )

    st.markdown("#### Pipeline Lineage Graph")
    st.caption("🔴 Red = suspect / culprit node  ·  🟡 Amber = suspect (ambiguous)  ·  🟢 Green = target")
    agraph(nodes=nodes, edges=edges, config=config)

    # Legend table
    st.markdown("#### Node Details")
    for node in packet.get("suspect_trace", []):
        nid  = node["node_id"]
        meta = node.get("metadata", {})
        biz  = meta.get("business_context", {})
        _card(
            f"<b style='color:#f85149'>{nid}</b> — {biz.get('intent','')}<br/>"
            f"<code style='font-size:0.78rem'>{node.get('execution_logic','')[:120]}</code>",
            "card card-red" if nid in suspect_ids else "card",
        )


# ===========================================================================
# Tab 4 — Simulation Sandbox
# ===========================================================================

def _tab_sandbox(packet: dict) -> None:
    anomaly  = packet.get("anomaly", {})
    trace    = packet.get("suspect_trace", [])
    col_flag = anomaly.get("column_flagged", "")
    acct_id  = str(anomaly.get("account_id", ""))

    if not trace:
        st.info("No suspect nodes to simulate.")
        return

    primary_node = trace[0]

    st.markdown("### ⚗️ What-If Simulation Sandbox")
    st.caption(
        "Edit the suspect node's execution logic below and click **Simulate Fix** to run it "
        "through the same restricted sandbox as Stage A. The system will compare the new output "
        "against the expected ground-truth value."
    )

    # Initialise logic from session state or defaults
    if st.session_state.sim_logic is None:
        st.session_state.sim_logic = primary_node.get("execution_logic", "")

    st.markdown(f"**Suspect node:** `{primary_node['node_id']}`")

    new_logic = st.text_area(
        "Execution logic (editable):",
        value=st.session_state.sim_logic,
        height=180,
        key="sandbox_editor",
        help="Edit the ETL transformation code. Click 'Simulate Fix' to test your change.",
    )
    st.session_state.sim_logic = new_logic

    # Load legacy row for this account
    legacy_lookup = load_legacy_lookup()
    legacy_row    = legacy_lookup.get(acct_id, {})

    if not legacy_row:
        st.warning(
            f"Legacy source row for account `{acct_id}` not found in "
            f"`legacy_db2_source.csv`. Simulation will use an empty row."
        )

    col_btn, col_rst = st.columns([1, 5])
    with col_btn:
        run_sim = st.button("▶  Simulate Fix", type="primary", use_container_width=True)
    with col_rst:
        if st.button("↺  Reset to original", use_container_width=False):
            st.session_state.sim_logic  = primary_node.get("execution_logic", "")
            st.session_state.sim_result = None
            st.rerun()

    if run_sim:
        with st.spinner("Running sandbox…"):
            result = evaluate_sandbox(new_logic, legacy_row, col_flag)
            st.session_state.sim_result = result

    # Results
    if st.session_state.sim_result is not None:
        res          = st.session_state.sim_result
        expected     = anomaly.get("expected_value")
        actual_old   = anomaly.get("actual_value")
        simulated    = res.get("value")
        success      = res.get("success", False)

        st.markdown("#### Simulation Result")

        if not success:
            st.error(f"❌ Sandbox execution failed:\n\n`{res.get('error','')}`")
        else:
            # Three-column diff
            dc1, dc2, dc3 = st.columns(3)
            with dc1:
                st.markdown('<div class="card card-red">', unsafe_allow_html=True)
                st.metric("Original (flawed)",  str(actual_old))
                st.markdown('</div>', unsafe_allow_html=True)
            with dc2:
                st.markdown('<div class="card card-blue">', unsafe_allow_html=True)
                st.metric("Simulated output",   str(simulated),
                          delta=("✓ Matches expected" if simulated == expected else "✗ Still wrong"),
                          delta_color="normal" if simulated == expected else "inverse")
                st.markdown('</div>', unsafe_allow_html=True)
            with dc3:
                st.markdown('<div class="card card-green">', unsafe_allow_html=True)
                st.metric("Expected (target)",  str(expected))
                st.markdown('</div>', unsafe_allow_html=True)

            if simulated == expected:
                st.success(
                    f"✅ Fix **resolves** the discrepancy. "
                    f"`{col_flag}` → `{simulated}` matches the expected target value."
                )
            else:
                st.warning(
                    f"⚠ Fix does **not** fully resolve the anomaly. "
                    f"Simulated `{simulated}` ≠ expected `{expected}`."
                )


# ===========================================================================
# Tab 5 — Resolution
# ===========================================================================

def _tab_resolution(verdict: dict, packet: dict, all_records: list[dict]) -> None:
    memory   = get_precedent_memory()
    anomaly  = packet.get("anomaly", {})
    trace    = packet.get("suspect_trace", [])
    pid      = verdict["packet_id"]
    outcome  = verdict.get("reflection_outcome", "UNKNOWN")
    trusted  = verdict.get("trusted", False)

    st.markdown("### ✅ Final Resolution")
    st.caption(
        "Your decision here will be written into the FAISS Precedent Memory "
        "and the anomaly will be removed from the review queue."
    )

    # AI recommendation banner
    if trusted:
        _card(
            f"🤖 <b>AI Recommendation:</b> The Stage B Judge is <b style='color:#3fb950'>confident</b> "
            f"in its verdict ({outcome}). You may confirm without override.",
            "card card-green",
        )
    else:
        _card(
            f"🤖 <b>AI Recommendation:</b> The Stage B Judge flagged this as <b style='color:#d29922'>{outcome}</b> "
            f"with low confidence. Human override is advised.",
            "card card-amber",
        )

    st.markdown("")

    # Action buttons
    rc1, rc2 = st.columns(2)
    with rc1:
        if st.button(
            "✅  Confirm AI Verdict",
            use_container_width=True,
            type="primary",
            key="btn_confirm",
        ):
            st.session_state.resolution_mode  = "confirm"
            st.session_state.conflict_result  = None
            st.session_state.force_override   = False

    with rc2:
        if st.button(
            "✏️  Override / Correct",
            use_container_width=True,
            type="secondary",
            key="btn_override",
        ):
            st.session_state.resolution_mode  = "override"
            st.session_state.conflict_result  = None
            st.session_state.force_override   = False

    # ── CONFIRM branch ────────────────────────────────────────────────────
    if st.session_state.resolution_mode == "confirm":
        st.markdown("---")
        reviewer = st.text_input(
            "Your name (for audit log):",
            placeholder="e.g. Fedi",
            key="confirm_reviewer",
        )
        if reviewer and st.button("🔒  Commit Confirmation", type="primary"):
            execution_logic = trace[0].get("execution_logic", "") if trace else ""
            record = PrecedentRecord(
                packet_id=pid,
                reviewer_name=reviewer,
                execution_logic=execution_logic,
                human_correction_note=(
                    f"AI verdict CONFIRMED: {outcome}. "
                    f"Reviewer {reviewer} agreed with Stage B Judge analysis."
                ),
            )
            memory.save_precedent(record)
            # Resume graph: inject reviewer info and let node_save_memory run
            try:
                config = {"configurable": {"thread_id": pid}}
                with _GraphResources() as res:
                    res.graph.update_state(config, {
                        "reviewer_name":       reviewer,
                        "human_override_note": "",  # empty string = confirmed
                    })
                    res.graph.invoke(None, config)  # resume from interrupt
                load_review_queue.clear()           # force sidebar refresh
            except Exception as _e:
                update_human_agreement(pid, agreed=True)
            _maybe_recalibrate_lambda()
            _dismiss_packet(pid, all_records)
            st.success(f"✅ Verdict confirmed and saved to Precedent Memory by {reviewer}.")
            st.balloons()
            st.session_state.selected_packet_id = None
            st.rerun()

    # ── OVERRIDE branch ───────────────────────────────────────────────────
    elif st.session_state.resolution_mode == "override":
        st.markdown("---")
        st.markdown("#### Correction Details")

        reviewer = st.text_input(
            "Your name:", placeholder="e.g. Alex", key="override_reviewer"
        )
        correction_text = st.text_area(
            "Describe the correct business rule or reason for override:",
            placeholder=(
                "e.g. 'Dormant accounts (status_code=D) must be mapped to is_active=False "
                "per SOX 4.3.1. The ETL STATUS_MAP is missing the D→False mapping.'"
            ),
            height=120,
            key="override_text_area",
        )
        execution_logic = (trace[0].get("execution_logic", "") if trace else "")

        if reviewer and correction_text:
            if st.button("🔍  Check for Precedent Conflicts", use_container_width=False):
                with st.spinner("Querying FAISS index and calling AI conflict detector…"):
                    conflict = memory.check_for_conflict(
                        proposed_correction=correction_text,
                        execution_logic=execution_logic,
                    )
                st.session_state.conflict_result = conflict

        # ── Show conflict result ──────────────────────────────────────────
        if st.session_state.conflict_result is not None:
            conflict = st.session_state.conflict_result

            if conflict["has_conflict"]:
                st.warning(
                    f"⛔ **Precedent Conflict Detected**\n\n"
                    f"{conflict['conflict_reason']}\n\n"
                    f"Your proposed correction may contradict an established precedent. "
                    f"Review the conflict reason carefully before proceeding."
                )
                st.markdown("**To proceed anyway, confirm the force override below:**")

                force_confirm = st.checkbox(
                    "I have reviewed the conflict and wish to force override the existing precedent.",
                    key="force_override_checkbox",
                )
                if force_confirm:
                    st.session_state.force_override = True

                if st.session_state.force_override:
                    if st.button(
                        "⚠️  Force Override & Save",
                        type="primary",
                        use_container_width=False,
                    ):
                        _commit_override(
                            memory, pid, reviewer, execution_logic, correction_text, all_records
                        )
            else:
                st.success("✅ No precedent conflicts detected. Safe to save.")
                if st.button("🔒  Save Override", type="primary"):
                    _commit_override(
                        memory, pid, reviewer, execution_logic, correction_text, all_records
                    )


def _commit_override(
    memory:          PrecedentMemory,
    pid:             str,
    reviewer:        str,
    execution_logic: str,
    correction_text: str,
    all_records:     list[dict],
) -> None:
    record = PrecedentRecord(
        packet_id=pid,
        reviewer_name=reviewer,
        execution_logic=execution_logic,
        human_correction_note=correction_text,
    )
    memory.save_precedent(record)
    # Resume graph: inject override note so node_save_memory records disagreement
    try:
        config = {"configurable": {"thread_id": pid}}
        with _GraphResources() as res:
            res.graph.update_state(config, {
                "reviewer_name":       reviewer,
                "human_override_note": correction_text,
            })
            res.graph.invoke(None, config)  # resume from interrupt
        load_review_queue.clear()           # force sidebar refresh
    except Exception:
        update_human_agreement(pid, agreed=False)
    _maybe_recalibrate_lambda()
    _dismiss_packet(pid, all_records)
    st.success(f"✅ Override saved to Precedent Memory by {reviewer}. Anomaly resolved.")
    st.balloons()
    st.session_state.selected_packet_id = None
    st.session_state.resolution_mode    = None
    st.rerun()


def _dismiss_packet(pid: str, all_records: list[dict]) -> None:
    st.session_state.dismissed.add(pid)
    remaining = [r for r in all_records if r["packet_id"] not in st.session_state.dismissed]
    _save_review_queue(remaining)


# ===========================================================================
# Main
# ===========================================================================

def main() -> None:
    queue     = load_review_queue()
    esc_index = load_escalation_index()

    selected_pid = _render_sidebar(queue)

    if selected_pid is None:
        st.title("🛡️ AEGIS Sentinel — Causal Workspace")
        if not queue:
            st.info("No anomalies in the review queue. Run Stage B to generate verdicts.")
        else:
            st.info("All anomalies have been resolved this session. Select one from the sidebar to review.")
        return

    # Find verdict and matching evidence packet
    verdict = next((r for r in queue if r["packet_id"] == selected_pid), None)
    if verdict is None:
        st.error(f"Packet `{selected_pid}` not found in review queue.")
        return

    packet = esc_index.get(selected_pid, {})
    # If the record carries an embedded evidence packet (LangGraph path), prefer it
    if not packet and isinstance(verdict, dict):
        packet = verdict.get("_evidence_packet", {})

    # Page header
    outcome  = verdict.get("reflection_outcome", "UNKNOWN")
    conf     = verdict.get("calibrated_confidence", {}).get("final_calibrated_confidence", 0)
    trusted  = verdict.get("trusted", False)

    hc1, hc2, hc3 = st.columns([3, 1, 1])
    with hc1:
        st.markdown(
            f"## 🛡️ {selected_pid}  "
            f"{_outcome_badge(outcome)}",
            unsafe_allow_html=True,
        )
    with hc2:
        st.metric("Confidence", f"{conf:.1%}")
    with hc3:
        st.metric("AI Trusted", "Yes ✓" if trusted else "No ✗")

    st.markdown(_confidence_bar(conf), unsafe_allow_html=True)
    st.markdown("")

    # Five-tab workspace
    tab_ov, tab_tr, tab_gr, tab_sb, tab_rs = st.tabs([
        "📋  Overview",
        "🤖  AI Transcript",
        "🕸️  Causal Graph",
        "⚗️  Simulation",
        "✅  Resolution",
    ])

    with tab_ov:
        _tab_overview(verdict, packet)

    with tab_tr:
        _tab_transcript(verdict)

    with tab_gr:
        _tab_graph(packet)

    with tab_sb:
        _tab_sandbox(packet)

    with tab_rs:
        _tab_resolution(verdict, packet, queue)


if __name__ == "__main__":
    pg = st.navigation([
        st.Page(
            "pages/0_Pipeline_Lab.py",
            title="Pipeline Lab",
            icon="🧪",
            default=True,
        ),
        st.Page(main, title="Causal Workspace", icon="🛡️"),
        st.Page("pages/1_📊_Dashboard.py", title="Dashboard", icon="📊"),
    ])
    pg.run()

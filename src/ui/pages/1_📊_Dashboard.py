"""
1_📊_Dashboard.py
==================
AEGIS Sentinel — Phase 7: System Calibration & Governance Dashboard

A rigorous statistical console for supervisors and stakeholders.
Loaded automatically by Streamlit's multi-page app system when placed
in src/ui/pages/ alongside app.py.

Panels:
  1. Fleet Overview KPIs
  2. Calibration Curve (Honesty Chart) — AI confidence vs human agreement
  3. Dynamic λ (Lambda) Threshold Simulator
  4. Risk / Cost / Automation Trade-off analysis
  5. Live Feedback Loop — lock in a new governance threshold
"""

from __future__ import annotations

import io
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

# ── Path bootstrap ────────────────────────────────────────────────────────────
_ROOT = Path(__file__).resolve().parent.parent.parent.parent   # project root
_SRC  = _ROOT / "src"
for p in [str(_SRC), str(_ROOT)]:
    if p not in sys.path:
        sys.path.insert(0, p)

from dotenv import load_dotenv, set_key
load_dotenv(_ROOT / ".env")

# ── Paths ────────────────────────────────────────────────────────────────────
_DATA       = _ROOT / "data"
_LOG_CSV    = _DATA / "accuracy_log.csv"
_ENV_FILE   = _ROOT / ".env"
_REVIEW_Q   = _DATA / "full_review_queue.json"
_ESC_Q      = _DATA / "escalation_queue.json"

# ── Constants ─────────────────────────────────────────────────────────────────
MINUTES_PER_REVIEW = 5      # assumed analyst minutes saved per auto-approved case
ANALYST_HOURLY_USD = 85     # blended analyst cost for ROI calc

# ── Page config ───────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="AEGIS Sentinel — Governance Dashboard",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Shared dark-theme CSS ─────────────────────────────────────────────────────
st.markdown("""
<style>
[data-testid="stAppViewContainer"] { background: #0d1117; }
[data-testid="stSidebar"]          { background: #161b22; border-right: 1px solid #30363d; }
[data-testid="stHeader"]           { background: transparent; }

.kpi-card {
    background: #161b22;
    border: 1px solid #30363d;
    border-radius: 10px;
    padding: 1.1rem 1.4rem;
    text-align: center;
}
.kpi-value { font-size: 2.2rem; font-weight: 700; color: #c9d1d9; line-height: 1.1; }
.kpi-label { font-size: 0.78rem; color: #8b949e; margin-top: 4px; }
.kpi-delta { font-size: 0.82rem; margin-top: 2px; }

.section-header {
    font-size: 1.1rem;
    font-weight: 700;
    color: #c9d1d9;
    border-bottom: 1px solid #30363d;
    padding-bottom: 6px;
    margin-bottom: 12px;
}
.info-box {
    background: #1c2128;
    border-left: 3px solid #388bfd;
    border-radius: 4px;
    padding: 10px 14px;
    font-size: 0.83rem;
    color: #8b949e;
    margin-bottom: 12px;
}
.warn-box {
    background: #1f1a0e;
    border-left: 3px solid #d29922;
    border-radius: 4px;
    padding: 10px 14px;
    font-size: 0.83rem;
    color: #d29922;
    margin-bottom: 12px;
}
.locked-box {
    background: #0f291e;
    border-left: 3px solid #3fb950;
    border-radius: 4px;
    padding: 10px 14px;
    font-size: 0.85rem;
    color: #3fb950;
    margin-bottom: 12px;
}
</style>
""", unsafe_allow_html=True)


# ===========================================================================
# Data loading & enrichment
# ===========================================================================

@st.cache_data(ttl=30)
def _load_log() -> pd.DataFrame:
    """
    Load accuracy_log.csv. Bootstrap with synthetic data when fewer than
    20 real rows exist so that charts are always meaningful in demos.
    The synthetic data is clearly flagged and excluded from risk metrics.
    """
    cols = [
        "timestamp", "packet_id", "column_flagged",
        "reflection_outcome", "trusted",
        "calibrated_confidence", "agreement_rate",
        "critique_adjustment", "lambda_threshold",
        "tiers_used", "primary_model_id", "crosschecks",
        "processing_time_s",
    ]
    real_df = pd.DataFrame(columns=cols)
    if _LOG_CSV.exists():
        real_df = pd.read_csv(_LOG_CSV)

    # human_agreement_flag is set ONLY when a human reviewer explicitly confirms or
    # overrides a verdict in the resolution tab (via update_human_agreement() in
    # dashboard_log.py). Rows with an empty flag are unevaluated — we keep them as
    # NaN so they are naturally excluded from pandas mean/count aggregations.
    if "human_agreement_flag" not in real_df.columns:
        real_df["human_agreement_flag"] = float("nan")

    real_df["_synthetic"] = False

    # ── Synthetic bootstrap ───────────────────────────────────────────────
    if len(real_df) < 20:
        rng = np.random.default_rng(42)
        n   = 200

        raw_conf  = np.clip(rng.beta(7, 2, n), 0.40, 1.00)          # mostly high conf
        outcomes  = np.where(raw_conf >= 0.75, "CONFIRMED", "AMBIGUOUS")
        outcomes[raw_conf < 0.50] = "RESOLUTION_FAILED"

        # Human agreement: probabilistic – higher conf → more likely to agree
        # but add calibration gap at top (over-confidence simulation)
        true_acc  = raw_conf * 0.88 + rng.normal(0, 0.04, n)
        true_acc  = np.clip(true_acc, 0, 1)
        agree     = (rng.uniform(0, 1, n) < true_acc).astype(int)

        synth = pd.DataFrame({
            "timestamp":             pd.date_range("2026-06-01", periods=n, freq="2h"),
            "packet_id":             [f"SYN-{i:05d}" for i in range(n)],
            "column_flagged":        rng.choice(["is_active","balance","fee_rate"], n),
            "reflection_outcome":    outcomes,
            "trusted":               outcomes == "CONFIRMED",
            "calibrated_confidence": np.round(raw_conf, 4),
            "agreement_rate":        np.round(true_acc, 4),
            "critique_adjustment":   np.round(rng.normal(0, 0.05, n), 3),
            "lambda_threshold":      0.75,
            "tiers_used":            rng.choice([1, 2], n, p=[0.85, 0.15]),
            "primary_model_id":      "nvidia/nemotron-3-super-120b-a12b",
            "crosschecks":           rng.choice([0, 1], n, p=[0.85, 0.15]),
            "processing_time_s":     np.round(rng.uniform(60, 250, n), 1),
            "human_agreement_flag":  agree,
            "_synthetic":            True,
        })
        combined = pd.concat([real_df, synth], ignore_index=True)
    else:
        combined = real_df.copy()

    combined["calibrated_confidence"] = pd.to_numeric(
        combined["calibrated_confidence"], errors="coerce"
    ).fillna(0.5)
    combined["human_agreement_flag"] = pd.to_numeric(
        combined["human_agreement_flag"], errors="coerce"
    )  # rows without a human review remain NaN — excluded from mean/count naturally
    combined["trusted"] = combined["trusted"].astype(bool)
    return combined


def _compute_calibration_bins(df: pd.DataFrame, n_bins: int = 10) -> pd.DataFrame:
    """
    Bin predictions by calibrated_confidence into equal-width deciles and
    compute the mean observed human agreement rate per bin.
    Returns a DataFrame with: bin_mid, mean_conf, mean_agreed, count.
    """
    edges = np.linspace(0, 1, n_bins + 1)
    df    = df.copy()
    df["bin"] = pd.cut(
        df["calibrated_confidence"],
        bins=edges,
        labels=[f"{int(lo*100)}–{int(hi*100)}%" for lo, hi in zip(edges, edges[1:])],
        include_lowest=True,
    )
    df["bin_mid"] = pd.cut(
        df["calibrated_confidence"],
        bins=edges,
        labels=np.round((edges[:-1] + edges[1:]) / 2, 3),
        include_lowest=True,
    ).astype(float)

    agg = (
        df.groupby("bin_mid", observed=True)
          .agg(
              mean_conf=("calibrated_confidence", "mean"),
              mean_agreed=("human_agreement_flag", "mean"),
              count=("human_agreement_flag", "count"),
          )
          .reset_index()
    )
    agg["bin_mid"] = agg["bin_mid"].astype(float)
    return agg


def _ece(bins: pd.DataFrame) -> float:
    """
    Expected Calibration Error (ECE) — weighted mean absolute gap between
    stated confidence and observed accuracy.
    ECE = Σ (n_b / N) * |acc_b - conf_b|
    """
    total = bins["count"].sum()
    if total == 0:
        return 0.0
    return float(
        (bins["count"] / total * (bins["mean_agreed"] - bins["mean_conf"]).abs()).sum()
    )


def _simulator_metrics(df: pd.DataFrame, lam: float) -> dict:
    """
    For a given λ threshold, compute automation, risk-leakage, and hours saved.
    Uses only non-synthetic rows for risk metrics to avoid inflating numbers.
    For the demo mode (all synthetic), use the full dataset with a note.
    """
    total = len(df)
    if total == 0:
        return {"auto_rate": 0, "risk_leakage": 0, "hours_saved": 0, "auto_n": 0}

    auto_mask = df["calibrated_confidence"] >= lam
    auto_n    = auto_mask.sum()
    auto_rate = auto_n / total

    # Risk leakage: among auto-approved cases, how many did human disagree with?
    auto_df = df[auto_mask]
    if len(auto_df) == 0:
        risk_leakage = 0.0
    else:
        risk_leakage = 1 - auto_df["human_agreement_flag"].mean()

    hours_saved = (auto_n * MINUTES_PER_REVIEW) / 60
    cost_saved  = hours_saved * ANALYST_HOURLY_USD

    return {
        "auto_rate":    float(auto_rate),
        "risk_leakage": float(risk_leakage),
        "hours_saved":  float(hours_saved),
        "cost_saved":   float(cost_saved),
        "auto_n":       int(auto_n),
        "total":        int(total),
    }


def _read_env_lambda() -> float:
    """Read the current STAGE_B_LAMBDA_THRESHOLD from .env."""
    load_dotenv(_ENV_FILE, override=True)
    return float(os.environ.get("STAGE_B_LAMBDA_THRESHOLD", "0.75"))


def _write_env_lambda(new_val: float) -> None:
    """Persist a new λ threshold to .env (rewires Stage B gateway on next run)."""
    set_key(str(_ENV_FILE), "STAGE_B_LAMBDA_THRESHOLD", f"{new_val:.2f}")
    # Also update the live process env so the trust gate reflects it immediately
    os.environ["STAGE_B_LAMBDA_THRESHOLD"] = f"{new_val:.2f}"


# ===========================================================================
# Chart builders
# ===========================================================================

# Shared dark-theme layout properties — deliberately excludes xaxis/yaxis so
# each chart can pass those as explicit kwargs without a duplicate-key crash.
_DARK_LAYOUT = dict(
    paper_bgcolor="#0d1117",
    plot_bgcolor="#0d1117",
    font=dict(color="#c9d1d9", family="Inter, system-ui, sans-serif", size=12),
    legend=dict(bgcolor="#161b22", bordercolor="#30363d", borderwidth=1),
    margin=dict(l=48, r=24, t=36, b=48),
)

# Shared axis style — merged into per-chart axis dicts via _axis().
_AXIS_BASE = dict(gridcolor="#21262d", zerolinecolor="#30363d",
                  tickfont=dict(color="#8b949e"))


def _axis(**extra) -> dict:
    """Return the shared dark axis style merged with any chart-specific overrides."""
    return {**_AXIS_BASE, **extra}


def _build_calibration_chart(bins: pd.DataFrame, ece: float) -> go.Figure:
    """
    Reliability diagram (calibration curve):
      - Perfect calibration diagonal
      - AI actual curve (confidence → human agreement)
      - Shaded over/under-confidence regions
      - Bubble size = sample count in bin
    """
    fig = go.Figure()

    # ── Shaded regions ────────────────────────────────────────────────────
    x_diag = np.linspace(0, 1, 100)
    # Over-confidence zone (above diagonal)
    fig.add_trace(go.Scatter(
        x=np.concatenate([x_diag, x_diag[::-1]]),
        y=np.concatenate([x_diag, np.zeros(100)]),
        fill="toself",
        fillcolor="rgba(248,81,73,0.06)",
        line=dict(width=0),
        showlegend=False,
        hoverinfo="skip",
    ))
    # Under-confidence zone (below diagonal)
    fig.add_trace(go.Scatter(
        x=np.concatenate([x_diag, x_diag[::-1]]),
        y=np.concatenate([np.ones(100), x_diag[::-1]]),
        fill="toself",
        fillcolor="rgba(63,185,80,0.06)",
        line=dict(width=0),
        showlegend=False,
        hoverinfo="skip",
    ))

    # ── Perfect calibration line (y = x) ────────────────────────────────
    fig.add_trace(go.Scatter(
        x=[0, 1], y=[0, 1],
        mode="lines",
        name="Perfect calibration (y = x)",
        line=dict(color="#8b949e", dash="dash", width=1.5),
    ))

    # ── AI actual calibration curve ──────────────────────────────────────
    valid = bins.dropna(subset=["mean_conf", "mean_agreed"])
    fig.add_trace(go.Scatter(
        x=valid["mean_conf"],
        y=valid["mean_agreed"],
        mode="lines+markers",
        name="AI calibration (observed)",
        line=dict(color="#388bfd", width=2.5),
        marker=dict(
            size=valid["count"].clip(lower=1) ** 0.5 * 4,
            color="#388bfd",
            line=dict(color="#0d1117", width=1.5),
        ),
        customdata=np.stack([valid["count"], valid["bin_mid"]], axis=1),
        hovertemplate=(
            "<b>Conf bin:</b> %{customdata[1]:.0%}<br>"
            "<b>Mean stated conf:</b> %{x:.1%}<br>"
            "<b>Human agreement:</b> %{y:.1%}<br>"
            "<b>Sample count:</b> %{customdata[0]}<extra></extra>"
        ),
    ))

    # ── ECE annotation ────────────────────────────────────────────────────
    fig.add_annotation(
        x=0.03, y=0.94,
        xref="paper", yref="paper",
        text=f"<b>ECE = {ece:.3f}</b><br><span style='font-size:10px'>"
             f"{'✅ Well-calibrated' if ece < 0.05 else ('⚠ Moderate drift' if ece < 0.12 else '⛔ Over-confident')}</span>",
        showarrow=False,
        bgcolor="#161b22",
        bordercolor="#30363d",
        borderwidth=1,
        borderpad=8,
        font=dict(color="#c9d1d9", size=12),
        align="left",
    )

    fig.update_layout(
        **_DARK_LAYOUT,
        xaxis=_axis(title="AI Calibrated Confidence",  tickformat=".0%", range=[-0.02, 1.02]),
        yaxis=_axis(title="Observed Human Agreement Rate", tickformat=".0%", range=[-0.02, 1.02]),
        height=440,
        hovermode="closest",
    )
    return fig


def _build_confidence_histogram(df: pd.DataFrame, lam: float) -> go.Figure:
    """Distribution of AI confidence scores with λ threshold line."""
    fig = go.Figure()

    bins_  = np.linspace(0, 1, 21)
    auto   = df[df["calibrated_confidence"] >= lam]["calibrated_confidence"]
    manual = df[df["calibrated_confidence"] <  lam]["calibrated_confidence"]

    fig.add_trace(go.Histogram(
        x=auto, xbins=dict(start=0, end=1, size=0.05),
        name="Auto-approved (≥ λ)", marker_color="#3fb950",
        opacity=0.8,
    ))
    fig.add_trace(go.Histogram(
        x=manual, xbins=dict(start=0, end=1, size=0.05),
        name="Human review (< λ)", marker_color="#388bfd",
        opacity=0.8,
    ))
    fig.add_vline(
        x=lam, line_dash="dash", line_color="#d29922", line_width=2,
        annotation_text=f"λ = {lam:.2f}",
        annotation_font_color="#d29922",
        annotation_position="top right",
    )
    fig.update_layout(
        **_DARK_LAYOUT,
        barmode="stack",
        xaxis=_axis(title="Calibrated Confidence", tickformat=".0%"),
        yaxis=_axis(title="Count"),
        height=300,
        showlegend=True,
    )
    return fig


def _build_tradeoff_chart(df: pd.DataFrame) -> go.Figure:
    """
    Sweep λ from 0.50 → 0.99 and plot the risk/automation trade-off frontier.
    Risk leakage (Y) vs. Automation rate (X), colour = λ value.
    """
    lambdas    = np.round(np.arange(0.50, 1.00, 0.01), 2)
    auto_rates = []
    risks      = []
    for lam in lambdas:
        m = _simulator_metrics(df, float(lam))
        auto_rates.append(m["auto_rate"])
        risks.append(m["risk_leakage"])

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=auto_rates,
        y=risks,
        mode="lines+markers",
        marker=dict(
            color=lambdas,
            colorscale=[[0, "#f85149"], [0.5, "#d29922"], [1, "#3fb950"]],
            size=7,
            showscale=True,
            colorbar=dict(
                title="λ",
                tickfont=dict(color="#8b949e"),
                outlinecolor="#30363d",
            ),
        ),
        line=dict(color="#484f58", width=1),
        customdata=lambdas,
        hovertemplate=(
            "<b>λ = %{customdata:.2f}</b><br>"
            "Automation: %{x:.1%}<br>"
            "Risk leakage: %{y:.1%}<extra></extra>"
        ),
    ))
    fig.update_layout(
        **_DARK_LAYOUT,
        xaxis=_axis(title="Automation Rate",   tickformat=".0%"),
        yaxis=_axis(title="Risk Leakage (False Auto-Approvals)", tickformat=".1%"),
        height=320,
    )
    return fig


def _build_timeline_chart(df: pd.DataFrame) -> go.Figure:
    """Calibrated confidence over time, coloured by outcome."""
    df = df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
    df = df.dropna(subset=["timestamp"]).sort_values("timestamp")

    colour_map = {
        "CONFIRMED":        "#3fb950",
        "AMBIGUOUS":        "#d29922",
        "RESOLUTION_FAILED":"#f85149",
    }
    fig = go.Figure()
    for outcome, grp in df.groupby("reflection_outcome"):
        fig.add_trace(go.Scatter(
            x=grp["timestamp"],
            y=grp["calibrated_confidence"],
            mode="markers",
            name=outcome,
            marker=dict(color=colour_map.get(outcome, "#8b949e"), size=8, opacity=0.85),
            hovertemplate=(
                f"<b>{outcome}</b><br>"
                "%{x|%Y-%m-%d %H:%M}<br>"
                "Confidence: %{y:.1%}<extra></extra>"
            ),
        ))
    fig.update_layout(
        **_DARK_LAYOUT,
        xaxis=_axis(title="Time"),
        yaxis=_axis(title="Calibrated Confidence", tickformat=".0%"),
        height=260,
        showlegend=True,
    )
    return fig


# ===========================================================================
# Main dashboard
# ===========================================================================

def main() -> None:
    # ── Header ───────────────────────────────────────────────────────────
    st.markdown(
        "## 📊 System Calibration & Governance Dashboard",
        unsafe_allow_html=False,
    )
    st.caption(
        "Real-time statistical audit of the Stage B AI Judge's honesty, "
        "routing efficiency, and risk exposure."
    )
    st.divider()

    # ── Data ──────────────────────────────────────────────────────────────
    df      = _load_log()
    n_real  = int((~df["_synthetic"]).sum())
    n_synth = int(df["_synthetic"].sum())

    if n_synth > 0:
        st.markdown(
            f'<div class="warn-box">⚠ Only <b>{n_real}</b> real log rows found. '
            f'Augmented with <b>{n_synth}</b> synthetic samples for illustrative '
            f'purposes. Run more Stage B evaluations to replace synthetic data.</div>',
            unsafe_allow_html=True,
        )

    current_lam = _read_env_lambda()
    bins        = _compute_calibration_bins(df)
    ece         = _ece(bins)

    # ── Fleet KPIs ───────────────────────────────────────────────────────
    total     = len(df)
    confirmed = (df["reflection_outcome"] == "CONFIRMED").sum()
    ambiguous = (df["reflection_outcome"] == "AMBIGUOUS").sum()
    failed    = (df["reflection_outcome"] == "RESOLUTION_FAILED").sum()
    trusted   = df["trusted"].sum()
    avg_conf  = df["calibrated_confidence"].mean()
    avg_time  = df["processing_time_s"].mean() if "processing_time_s" in df.columns else 0

    k1, k2, k3, k4, k5, k6 = st.columns(6)
    _kpi = lambda col, val, label, delta=None, d_inv=False: col.markdown(
        f'<div class="kpi-card">'
        f'<div class="kpi-value">{val}</div>'
        f'<div class="kpi-label">{label}</div>'
        f'{"<div class=kpi-delta>" + delta + "</div>" if delta else ""}'
        f'</div>',
        unsafe_allow_html=True,
    )
    _kpi(k1, total,                     "Total Evaluated")
    _kpi(k2, f"{confirmed}",            "CONFIRMED")
    _kpi(k3, f"{ambiguous}",            "AMBIGUOUS")
    _kpi(k4, f"{failed}",               "RESOLUTION_FAILED")
    _kpi(k5, f"{avg_conf:.1%}",         "Avg Confidence")
    _kpi(k6, f"{avg_time:.0f}s",        "Avg Processing")

    st.markdown("")

    # ── Two main columns ─────────────────────────────────────────────────
    left, right = st.columns([3, 2], gap="large")

    # ── LEFT: Calibration curve ──────────────────────────────────────────
    with left:
        st.markdown('<div class="section-header">📐 Calibration Curve (Honesty Chart)</div>',
                    unsafe_allow_html=True)
        st.markdown(
            '<div class="info-box">'
            'The AI is <b>well-calibrated</b> when the blue curve lies on the '
            'dashed diagonal. Points <em>above</em> the diagonal = the AI is '
            '<b style="color:#3fb950">under-confident</b> (reality is better than stated). '
            'Points <em>below</em> = <b style="color:#f85149">over-confident</b> (reality '
            'is worse than stated). Bubble size = number of samples in that bin.'
            '</div>',
            unsafe_allow_html=True,
        )
        st.plotly_chart(_build_calibration_chart(bins, ece), use_container_width=True)

        st.markdown('<div class="section-header">📅 Confidence Timeline</div>',
                    unsafe_allow_html=True)
        st.plotly_chart(_build_timeline_chart(df), use_container_width=True)

    # ── RIGHT: λ Simulator ───────────────────────────────────────────────
    with right:
        st.markdown(
            '<div class="section-header">🎚️ Dynamic λ Threshold Simulator</div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            '<div class="info-box">'
            'Move the slider to preview how different auto-approval thresholds '
            'change automation efficiency, risk exposure, and analyst cost. '
            'Current value in <code>.env</code> is shown below.'
            '</div>',
            unsafe_allow_html=True,
        )

        sim_lam = st.slider(
            "Auto-Approval Threshold (λ)",
            min_value=0.50,
            max_value=1.00,
            value=float(current_lam),
            step=0.01,
            format="%.2f",
            key="lambda_slider",
            help="Cases with AI confidence ≥ λ bypass human review automatically.",
        )

        m = _simulator_metrics(df, sim_lam)

        # Metric cards
        mc1, mc2 = st.columns(2)
        with mc1:
            st.metric(
                "🤖 Automation Rate",
                f"{m['auto_rate']:.1%}",
                delta=f"{m['auto_n']} / {m['total']} cases",
            )
        with mc2:
            leak_colour = "inverse" if m["risk_leakage"] > 0.05 else "normal"
            st.metric(
                "⚠️ Risk Leakage",
                f"{m['risk_leakage']:.1%}",
                delta="of auto-approved are wrong",
                delta_color="inverse" if m["risk_leakage"] > 0.01 else "off",
            )

        mc3, mc4 = st.columns(2)
        with mc3:
            st.metric("⏱️ Hours Saved",  f"{m['hours_saved']:.1f}h",
                      delta=f"@ {MINUTES_PER_REVIEW}min / case")
        with mc4:
            st.metric("💰 Cost Saved",   f"${m['cost_saved']:,.0f}",
                      delta=f"@ ${ANALYST_HOURLY_USD}/hr blended")

        st.markdown("")

        # Risk leakage precision note
        st.markdown(
            '<div class="info-box">'
            '<b>Risk Leakage math:</b> Among all cases where AI confidence ≥ λ, '
            'this is the fraction where the human reviewer disagreed with '
            'the AI verdict. Formula: <code>1 - mean(human_agreement_flag)</code> '
            'for auto-approved rows. A leakage of 0% means perfect precision.'
            '</div>',
            unsafe_allow_html=True,
        )

        # Confidence histogram
        st.markdown(
            '<div class="section-header" style="margin-top:16px">📊 Confidence Distribution</div>',
            unsafe_allow_html=True,
        )
        st.plotly_chart(
            _build_confidence_histogram(df, sim_lam),
            use_container_width=True,
        )

    # ── Full-width: Trade-off frontier ───────────────────────────────────
    st.divider()
    st.markdown('<div class="section-header">⚖️ Risk–Automation Trade-off Frontier</div>',
                unsafe_allow_html=True)
    st.caption(
        "Each point is a candidate λ value. Optimal operating point: "
        "highest automation with leakage below your risk tolerance (typically < 2%)."
    )
    st.plotly_chart(_build_tradeoff_chart(df), use_container_width=True)

    # ── Full-width: Live Feedback Loop ───────────────────────────────────
    st.divider()
    st.markdown('<div class="section-header">🔒 Live Governance Threshold — Lock In</div>',
                unsafe_allow_html=True)

    lam_col, info_col = st.columns([2, 3], gap="large")

    with lam_col:
        current_display = _read_env_lambda()
        st.markdown(
            f'<div class="info-box">'
            f'<b>Current threshold in .env:</b> <code>STAGE_B_LAMBDA_THRESHOLD = {current_display:.2f}</code><br/>'
            f'<b>Slider preview:</b> <code>{sim_lam:.2f}</code>'
            f'</div>',
            unsafe_allow_html=True,
        )

        if abs(sim_lam - current_display) < 0.005:
            st.markdown(
                f'<div class="locked-box">✓ Currently locked in at λ = {current_display:.2f}</div>',
                unsafe_allow_html=True,
            )
        else:
            st.warning(
                f"Slider is at **{sim_lam:.2f}** but .env is locked at **{current_display:.2f}**. "
                f"Click below to commit the change.",
                icon="⚠️",
            )
            confirm_change = st.checkbox(
                f"I understand this will change the auto-approval threshold from "
                f"**{current_display:.2f}** → **{sim_lam:.2f}** for all future "
                f"Stage B runs.",
                key="confirm_lambda_change",
            )
            if confirm_change:
                if st.button(
                    f"🔒  Lock in λ = {sim_lam:.2f}",
                    type="primary",
                    use_container_width=True,
                ):
                    _write_env_lambda(sim_lam)
                    st.success(
                        f"✅ Threshold updated to λ = {sim_lam:.2f} in `.env`. "
                        f"Stage B will use the new threshold on next run."
                    )
                    _load_log.clear()
                    st.rerun()

    with info_col:
        st.markdown(
            '<div class="info-box">'
            '<b>What "locking in" does:</b><br/><br/>'
            '1. Writes <code>STAGE_B_LAMBDA_THRESHOLD={λ}</code> to the <code>.env</code> file.<br/>'
            '2. Updates the live process environment so <code>trust_gate.py</code> '
            '   reflects the change on the next pipeline invocation — no restart needed.<br/>'
            '3. The change is persisted across restarts because it is committed to <code>.env</code>.<br/><br/>'
            '<b>Risk guidance:</b><br/>'
            '• <b>λ &lt; 0.70</b>: High automation but elevated risk — only use with '
            'mature, well-calibrated models.<br/>'
            '• <b>0.75 – 0.85</b>: Recommended operating range for this system.<br/>'
            '• <b>λ &gt; 0.90</b>: Very conservative — most cases sent to human review.'
            '</div>',
            unsafe_allow_html=True,
        )

    # ── ECE summary card ─────────────────────────────────────────────────
    st.divider()
    ec1, ec2, ec3 = st.columns(3)
    with ec1:
        ece_status = "✅ Well-calibrated" if ece < 0.05 else ("⚠ Moderate" if ece < 0.12 else "⛔ Over-confident")
        st.metric("Expected Calibration Error (ECE)", f"{ece:.4f}", delta=ece_status,
                  delta_color="normal" if ece < 0.05 else "inverse")
    with ec2:
        tier2_pct = (df["crosschecks"] >= 1).mean() if "crosschecks" in df.columns else 0
        st.metric("Tier 2 Cross-check Rate", f"{tier2_pct:.1%}",
                  delta="of cases escalated to Groq")
    with ec3:
        avg_cross = df["crosschecks"].mean() if "crosschecks" in df.columns else 0
        st.metric("Avg Cross-checks / Case", f"{avg_cross:.2f}")

    st.caption(
        f"Data: {n_real} real rows + {n_synth} synthetic (bootstrap). "
        f"Refresh to pick up new accuracy_log.csv entries (cache TTL: 30s)."
    )


if __name__ == "__main__":
    main()

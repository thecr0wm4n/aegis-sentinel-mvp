"""
dashboard.py — KPIs, calibration, lambda simulator, lock-in, timeline,
               trade-off frontier, and confidence histogram endpoints.
"""
from __future__ import annotations
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import APIRouter
from api.models import (
    CalibrationBin, ConfidenceHistBin, DashboardStatsResponse,
    LambdaUpdateRequest, LambdaUpdateResponse,
    TimelinePoint, TradeoffPoint,
)

_ROOT = Path(__file__).resolve().parents[3]
_SRC  = _ROOT / "src"
for _p in [str(_SRC), str(_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

router = APIRouter()

_DATA       = _ROOT / "data"
_LOG_CSV    = _DATA / "accuracy_log.csv"
_ENV_FILE   = _ROOT / ".env"

MINUTES_PER_REVIEW = 5
ANALYST_HOURLY_USD  = 85


def _load_log() -> pd.DataFrame:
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

    if "human_agreement_flag" not in real_df.columns:
        real_df["human_agreement_flag"] = float("nan")
    real_df["_synthetic"] = False

    if len(real_df) < 20:
        rng = np.random.default_rng(42)
        n   = 200
        raw_conf = np.clip(rng.beta(7, 2, n), 0.40, 1.00)
        outcomes = np.where(raw_conf >= 0.75, "CONFIRMED", "AMBIGUOUS")
        outcomes[raw_conf < 0.50] = "RESOLUTION_FAILED"
        true_acc = np.clip(raw_conf * 0.88 + rng.normal(0, 0.04, n), 0, 1)
        agree    = (rng.uniform(0, 1, n) < true_acc).astype(int)
        synth = pd.DataFrame({
            "timestamp":             pd.date_range("2026-06-01", periods=n, freq="2h"),
            "packet_id":             [f"SYN-{i:05d}" for i in range(n)],
            "column_flagged":        rng.choice(["is_active", "balance", "fee_rate"], n),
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
    )
    combined["trusted"] = combined["trusted"].astype(bool)
    return combined


def _compute_calibration_bins(df: pd.DataFrame, n_bins: int = 10) -> list[CalibrationBin]:
    bins = []
    edges = np.linspace(0, 1, n_bins + 1)
    for lo, hi in zip(edges[:-1], edges[1:]):
        mask = (df["calibrated_confidence"] >= lo) & (df["calibrated_confidence"] < hi)
        sub  = df[mask]
        if len(sub) == 0:
            continue
        haf = sub["human_agreement_flag"].dropna()
        bins.append(CalibrationBin(
            bin_center=round(float((lo + hi) / 2), 3),
            mean_confidence=round(float(sub["calibrated_confidence"].mean()), 4),
            mean_accuracy=round(float(haf.mean()) if len(haf) > 0 else float(sub["calibrated_confidence"].mean()), 4),
            count=int(len(sub)),
        ))
    return bins


def _ece(bins: list[CalibrationBin], total: int) -> float:
    if total == 0:
        return 0.0
    return sum(b.count / total * abs(b.mean_confidence - b.mean_accuracy) for b in bins)


def _simulator_metrics(df: pd.DataFrame, lam: float) -> dict:
    auto_mask  = df["calibrated_confidence"] >= lam
    auto_n     = int(auto_mask.sum())
    total      = len(df)
    auto_rate  = auto_n / total if total > 0 else 0.0
    haf_auto   = df.loc[auto_mask, "human_agreement_flag"].dropna()
    risk_leakage = float(1 - haf_auto.mean()) if len(haf_auto) > 0 else 0.0
    hours_saved  = auto_n * MINUTES_PER_REVIEW / 60
    cost_saved   = hours_saved * ANALYST_HOURLY_USD
    return dict(
        auto_n=auto_n, total=total, auto_rate=auto_rate,
        risk_leakage=risk_leakage, hours_saved=hours_saved, cost_saved=cost_saved,
    )


def _build_timeline(df: pd.DataFrame) -> list[TimelinePoint]:
    """Confidence over time per packet, for the timeline scatter."""
    dfc = df.copy()
    dfc["timestamp"] = pd.to_datetime(dfc["timestamp"], utc=True, errors="coerce")
    dfc = dfc.dropna(subset=["timestamp"]).sort_values("timestamp")
    points = []
    for _, row in dfc.iterrows():
        points.append(TimelinePoint(
            timestamp=row["timestamp"].isoformat(),
            confidence=round(float(row["calibrated_confidence"]), 4),
            outcome=str(row.get("reflection_outcome", "UNKNOWN")),
            synthetic=bool(row.get("_synthetic", False)),
        ))
    return points


def _build_tradeoff_curve(df: pd.DataFrame) -> list[TradeoffPoint]:
    """Sweep λ 0.50→0.99 and compute auto-rate + risk-leakage per step."""
    points = []
    for lam_int in range(50, 100):
        lam = lam_int / 100.0
        m   = _simulator_metrics(df, lam)
        points.append(TradeoffPoint(
            lam=lam,
            auto_rate=round(m["auto_rate"], 4),
            risk_leakage=round(m["risk_leakage"], 4),
        ))
    return points


def _build_conf_histogram(df: pd.DataFrame, lam: float, n_bins: int = 20) -> list[ConfidenceHistBin]:
    """Stacked confidence histogram split by auto-approved vs human-review."""
    edges = np.linspace(0, 1, n_bins + 1)
    bins  = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        mask    = (df["calibrated_confidence"] >= lo) & (df["calibrated_confidence"] < hi)
        sub     = df[mask]
        auto    = int((sub["calibrated_confidence"] >= lam).sum())
        human   = int((sub["calibrated_confidence"] <  lam).sum())
        bins.append(ConfidenceHistBin(
            bin_start=round(float(lo), 3),
            bin_end=round(float(hi), 3),
            auto_approved=auto,
            human_review=human,
        ))
    return bins


def _read_env_lambda() -> float:
    raw = os.environ.get("STAGE_B_LAMBDA_THRESHOLD", "0.75")
    try:
        return float(raw)
    except ValueError:
        return 0.75


@router.get("/stats", response_model=DashboardStatsResponse)
def get_stats(lambda_preview: float = 0.75) -> DashboardStatsResponse:
    """Return all KPIs, calibration data, simulator metrics, timeline, tradeoff and histogram."""
    df     = _load_log()
    n_real = int((~df["_synthetic"]).sum())
    n_syn  = int(df["_synthetic"].sum())

    total     = len(df)
    confirmed = int((df["reflection_outcome"] == "CONFIRMED").sum())
    ambiguous = int((df["reflection_outcome"] == "AMBIGUOUS").sum())
    failed    = int((df["reflection_outcome"] == "RESOLUTION_FAILED").sum())
    avg_conf  = float(df["calibrated_confidence"].mean())
    avg_time  = float(df["processing_time_s"].mean()) if "processing_time_s" in df.columns else 0.0

    bins    = _compute_calibration_bins(df)
    ece_val = _ece(bins, total)

    tier2_pct   = float((df["crosschecks"] >= 1).mean()) if "crosschecks" in df.columns else 0.0
    avg_cross   = float(df["crosschecks"].mean()) if "crosschecks" in df.columns else 0.0

    current_lam = _read_env_lambda()
    lam_for_sim = lambda_preview if lambda_preview else current_lam
    sim         = _simulator_metrics(df, lam_for_sim)

    timeline    = _build_timeline(df)
    tradeoff    = _build_tradeoff_curve(df)
    conf_hist   = _build_conf_histogram(df, lam_for_sim)

    return DashboardStatsResponse(
        total=total, confirmed=confirmed, ambiguous=ambiguous, failed=failed,
        avg_confidence=round(avg_conf, 4), avg_processing_time=round(avg_time, 1),
        ece=round(ece_val, 4), tier2_rate=round(tier2_pct, 4),
        avg_crosschecks=round(avg_cross, 2),
        current_lambda=current_lam,
        n_real=n_real, n_synthetic=n_syn,
        calibration_bins=bins,
        simulator_metrics=sim,
        automation_rate=round(sim["auto_rate"], 4),
        risk_leakage=round(sim["risk_leakage"], 4),
        hours_saved=round(sim["hours_saved"], 2),
        cost_saved=round(sim["cost_saved"], 2),
        timeline_points=timeline,
        tradeoff_curve=tradeoff,
        confidence_histogram=conf_hist,
    )


@router.patch("/lambda", response_model=LambdaUpdateResponse)
def update_lambda(req: LambdaUpdateRequest) -> LambdaUpdateResponse:
    """Lock in a new lambda threshold to .env and live process environment."""
    lam = round(max(0.50, min(1.00, req.new_lambda)), 4)
    os.environ["STAGE_B_LAMBDA_THRESHOLD"] = str(lam)
    try:
        from dotenv import set_key
        set_key(str(_ENV_FILE), "STAGE_B_LAMBDA_THRESHOLD", f"{lam:.4f}")
        msg = f"λ = {lam:.2f} locked in to .env"
    except Exception as e:
        msg = f"λ = {lam:.2f} set in-memory (env write failed: {e})"
    return LambdaUpdateResponse(success=True, new_lambda=lam, message=msg)

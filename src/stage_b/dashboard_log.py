"""
dashboard_log.py
================
AEGIS Sentinel -- Stage B: Accuracy Log Writer

Appends a single CSV row to ``data/accuracy_log.csv`` for every
``StageBVerdict`` processed by the Stage B pipeline. This file is the
input for the Prompt 10 calibrator and the dashboard confidence tracker.

CSV schema
----------
timestamp               ISO-8601 UTC string (millisecond precision)
packet_id               Echoed from StageBVerdict
column_flagged          From the original EvidencePacket anomaly
reflection_outcome      CONFIRMED | AMBIGUOUS | RESOLUTION_FAILED
trusted                 True / False
calibrated_confidence   Float, 4 decimal places
agreement_rate          Step 4 self-consistency agreement rate
critique_adjustment     Step 5 signed delta
lambda_threshold        Dynamic lambda applied for this packet
tiers_used              Comma-separated list, e.g. "1" or "1,2" or "1,2,3"
primary_model_id        Tier 1 model slug
crosschecks             Number of cross-tier calls made (0, 1, or 2)
processing_time_s       Wall-clock seconds from packet ingestion to verdict
human_agreement_flag    Empty string until a human reviews this packet in the
                        resolution tab. Set to "1" if the human agreed with the
                        AI verdict (Confirm), or "0" if they overrode it.
                        NEVER set automatically by the pipeline.
"""

from __future__ import annotations

import csv
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from stage_b.schemas import EvidencePacket, StageBVerdict

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_ACCURACY_LOG_PATH = Path(os.environ.get(
    "STAGE_B_ACCURACY_LOG",
    str(Path(__file__).resolve().parents[2] / "data" / "accuracy_log.csv"),
))

_CSV_HEADERS = [
    "timestamp",
    "packet_id",
    "column_flagged",
    "reflection_outcome",
    "trusted",
    "calibrated_confidence",
    "agreement_rate",
    "critique_adjustment",
    "lambda_threshold",
    "tiers_used",
    "primary_model_id",
    "crosschecks",
    "processing_time_s",
    "human_agreement_flag",
]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def append_verdict_row(
    verdict:           StageBVerdict,
    packet:            EvidencePacket,
    processing_time_s: float,
) -> None:
    """
    Append one row to ``data/accuracy_log.csv`` for a completed verdict.

    human_agreement_flag is always written as "" (empty) here.
    It is only populated to "1" or "0" by update_human_agreement()
    when a human explicitly acts in the resolution tab.

    Args:
        verdict:           Completed StageBVerdict from the pipeline.
        packet:            The original EvidencePacket (for column_flagged).
        processing_time_s: Wall-clock elapsed seconds for the full pipeline run.
    """
    _ensure_headers()

    tiers: list[str] = ["1"]
    for cc in verdict.cross_check_results:
        tiers.append(str(cc.tier))
    tiers_str = ",".join(sorted(set(tiers)))

    row = {
        "timestamp":             datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "packet_id":             verdict.packet_id,
        "column_flagged":        packet.anomaly.column_flagged,
        "reflection_outcome":    verdict.reflection_outcome.value,
        "trusted":               str(verdict.trusted),
        "calibrated_confidence": f"{verdict.calibrated_confidence.final_calibrated_confidence:.4f}",
        "agreement_rate":        f"{verdict.calibrated_confidence.agreement_rate:.4f}",
        "critique_adjustment":   f"{verdict.calibrated_confidence.critique_adjustment:+.4f}",
        "lambda_threshold":      f"{verdict.lambda_threshold:.4f}",
        "tiers_used":            tiers_str,
        "primary_model_id":      verdict.primary_model_id,
        "crosschecks":           str(len(verdict.cross_check_results)),
        "processing_time_s":     f"{processing_time_s:.2f}",
        "human_agreement_flag":  "",
    }

    with _ACCURACY_LOG_PATH.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=_CSV_HEADERS)
        writer.writerow(row)

    logger.debug(
        "[DashboardLog] Appended row for %s -> outcome=%s confidence=%.4f",
        verdict.packet_id,
        verdict.reflection_outcome.value,
        verdict.calibrated_confidence.final_calibrated_confidence,
    )


def update_human_agreement(packet_id: str, agreed: bool) -> None:
    """
    Update the human_agreement_flag for a specific packet after a human
    makes a review decision in the resolution tab of the UI.

    This is the ONLY function that may set human_agreement_flag to a non-empty
    value. The pipeline always writes it as "".

    Args:
        packet_id: The packet whose row should be updated.
        agreed:    True if the human confirmed the AI verdict ("1").
                   False if the human overrode / corrected it ("0").
    """
    if not _ACCURACY_LOG_PATH.exists():
        logger.warning(
            "[DashboardLog] update_human_agreement called but accuracy_log.csv "
            "does not exist yet. Skipping."
        )
        return

    rows: list[dict] = []
    updated = False

    with _ACCURACY_LOG_PATH.open("r", newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            if (
                row.get("packet_id") == packet_id
                and row.get("human_agreement_flag", "") == ""
            ):
                row["human_agreement_flag"] = "1" if agreed else "0"
                updated = True
            rows.append(row)

    if not updated:
        logger.warning(
            "[DashboardLog] No unreviewed row found for packet_id=%s. "
            "Flag may have already been set.",
            packet_id,
        )
        return

    tmp_path = _ACCURACY_LOG_PATH.with_suffix(".csv.tmp")
    with tmp_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=_CSV_HEADERS)
        writer.writeheader()
        writer.writerows(rows)
    tmp_path.replace(_ACCURACY_LOG_PATH)

    logger.info(
        "[DashboardLog] human_agreement_flag=%s written for packet_id=%s.",
        "1" if agreed else "0",
        packet_id,
    )


def load_reviewed_history() -> list[dict]:
    """
    Load all accuracy_log rows where human_agreement_flag has been set by a
    genuine human reviewer (non-empty string "0" or "1").

    Returns:
        List of dicts with keys ``confidence`` (float) and
        ``human_approved`` (bool). Used directly by
        CalibrationRecalculator.recompute_lambda().
    """
    if not _ACCURACY_LOG_PATH.exists():
        return []

    history: list[dict] = []
    with _ACCURACY_LOG_PATH.open("r", newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            flag = row.get("human_agreement_flag", "").strip()
            if flag not in ("0", "1"):
                continue
            try:
                conf = float(row["calibrated_confidence"])
            except (ValueError, KeyError):
                continue
            history.append({
                "confidence":     conf,
                "human_approved": flag == "1",
            })
    return history


def _ensure_headers() -> None:
    """Write the CSV header row if the file does not yet exist or is empty."""
    if not _ACCURACY_LOG_PATH.exists() or _ACCURACY_LOG_PATH.stat().st_size == 0:
        _ACCURACY_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _ACCURACY_LOG_PATH.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=_CSV_HEADERS)
            writer.writeheader()
        logger.info("[DashboardLog] Created accuracy_log.csv with headers.")

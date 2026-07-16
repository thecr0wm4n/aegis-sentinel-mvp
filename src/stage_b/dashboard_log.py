"""
dashboard_log.py
================
AEGIS Sentinel — Stage B: Accuracy Log Writer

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
lambda_threshold        Dynamic λ applied for this packet
tiers_used              Comma-separated list, e.g. "1" or "1,2" or "1,2,3"
primary_model_id        Tier 1 model slug
crosschecks             Number of cross-tier calls made (0, 1, or 2)
processing_time_s       Wall-clock seconds from packet ingestion to verdict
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
]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def append_verdict_row(
    verdict:          StageBVerdict,
    packet:           EvidencePacket,
    processing_time_s: float,
) -> None:
    """
    Append one row to ``data/accuracy_log.csv`` for a completed verdict.

    Creates the file with headers if it does not yet exist.
    Thread-safe via append mode (each process opens, writes, closes atomically
    on most OS file systems for single-row writes).

    Args:
        verdict:           Completed StageBVerdict from the pipeline.
        packet:            The original EvidencePacket (for column_flagged).
        processing_time_s: Wall-clock elapsed seconds for the full pipeline run.
    """
    _ensure_headers()

    # Derive which tiers were actually used
    tiers: list[str] = ["1"]
    for cc in verdict.cross_check_results:
        tiers.append(str(cc.tier))
    tiers_str = ",".join(sorted(set(tiers)))

    row = {
        "timestamp":              datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "packet_id":              verdict.packet_id,
        "column_flagged":         packet.anomaly.column_flagged,
        "reflection_outcome":     verdict.reflection_outcome.value,
        "trusted":                str(verdict.trusted),
        "calibrated_confidence":  f"{verdict.calibrated_confidence.final_calibrated_confidence:.4f}",
        "agreement_rate":         f"{verdict.calibrated_confidence.agreement_rate:.4f}",
        "critique_adjustment":    f"{verdict.calibrated_confidence.critique_adjustment:+.4f}",
        "lambda_threshold":       f"{verdict.lambda_threshold:.4f}",
        "tiers_used":             tiers_str,
        "primary_model_id":       verdict.primary_model_id,
        "crosschecks":            str(len(verdict.cross_check_results)),
        "processing_time_s":      f"{processing_time_s:.2f}",
    }

    with _ACCURACY_LOG_PATH.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=_CSV_HEADERS)
        writer.writerow(row)

    logger.debug(
        "[DashboardLog] Appended row for %s → outcome=%s confidence=%.4f",
        verdict.packet_id,
        verdict.reflection_outcome.value,
        verdict.calibrated_confidence.final_calibrated_confidence,
    )


def _ensure_headers() -> None:
    """Write the CSV header row if the file doesn't yet exist or is empty."""
    if not _ACCURACY_LOG_PATH.exists() or _ACCURACY_LOG_PATH.stat().st_size == 0:
        _ACCURACY_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _ACCURACY_LOG_PATH.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=_CSV_HEADERS)
            writer.writeheader()
        logger.info("[DashboardLog] Created accuracy_log.csv with headers.")

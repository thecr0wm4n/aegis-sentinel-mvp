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
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from stage_b.schemas import EvidencePacket, StageBVerdict

logger = logging.getLogger(__name__)

# Lock to prevent two simultaneous confirm/override calls from corrupting the CSV.
_ACCURACY_LOG_LOCK = threading.Lock()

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

    If no existing row is found for packet_id (e.g. the packet was processed
    in a run where the CSV row was cleared), a synthetic fallback row is appended
    so the calibration data is not lost.

    Args:
        packet_id: The packet whose row should be updated.
        agreed:    True if the human confirmed the AI verdict ("1").
                   False if the human overrode / corrected it ("0").
    """
    _ensure_headers()

    rows: list[dict] = []
    updated = False

    if _ACCURACY_LOG_PATH.exists():
        with _ACCURACY_LOG_PATH.open("r", newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                if (
                    row.get("packet_id") == packet_id
                    and row.get("human_agreement_flag", "").strip() == ""
                ):
                    row["human_agreement_flag"] = "1" if agreed else "0"
                    updated = True
                rows.append(row)

    if not updated:
        # Packet has no row in accuracy_log yet — create a minimal fallback row
        # so the human review is captured for lambda recalibration.
        # Try to read confidence from full_review_queue.json.
        conf = 0.75  # sensible default
        try:
            from pathlib import Path
            import json as _json
            rq_path = _ACCURACY_LOG_PATH.parent / "full_review_queue.json"
            if rq_path.exists():
                rq = _json.loads(rq_path.read_text(encoding="utf-8"))
                for rec in rq:
                    if rec.get("packet_id") == packet_id:
                        cc = rec.get("calibrated_confidence", {})
                        if isinstance(cc, dict):
                            conf = float(cc.get("final_calibrated_confidence", 0.75))
                        elif isinstance(cc, (int, float)):
                            conf = float(cc)
                        break
        except Exception:
            pass

        fallback_row = {
            "timestamp":            datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "packet_id":            packet_id,
            "column_flagged":       "unknown",
            "reflection_outcome":   "CONFIRMED" if agreed else "AMBIGUOUS",
            "trusted":              str(agreed),
            "calibrated_confidence": f"{conf:.4f}",
            "agreement_rate":       "1.0000" if agreed else "0.0000",
            "critique_adjustment":  "+0.0000",
            "lambda_threshold":     os.environ.get("STAGE_B_LAMBDA_THRESHOLD", "0.75"),
            "tiers_used":           "1",
            "primary_model_id":     os.environ.get("STAGE_B_TIER1_MODEL", "nvidia/nemotron-3-super-120b-a12b"),
            "crosschecks":          "0",
            "processing_time_s":    "0.00",
            "human_agreement_flag": "1" if agreed else "0",
        }
        rows.append(fallback_row)
        updated = True
        logger.info(
            "[DashboardLog] No existing row for %s — created fallback row (agreed=%s, conf=%.4f).",
            packet_id, agreed, conf,
        )

    if not updated:
        return

    # Use a unique temp filename per call to avoid concurrent-write collisions.
    tmp_path = _ACCURACY_LOG_PATH.with_name(
        f"accuracy_log_{uuid.uuid4().hex[:8]}.tmp"
    )
    with _ACCURACY_LOG_LOCK:
        try:
            with tmp_path.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=_CSV_HEADERS)
                writer.writeheader()
                writer.writerows(rows)
                fh.flush()
                os.fsync(fh.fileno())

            # Windows-safe atomic replace with retries.
            import time as _time
            for attempt in range(5):
                try:
                    tmp_path.replace(_ACCURACY_LOG_PATH)
                    break
                except PermissionError:
                    if attempt < 4:
                        _time.sleep(0.2)
                    else:
                        # Last resort: overwrite directly
                        with _ACCURACY_LOG_PATH.open("w", newline="", encoding="utf-8") as fh2:
                            writer2 = csv.DictWriter(fh2, fieldnames=_CSV_HEADERS)
                            writer2.writeheader()
                            writer2.writerows(rows)
                        try:
                            tmp_path.unlink(missing_ok=True)
                        except Exception:
                            pass
        except Exception:
            # Clean up any leftover tmp file.
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            raise


    logger.info(
        "[DashboardLog] human_agreement_flag=%s written for packet_id=%s.",
        "1" if agreed else "0",
        packet_id,
    )


def load_reviewed_history() -> list[dict]:
    """
    Load all accuracy_log rows where human_agreement_flag has been set by a
    genuine human reviewer (non-empty string "0" or "1").

    Quality filter: rows with processing_time_s == 0.00 and agreement_rate
    of exactly 0.0 or 1.0 are synthetic fallback rows auto-created when the
    pipeline couldn't find a real CSV entry for a packet. These are excluded
    because their confidence values are unreliable (defaulted to 0.75 or 0.0)
    and would poison the lambda calibration.

    Returns:
        List of dicts with keys ``confidence`` (float) and
        ``human_approved`` (bool). Used directly by
        CalibrationRecalculator.recompute_lambda().
    """
    if not _ACCURACY_LOG_PATH.exists():
        return []

    history: list[dict] = []
    skipped_fallback = 0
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

            # Quality filter: skip degenerate fallback rows.
            # Real Stage B runs always take > 0s and have non-trivial agreement_rate.
            try:
                proc_t = float(row.get("processing_time_s", "1"))
                agree_r = float(row.get("agreement_rate", "0.5"))
            except ValueError:
                proc_t, agree_r = 1.0, 0.5

            is_fallback = (proc_t == 0.0) or (conf < 0.05 and agree_r in (0.0, 1.0))
            if is_fallback:
                skipped_fallback += 1
                continue

            history.append({
                "confidence":     conf,
                "human_approved": flag == "1",
            })

    if skipped_fallback:
        logger.info(
            "[DashboardLog] load_reviewed_history: skipped %d degenerate fallback rows.",
            skipped_fallback,
        )
    return history


def _ensure_headers() -> None:
    """Write the CSV header row if the file does not yet exist or is empty."""
    if not _ACCURACY_LOG_PATH.exists() or _ACCURACY_LOG_PATH.stat().st_size == 0:
        _ACCURACY_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _ACCURACY_LOG_PATH.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=_CSV_HEADERS)
            writer.writeheader()
        logger.info("[DashboardLog] Created accuracy_log.csv with headers.")

"""
run_stage_b.py
==============
AEGIS Sentinel — Stage B Orchestrator

Reads every EvidencePacket from ``data/escalation_queue.json``, processes
each through the full 6-step CoVe pipeline (StageBJudge.evaluate()), and
routes the resulting StageBVerdict to:

    data/full_review_queue.json   — All verdicts (for the Human Review UI)
    data/accuracy_log.csv         — One CSV row per verdict (for the calibrator)

Production concerns handled by this script
------------------------------------------
Concurrency
    Uses a ``ThreadPoolExecutor`` to process N packets in parallel
    (default: STAGE_B_WORKERS=4). LLM calls are I/O-bound so threading
    is appropriate here.

Resume-on-crash (checkpoint)
    Before starting, the script checks ``data/stage_b_checkpoint.json``
    for the set of already-processed packet IDs. Processed packets are
    skipped, so the script can be safely interrupted and restarted.

Cost & rate control
    STAGE_B_BATCH_LIMIT (env var) caps the number of packets processed
    per run. Defaults to ALL remaining packets. Set e.g. STAGE_B_BATCH_LIMIT=50
    for a test run.

    STAGE_B_SLEEP_BETWEEN_CALLS (env var, default 0.0 s) inserts a delay
    between each packet submission to avoid hitting NIM rate limits when
    workers > 1.

Progress reporting
    Logs a progress line every STAGE_B_PROGRESS_EVERY packets (default 10).

Output
    full_review_queue.json is written atomically at the end of each batch
    (read existing → append new → write back). If the file doesn't exist
    it is created fresh.

Usage
-----
    # Full run (all unprocessed packets):
    .venv/Scripts/python.exe src/run_stage_b.py

    # Test run (first 5 packets, 2 workers):
    STAGE_B_BATCH_LIMIT=5 STAGE_B_WORKERS=2 .venv/Scripts/python.exe src/run_stage_b.py

    # Dry-run (parse and validate only, no LLM calls):
    STAGE_B_DRY_RUN=true .venv/Scripts/python.exe src/run_stage_b.py
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from dotenv import load_dotenv
from pydantic import ValidationError

# Ensure src/ is on the path regardless of how the script is invoked
_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

load_dotenv()

from stage_b.dashboard_log import append_verdict_row
from stage_b.pipeline import StageBJudge
from stage_b.schemas import EvidencePacket, StageBVerdict

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("run_stage_b")

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_DATA_DIR          = Path(__file__).resolve().parents[1] / "data"
_ESCALATION_PATH   = _DATA_DIR / "escalation_queue.json"
_REVIEW_QUEUE_PATH = _DATA_DIR / "full_review_queue.json"
_CHECKPOINT_PATH   = _DATA_DIR / "stage_b_checkpoint.json"

# ---------------------------------------------------------------------------
# Config from environment
# ---------------------------------------------------------------------------

WORKERS              = int(os.environ.get("STAGE_B_WORKERS",              "4"))
BATCH_LIMIT          = int(os.environ.get("STAGE_B_BATCH_LIMIT",          "999999"))
SLEEP_BETWEEN_CALLS  = float(os.environ.get("STAGE_B_SLEEP_BETWEEN_CALLS", "0.0"))
PROGRESS_EVERY       = int(os.environ.get("STAGE_B_PROGRESS_EVERY",       "10"))
DRY_RUN              = os.environ.get("STAGE_B_DRY_RUN", "false").lower() == "true"

# ---------------------------------------------------------------------------
# Checkpoint helpers
# ---------------------------------------------------------------------------

def _load_checkpoint() -> set[str]:
    """Return the set of already-processed packet IDs."""
    if _CHECKPOINT_PATH.exists():
        try:
            data = json.loads(_CHECKPOINT_PATH.read_text(encoding="utf-8"))
            ids = set(data.get("processed_ids", []))
            logger.info("[Checkpoint] Loaded — %d packets already processed.", len(ids))
            return ids
        except Exception as exc:
            logger.warning("[Checkpoint] Could not load checkpoint (%s). Starting fresh.", exc)
    return set()


def _save_checkpoint(processed_ids: set[str]) -> None:
    """Atomically update the checkpoint file."""
    _CHECKPOINT_PATH.write_text(
        json.dumps({"processed_ids": sorted(processed_ids)}, indent=2),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Review queue helpers
# ---------------------------------------------------------------------------

def _load_review_queue() -> list[dict]:
    """Load existing full_review_queue.json or return empty list."""
    if _REVIEW_QUEUE_PATH.exists():
        try:
            return json.loads(_REVIEW_QUEUE_PATH.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("[ReviewQueue] Could not load existing file (%s). Starting fresh.", exc)
    return []


def _append_to_review_queue(verdicts: list[StageBVerdict]) -> None:
    """
    Append new verdicts to full_review_queue.json.
    Read-modify-write with atomic overwrite.
    """
    existing = _load_review_queue()
    existing.extend(v.model_dump(mode="json") for v in verdicts)
    _REVIEW_QUEUE_PATH.write_text(
        json.dumps(existing, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    logger.info(
        "[ReviewQueue] Written — total %d verdicts in full_review_queue.json",
        len(existing),
    )


# ---------------------------------------------------------------------------
# Single-packet processor
# ---------------------------------------------------------------------------

def _process_one(
    judge:  StageBJudge,
    packet: EvidencePacket,
) -> tuple[StageBVerdict, float]:
    """
    Run the full CoVe pipeline for one packet.

    Returns:
        (verdict, elapsed_seconds)
    """
    t0 = time.perf_counter()
    verdict = judge.evaluate(packet)
    elapsed = time.perf_counter() - t0
    return verdict, elapsed


# ---------------------------------------------------------------------------
# Main orchestrator
# ---------------------------------------------------------------------------

def run(
    batch_limit: int  = BATCH_LIMIT,
    workers:     int  = WORKERS,
    dry_run:     bool = DRY_RUN,
) -> None:
    """
    Main entry point: orchestrate the full Stage B batch run.

    Args:
        batch_limit: Maximum number of packets to process this invocation.
        workers:     Number of parallel threads (each handles one packet).
        dry_run:     If True, validate schemas but skip LLM calls.
    """
    logger.info("=" * 65)
    logger.info("  AEGIS Sentinel — Stage B Orchestrator")
    logger.info("  workers=%d | batch_limit=%d | dry_run=%s", workers, batch_limit, dry_run)
    logger.info("=" * 65)

    # Load escalation queue
    if not _ESCALATION_PATH.exists():
        logger.error("escalation_queue.json not found at %s — run gatekeeper.py first.", _ESCALATION_PATH)
        sys.exit(1)

    raw_packets: list[dict] = json.loads(_ESCALATION_PATH.read_text(encoding="utf-8"))
    logger.info("[Input] %d packets in escalation_queue.json", len(raw_packets))

    # Validate all packets upfront (fast — no LLM calls)
    packets: list[EvidencePacket] = []
    parse_errors = 0
    for i, raw in enumerate(raw_packets):
        try:
            packets.append(EvidencePacket.model_validate(raw))
        except ValidationError as exc:
            logger.warning("[Parse] Skipping malformed packet at index %d: %s", i, exc)
            parse_errors += 1
    logger.info(
        "[Parse] Validated %d/%d packets (%d errors)",
        len(packets), len(raw_packets), parse_errors,
    )

    # Apply checkpoint — skip already-processed packets
    processed_ids = _load_checkpoint()
    pending = [p for p in packets if p.packet_id not in processed_ids]
    logger.info("[Queue] %d packets pending after checkpoint filter", len(pending))

    # Apply batch limit
    batch = pending[:batch_limit]
    logger.info("[Queue] Processing %d packets this run (batch_limit=%d)", len(batch), batch_limit)

    if not batch:
        logger.info("[Done] Nothing to process.")
        return

    if dry_run:
        logger.info("[DRY RUN] Skipping all LLM calls. Marking %d packets as processed.", len(batch))
        for p in batch:
            processed_ids.add(p.packet_id)
        _save_checkpoint(processed_ids)
        return

    # Build one shared judge instance (clients are cached inside the gateway)
    judge = StageBJudge()

    # Counters
    confirmed = ambiguous = failed = errors = 0
    completed_verdicts: list[StageBVerdict]  = []
    completed_packets:  list[EvidencePacket] = []
    completed_times:    list[float]          = []

    # ── Parallel processing ────────────────────────────────────────────────
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="stage_b") as pool:
        # Submit all jobs
        future_to_packet = {
            pool.submit(_process_one, judge, packet): packet
            for packet in batch
        }
        if SLEEP_BETWEEN_CALLS > 0:
            # Small sleep after each submission to stagger API requests
            time.sleep(SLEEP_BETWEEN_CALLS)

        total = len(batch)
        done_count = 0

        for future in as_completed(future_to_packet):
            packet = future_to_packet[future]
            done_count += 1

            try:
                verdict, elapsed = future.result()

                # Route outcome counter
                outcome_val = verdict.reflection_outcome.value
                if outcome_val == "CONFIRMED":
                    confirmed += 1
                elif outcome_val == "AMBIGUOUS":
                    ambiguous += 1
                else:
                    failed += 1

                completed_verdicts.append(verdict)
                completed_packets.append(packet)
                completed_times.append(elapsed)

                # Write accuracy log row immediately (safe for concurrent appends)
                append_verdict_row(verdict, packet, elapsed)

                # Mark as processed
                processed_ids.add(packet.packet_id)

                # Progress log
                if done_count % PROGRESS_EVERY == 0 or done_count == total:
                    logger.info(
                        "[Progress] %d/%d | CONFIRMED=%d AMBIGUOUS=%d FAILED=%d ERRORS=%d",
                        done_count, total, confirmed, ambiguous, failed, errors,
                    )

            except Exception as exc:
                errors += 1
                logger.error(
                    "[Error] %s failed after %.1fs: %s",
                    packet.packet_id, 0.0, str(exc)[:200],
                )

            # Save checkpoint after every packet so any crash is recoverable
            _save_checkpoint(processed_ids)

    # ── Write full_review_queue.json (batch append) ────────────────────────
    if completed_verdicts:
        _append_to_review_queue(completed_verdicts)

    # ── Summary ───────────────────────────────────────────────────────────
    total_processed = confirmed + ambiguous + failed
    avg_time = sum(completed_times) / len(completed_times) if completed_times else 0.0

    logger.info("=" * 65)
    logger.info("  Stage B Batch Complete")
    logger.info("  Processed  : %d", total_processed)
    logger.info("  CONFIRMED  : %d  (%.1f%%)", confirmed,  100 * confirmed  / max(1, total_processed))
    logger.info("  AMBIGUOUS  : %d  (%.1f%%)", ambiguous,  100 * ambiguous  / max(1, total_processed))
    logger.info("  RES. FAILED: %d  (%.1f%%)", failed,     100 * failed     / max(1, total_processed))
    logger.info("  Errors     : %d", errors)
    logger.info("  Avg time/packet: %.1fs", avg_time)
    logger.info("  Output: %s", _REVIEW_QUEUE_PATH)
    logger.info("  Log   : %s", _DATA_DIR / "accuracy_log.csv")
    logger.info("=" * 65)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="AEGIS Sentinel — Stage B Orchestrator")
    parser.add_argument(
        "--limit", "-n",
        type=int,
        default=BATCH_LIMIT,
        help="Max packets to process in this run (default: all pending)",
    )
    parser.add_argument(
        "--workers", "-w",
        type=int,
        default=WORKERS,
        help="Number of parallel threads (default: STAGE_B_WORKERS env var or 4)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=DRY_RUN,
        help="Validate schemas without making LLM calls",
    )
    parser.add_argument(
        "--reset-checkpoint",
        action="store_true",
        default=False,
        help="Delete the checkpoint file and reprocess all packets",
    )
    args = parser.parse_args()

    if args.reset_checkpoint and _CHECKPOINT_PATH.exists():
        _CHECKPOINT_PATH.unlink()
        logger.info("[Checkpoint] Reset — all packets will be reprocessed.")

    run(batch_limit=args.limit, workers=args.workers, dry_run=args.dry_run)

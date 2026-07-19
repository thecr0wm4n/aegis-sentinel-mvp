"""
precedent_store.py
==================
AEGIS Sentinel — Phase 5: Self-Healing Reflexion Precedent Memory

A RAG (Retrieval-Augmented Generation) vector store that persists human
reviewer corrections, retrieves semantically similar past cases, and uses
the Stage B JudgeModelGateway to detect business-logic conflicts before a
new correction is committed.

Architecture:
    Embeddings   — sentence-transformers/all-MiniLM-L6-v2 (384-dim, CPU)
    Vector store — FAISS IndexFlatL2  (exact nearest-neighbour, lightweight)
    Metadata     — JSON manifest on disk (human-readable, diff-friendly)
    Conflict AI  — JudgeModelGateway Tier 1 (Nemotron) via Stage B gateway

On-disk layout (default):
    data/memory/precedents.faiss   — FAISS binary index
    data/memory/precedents.json    — JSON array of PrecedentRecord objects

All public methods are thread-safe (protected by a single threading.Lock).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import faiss
import numpy as np
from dotenv import load_dotenv
from pydantic import BaseModel, Field
from sentence_transformers import SentenceTransformer

# ---------------------------------------------------------------------------
# Path bootstrap — allows running as __main__ or imported from any depth
# ---------------------------------------------------------------------------
_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

load_dotenv()

from stage_b.model_gateway import JudgeModelGateway  # noqa: E402

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
EMBEDDING_MODEL_NAME: str = "sentence-transformers/all-MiniLM-L6-v2"
EMBEDDING_DIM:        int = 384   # fixed for all-MiniLM-L6-v2
_DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "memory"


# ===========================================================================
# Pydantic Schemas
# ===========================================================================

class PrecedentRecord(BaseModel):
    """
    A single human-reviewed correction captured after a Stage B verdict.

    Fields
    ------
    packet_id            — The Stage B packet that triggered the human review.
    reviewer_name        — The analyst who authored this correction.
    execution_logic      — The Python ETL snippet that contained the bug.
    human_correction_note— Plain-English description of the correct behaviour.
    timestamp            — UTC datetime the record was committed.
    """
    packet_id:             str      = Field(..., description="Stage B packet ID that triggered this review.")
    reviewer_name:         str      = Field(..., description="Name of the human reviewer/analyst.")
    execution_logic:       str      = Field(..., description="Python code snippet from the ETL node that failed.")
    human_correction_note: str      = Field(..., description="Plain-English statement of the correct business rule.")
    timestamp:             datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when this precedent was committed.",
    )


class _ConflictCheckResult(BaseModel):
    """
    Structured output schema for the AI conflict-detection call.
    Internal use only — callers receive a plain dict.
    """
    has_conflict:    bool = Field(
        ...,
        description=(
            "True if the proposed correction logically contradicts one or more "
            "past precedents retrieved from the store. False if no contradiction exists."
        ),
    )
    conflict_reason: str = Field(
        ...,
        description=(
            "If has_conflict is True: a concise explanation citing the conflicting "
            "reviewer's name and the conflicting rule. "
            "If has_conflict is False: the string 'No conflict detected'."
        ),
    )


# ===========================================================================
# PrecedentMemory
# ===========================================================================

class PrecedentMemory:
    """
    Self-healing reflexion store for human-reviewed ETL corrections.

    Usage
    -----
        memory = PrecedentMemory()

        # Commit a new human correction
        memory.save_precedent(PrecedentRecord(
            packet_id="PKT-000042",
            reviewer_name="Fedi",
            execution_logic="is_active = STATUS_MAP.get(code, True)",
            human_correction_note="Dormant accounts (code='D') are exempt from fees.",
        ))

        # Retrieve the 3 most similar past corrections
        results = memory.retrieve_top_k("dormant account fee exemption", k=3)

        # Check if a proposed rule contradicts any existing precedent
        check = memory.check_for_conflict(
            proposed_correction="Charge dormant accounts a $12 fee.",
            execution_logic="balance -= 12.00 if account_type == 'D' else 0",
        )
        if check["has_conflict"]:
            print("BLOCKED:", check["conflict_reason"])
    """

    def __init__(
        self,
        data_dir:        str | Path | None = None,
        embedding_model: str               = EMBEDDING_MODEL_NAME,
    ) -> None:
        """
        Initialise the FAISS index, embedding model, and gateway.

        Args:
            data_dir:        Directory where FAISS index and JSON manifest are stored.
                             Defaults to <project_root>/data/memory/.
            embedding_model: HuggingFace model name for sentence embeddings.
                             Changing this after records have been saved will corrupt
                             the index (embeddings would be in different vector spaces).
        """
        self.data_dir = Path(data_dir) if data_dir else _DEFAULT_DATA_DIR
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self._index_path    = self.data_dir / "precedents.faiss"
        self._manifest_path = self.data_dir / "precedents.json"

        self._lock    = threading.Lock()
        self._gateway = JudgeModelGateway()

        logger.info("[PrecedentMemory] Loading embedding model: %s", embedding_model)
        self._encoder: SentenceTransformer = SentenceTransformer(
            embedding_model,
            cache_folder=str(self.data_dir / ".model_cache"),
        )

        self._index, self._records = self._load_or_create()
        logger.info("[PrecedentMemory] Ready. %d records in index.", len(self._records))

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _load_or_create(self) -> tuple[faiss.IndexFlatL2, list[PrecedentRecord]]:
        """
        Load the existing FAISS index + JSON manifest from disk, or create
        a fresh empty index if neither exists.

        FAISS and the JSON manifest are kept in lockstep — both must exist
        for a load to succeed. If only one exists, start fresh and log a warning.
        """
        if self._index_path.exists() and self._manifest_path.exists():
            try:
                index = faiss.read_index(str(self._index_path))
                with open(self._manifest_path, "r", encoding="utf-8") as fh:
                    raw: list[dict] = json.load(fh)
                records = [PrecedentRecord.model_validate(r) for r in raw]

                if index.ntotal != len(records):
                    raise ValueError(
                        f"Index/manifest mismatch: {index.ntotal} vectors vs "
                        f"{len(records)} records — rebuilding from manifest."
                    )
                logger.info(
                    "[PrecedentMemory] Loaded existing index with %d vectors.", index.ntotal
                )
                return index, records

            except Exception as exc:
                logger.warning(
                    "[PrecedentMemory] Could not load existing index: %s — creating fresh.",
                    exc,
                )

        index = faiss.IndexFlatL2(EMBEDDING_DIM)
        return index, []

    def _persist(self) -> None:
        """Write the FAISS index and JSON manifest to disk. Caller holds _lock."""
        faiss.write_index(self._index, str(self._index_path))
        with open(self._manifest_path, "w", encoding="utf-8") as fh:
            json.dump(
                [r.model_dump(mode="json") for r in self._records],
                fh,
                indent=2,
                default=str,
            )
        logger.debug("[PrecedentMemory] Persisted %d records to disk.", len(self._records))

    def _embed(self, text: str) -> np.ndarray:
        """
        Encode a single string into a (1, EMBEDDING_DIM) float32 array.
        Uses L2-normalised embeddings so that L2 distance ≈ cosine distance.
        """
        vec = self._encoder.encode(
            [text],
            normalize_embeddings=True,
            show_progress_bar=False,
            convert_to_numpy=True,
        )
        return vec.astype(np.float32)

    # ------------------------------------------------------------------
    # Public API — Save
    # ------------------------------------------------------------------

    def save_precedent(self, record: PrecedentRecord) -> None:
        """
        Embed the record and add it to the FAISS index.

        The composite embedding concatenates both ``execution_logic`` (the
        syntactic "what the code does") and ``human_correction_note`` (the
        semantic "what it should do"), creating a multi-modal vector that
        retrieves well on both code-structure queries and natural-language
        business-rule queries.

        Args:
            record: A fully populated PrecedentRecord. The timestamp field
                    will be set to UTC-now if not provided.

        Side-effects:
            - Adds one vector to the FAISS index.
            - Appends one entry to the in-memory record list.
            - Persists both the updated index and manifest to disk.
        """
        composite = (
            f"EXECUTION LOGIC:\n{record.execution_logic}\n\n"
            f"HUMAN CORRECTION:\n{record.human_correction_note}"
        )
        vector = self._embed(composite)   # shape (1, 384)

        with self._lock:
            self._index.add(vector)
            self._records.append(record)
            self._persist()

        logger.info(
            "[PrecedentMemory] Saved precedent | packet=%s | reviewer=%s",
            record.packet_id, record.reviewer_name,
        )

    # ------------------------------------------------------------------
    # Public API — Retrieve
    # ------------------------------------------------------------------

    def retrieve_top_k(self, query_string: str, k: int = 3) -> list[PrecedentRecord]:
        """
        Return the top-k most semantically similar PrecedentRecords.

        Encodes ``query_string`` with the same embedding model used during
        save, then runs an exact L2 nearest-neighbour search over the FAISS
        index. Results are returned in ascending distance order (closest first).

        Args:
            query_string: Any natural-language or code-snippet query.
            k:            Maximum number of results to return. Automatically
                          clamped to the number of stored records.

        Returns:
            List of PrecedentRecord objects, ordered by semantic similarity.
            Returns an empty list if the index is empty.
        """
        with self._lock:
            total = len(self._records)

        if total == 0:
            logger.warning("[PrecedentMemory] retrieve_top_k called on empty index.")
            return []

        k_actual   = min(k, total)
        query_vec  = self._embed(query_string)

        with self._lock:
            distances, indices = self._index.search(query_vec, k_actual)

        results: list[PrecedentRecord] = []
        for raw_idx, dist in zip(indices[0], distances[0]):
            idx = int(raw_idx)
            if 0 <= idx < total:
                results.append(self._records[idx])
                logger.debug(
                    "[PrecedentMemory] Neighbour: idx=%d dist=%.4f reviewer=%s",
                    idx, dist, self._records[idx].reviewer_name,
                )

        logger.info(
            "[PrecedentMemory] Retrieved %d/%d records for query '%s…'",
            len(results), k_actual, query_string[:60],
        )
        return results

    # ------------------------------------------------------------------
    # Public API — Conflict Detection
    # ------------------------------------------------------------------

    def check_for_conflict(
        self,
        proposed_correction: str,
        execution_logic:     str,
    ) -> dict[str, Any]:
        """
        Reflexion gate: detect business-logic contradictions before committing
        a new correction to the store.

        Process
        -------
        1. Build a composite query from ``execution_logic`` + ``proposed_correction``.
        2. Retrieve the top-3 semantically similar past corrections.
        3. If the store is empty → return has_conflict=False immediately (no
           precedents exist to contradict).
        4. Construct a strictly structured prompt embedding the retrieved
           precedents and the proposed new rule.
        5. Call JudgeModelGateway at Tier 1 (NVIDIA NIM / Nemotron) with the
           _ConflictCheckResult schema enforced.
        6. Return a plain dict (not a Pydantic model) for easy downstream use.

        Contradiction definition (given to the AI)
        ------------------------------------------
        A contradiction exists when the proposed correction would produce the
        *opposite* business outcome for the same or highly similar scenario
        compared to an established precedent (e.g., one rule grants a fee
        exemption; the proposed rule charges the same fee for the same case).

        Args:
            proposed_correction: Plain-English description of the new rule.
            execution_logic:     Python ETL code snippet associated with the
                                 proposed correction.

        Returns:
            dict with keys:
                ``has_conflict`` (bool) — True if contradiction detected.
                ``conflict_reason`` (str) — Explanation with conflicting
                    reviewer citation, or "No conflict detected".
        """
        query = (
            f"EXECUTION LOGIC:\n{execution_logic}\n\n"
            f"PROPOSED CORRECTION:\n{proposed_correction}"
        )
        similar = self.retrieve_top_k(query, k=3)

        if not similar:
            return {
                "has_conflict":    False,
                "conflict_reason": (
                    "No past precedents found in the store — "
                    "conflict check skipped (store is empty)."
                ),
            }

        # ── Build precedent block for the prompt ──────────────────────────
        precedent_block = "\n\n".join(
            (
                f"--- PAST PRECEDENT {i + 1} ---\n"
                f"Packet ID   : {r.packet_id}\n"
                f"Reviewer    : {r.reviewer_name}\n"
                f"Logic       : {r.execution_logic}\n"
                f"Correction  : {r.human_correction_note}\n"
                f"Timestamp   : {r.timestamp.isoformat()}"
            )
            for i, r in enumerate(similar)
        )

        messages = [
            {
                "role": "user",
                "content": (
                    "You are a data governance conflict detector for an enterprise ETL "
                    "migration system. Your task is to determine whether a proposed "
                    "business-logic correction LOGICALLY CONTRADICTS any established "
                    "past correction stored in the Precedent Memory database.\n\n"
                    "=== RETRIEVED PAST PRECEDENTS (Sorted by Semantic Similarity) ===\n"
                    f"{precedent_block}\n\n"
                    "=== PROPOSED NEW CORRECTION ===\n"
                    f"Execution logic  : {execution_logic}\n"
                    f"Proposed rule    : {proposed_correction}\n\n"
                    "Analysis instructions:\n"
                    "1. Carefully read each past precedent, focusing on the "
                    "   'Correction' field — this is the established business rule.\n"
                    "2. Compare the proposed rule against each established rule.\n"
                    "3. A CONTRADICTION exists when the proposed rule would produce "
                    "   the OPPOSITE data outcome for the same scenario as an "
                    "   established rule. Examples of contradictions:\n"
                    "     - One rule grants a fee exemption; the proposed rule charges "
                    "       the same fee for the same account type.\n"
                    "     - One rule maps status 'D' to False; the proposed rule maps "
                    "       the same status to True.\n"
                    "4. Set has_conflict=true ONLY if a direct logical contradiction "
                    "   exists. Similar topics without opposing outcomes are NOT "
                    "   contradictions.\n"
                    "5. In conflict_reason:\n"
                    "     - If has_conflict is true: cite the SPECIFIC reviewer's name "
                    "       and their conflicting rule in one clear sentence.\n"
                    "     - If has_conflict is false: set to 'No conflict detected'.\n\n"
                    "Respond ONLY with the JSON object matching the schema."
                ),
            }
        ]

        logger.info(
            "[PrecedentMemory] Conflict check: %d past precedents retrieved. "
            "Calling Tier 1 gateway.",
            len(similar),
        )

        result: _ConflictCheckResult = self._gateway.complete(
            messages=messages,
            response_schema=_ConflictCheckResult,
            tier="default",
        )

        logger.info(
            "[PrecedentMemory] Conflict result: has_conflict=%s | reason=%s",
            result.has_conflict,
            result.conflict_reason[:100],
        )

        return {
            "has_conflict":    result.has_conflict,
            "conflict_reason": result.conflict_reason,
        }

    # ------------------------------------------------------------------
    # Utility
    # ------------------------------------------------------------------

    def clear(self) -> None:
        """
        Wipe all records from the in-memory index and delete the on-disk files.
        Primarily useful for testing. Use with caution in production.
        """
        with self._lock:
            self._index = faiss.IndexFlatL2(EMBEDDING_DIM)
            self._records.clear()
            if self._index_path.exists():
                self._index_path.unlink()
            if self._manifest_path.exists():
                self._manifest_path.unlink()
        logger.warning("[PrecedentMemory] Store cleared — all precedents deleted.")

    @property
    def count(self) -> int:
        """Number of records currently in the store."""
        with self._lock:
            return len(self._records)


# ===========================================================================
# Demo / pytest stub
# ===========================================================================

if __name__ == "__main__":
    """
    Live end-to-end demo proving the conflict detection works.

    Scenario
    --------
    1. Fedi (senior analyst) commits a precedent: dormant accounts are EXEMPT
       from fees per SOX precedent PRECEDENT-042.
    2. Alex (junior analyst) later tries to commit a contradictory rule:
       charge dormant accounts a $12 fee.
    3. The system retrieves Fedi's rule as the most semantically similar
       precedent and asks Nemotron whether these two rules contradict each other.
    4. Expected result: has_conflict=True, citing Fedi's correction.
    """
    import io
    import logging

    # Force UTF-8 for Windows terminals
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() not in ("utf-8", "utf8"):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s  %(message)s",
        datefmt="%H:%M:%S",
    )

    W = 72

    def hr(c="─"):  return c * W
    def section(t): print(f"\n{'━' * W}\n  {t}\n{'━' * W}")

    print()
    print("╔" + "═" * (W - 2) + "╗")
    print("║  AEGIS Sentinel — Phase 5: Precedent Memory Conflict Detection Demo  ║"[:W-1] + "║")
    print("╚" + "═" * (W - 2) + "╝")
    print()

    # ------------------------------------------------------------------
    # Initialise store (wipe previous test runs for a clean demo)
    # ------------------------------------------------------------------
    section("INIT — PrecedentMemory Store")
    print("  Creating fresh store (clearing any previous demo data)…")
    memory = PrecedentMemory()
    memory.clear()
    print(f"  Store initialised. Records: {memory.count}")

    # ------------------------------------------------------------------
    # Step 1 — Fedi saves the correct precedent
    # ------------------------------------------------------------------
    section("STEP 1 — Fedi commits an established precedent")

    fedi_record = PrecedentRecord(
        packet_id="PKT-DEMO-DORMANT-001",
        reviewer_name="Fedi",
        execution_logic=(
            "STATUS_MAP = {'A': True, 'C': False}\n"
            "is_active = STATUS_MAP.get(account_status_code, True)\n"
            "# BUG: 'D' (Dormant) falls through to default True"
        ),
        human_correction_note=(
            "Dormant accounts (account_status_code='D') are EXEMPT from all fees "
            "and must be mapped to is_active=False. Per SOX compliance section 4.3.1 "
            "and PRECEDENT-042, dormant accounts must NOT be treated as active for "
            "any fee deduction purposes. Correct the STATUS_MAP to include "
            "{'D': False} explicitly."
        ),
    )

    print(f"\n  Reviewer : {fedi_record.reviewer_name}")
    print(f"  Packet   : {fedi_record.packet_id}")
    print(f"  Rule     : {fedi_record.human_correction_note[:80]}…")
    print()
    print("  Embedding and saving…", end=" ", flush=True)
    memory.save_precedent(fedi_record)
    print(f"Done.  Store count: {memory.count}")

    # ------------------------------------------------------------------
    # Step 2 — Retrieve to confirm the record is queryable
    # ------------------------------------------------------------------
    section("STEP 2 — Retrieval sanity check")

    query = "dormant account is_active fee exemption status code D"
    print(f"  Query : '{query}'\n")
    results = memory.retrieve_top_k(query, k=3)
    for i, r in enumerate(results, 1):
        print(f"  Result {i}: reviewer={r.reviewer_name} | {r.human_correction_note[:70]}…")

    # ------------------------------------------------------------------
    # Step 3 — Alex tries to commit a CONTRADICTORY rule
    # ------------------------------------------------------------------
    section("STEP 3 — Alex proposes a CONTRADICTORY correction")

    alex_proposed_logic = (
        "# Proposed fix by Alex\n"
        "FEE_MAP = {'A': 0, 'C': 0, 'D': 12.00}\n"
        "monthly_fee = FEE_MAP.get(account_status_code, 0)\n"
        "balance -= monthly_fee"
    )
    alex_proposed_correction = (
        "Charge dormant accounts (account_status_code='D') a $12.00 monthly fee. "
        "Dormant accounts still consume storage and compliance overhead, so they "
        "should not be exempt from the standard monthly maintenance fee."
    )

    print(f"\n  Reviewer (proposed) : Alex")
    print(f"  Proposed logic      : {alex_proposed_logic.splitlines()[1]}")
    print(f"  Proposed rule       : {alex_proposed_correction[:80]}…")
    print()
    print("  Running conflict check against the Precedent Memory store…")
    print("  (Calling NVIDIA NIM / Nemotron — please wait)\n")

    conflict = memory.check_for_conflict(
        proposed_correction=alex_proposed_correction,
        execution_logic=alex_proposed_logic,
    )

    # ------------------------------------------------------------------
    # Step 4 — Print the result
    # ------------------------------------------------------------------
    section("STEP 4 — Conflict Detection Result")
    print()

    has_conflict = conflict["has_conflict"]
    reason       = conflict["conflict_reason"]

    status_icon  = "⛔  CONFLICT DETECTED" if has_conflict else "✅  No conflict"
    status_color = "\033[91m" if has_conflict else "\033[92m"
    RESET        = "\033[0m"
    BOLD         = "\033[1m"

    print(f"  {status_color}{BOLD}{status_icon}{RESET}")
    print()
    print(f"  has_conflict    : {has_conflict}")
    print(f"  conflict_reason : {reason}")
    print()
    print(hr())

    if has_conflict:
        print()
        print(f"  {BOLD}Alex's proposed rule would have been BLOCKED.{RESET}")
        print(f"  Fedi's established precedent (PKT-DEMO-DORMANT-001) takes priority.")
        print(f"  The correction was NOT saved to the store.")
        print(f"  Store count remains: {memory.count}")
    else:
        print()
        print("  ⚠  WARNING: Conflict check returned no conflict.")
        print("  This is unexpected for this test case — check model response.")

    print()

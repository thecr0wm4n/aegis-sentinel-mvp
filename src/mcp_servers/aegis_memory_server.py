"""
aegis_memory_server.py
======================
AEGIS Sentinel — Phase 2: MCP Server for Precedent Memory

Wraps PrecedentMemory (memory/precedent_store.py) as a Model Context Protocol
server using FastMCP.  Exposes three tools that any MCP-compatible client
(Claude Desktop, Cursor, future A2A agents) can call:

  • retrieve_precedents  — semantic search over past human corrections
  • check_conflict       — reflexion gate: detect business-logic contradictions
  • save_precedent       — commit a new human-reviewed correction

Transport: stdio (default).  Claude Desktop launches this as a subprocess.

Run for development/inspection:
    fastmcp dev src/mcp_servers/aegis_memory_server.py

Run as a plain Python script (for subprocess mode):
    python src/mcp_servers/aegis_memory_server.py
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Path bootstrap — allows execution from any working directory
# ---------------------------------------------------------------------------
_SRC = Path(__file__).resolve().parent.parent   # …/src
_ROOT = _SRC.parent                             # …/aegis-sentinel-mvp

for _p in [str(_SRC), str(_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from dotenv import load_dotenv
load_dotenv(_ROOT / ".env")

# ---------------------------------------------------------------------------
# Logging — MUST write to stderr only; stdout is reserved for MCP JSON-RPC
# ---------------------------------------------------------------------------
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
)
logger = logging.getLogger("aegis.mcp.memory")

# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# FastMCP import (lightweight -- no stdout pollution)
# ---------------------------------------------------------------------------
import threading
from contextlib import asynccontextmanager
from fastmcp import FastMCP                                  # noqa: E402

# NOTE: PrecedentMemory (sentence_transformers + faiss) is imported lazily
# inside _get_memory() to avoid polluting stdout during the MCP handshake.

# ---------------------------------------------------------------------------
# Pre-warm pattern
# ---------------------------------------------------------------------------
_memory = None          # PrecedentMemory singleton
_prewarm_done = threading.Event()   # set when singleton is ready


def _get_memory():
    """Initialise (or return) the PrecedentMemory singleton.

    Importing sentence_transformers and faiss is deferred here so those
    libraries cannot print to stdout during the MCP handshake.
    """
    global _memory
    if _memory is None:
        logger.info("[MemoryServer] Importing PrecedentMemory (deferred)...")
        from memory.precedent_store import PrecedentMemory  # noqa: PLC0415
        logger.info("[MemoryServer] Initialising PrecedentMemory singleton...")
        _memory = PrecedentMemory()
        logger.info("[MemoryServer] PrecedentMemory ready.")
    return _memory


def _wait_for_memory():
    """Block until the pre-warm thread has finished (or init if not pre-warmed).

    Waits up to 120 seconds for the background thread that loads FAISS +
    sentence-transformers. After the first call this returns instantly because
    _prewarm_done stays set for the lifetime of the process.
    """
    if not _prewarm_done.wait(timeout=120):
        logger.warning(
            "[MemoryServer] Pre-warm timed out after 120 s -- trying anyway."
        )
    return _get_memory()


def _prewarm_worker():
    """Background thread: load PrecedentMemory right after the MCP handshake."""
    try:
        _get_memory()
        logger.info("[MemoryServer] Pre-warm complete -- memory ready for tool calls.")
    except Exception as exc:
        logger.error("[MemoryServer] Pre-warm failed: %s", exc)
    finally:
        _prewarm_done.set()   # always unblock waiting tools


@asynccontextmanager
async def lifespan(server: FastMCP):          # noqa: ARG001
    """FastMCP lifespan: kick off background pre-warm after handshake."""
    logger.info("[MemoryServer] Lifespan start -- launching pre-warm thread...")
    t = threading.Thread(target=_prewarm_worker, daemon=True, name="aegis-prewarm")
    t.start()
    yield
    logger.info("[MemoryServer] Lifespan end.")


# ---------------------------------------------------------------------------
# MCP Server definition
# ---------------------------------------------------------------------------
mcp = FastMCP(
    "aegis-memory",
    lifespan=lifespan,
    instructions=(
        "This server provides access to the AEGIS Sentinel Precedent Memory -- "
        "a FAISS vector store of human-reviewed ETL anomaly corrections. "
        "Use retrieve_precedents to find semantically similar past cases, "
        "check_conflict to detect business-logic contradictions before committing "
        "a new rule, and save_precedent to persist a new human-approved correction."
    ),
)


# ===========================================================================
# Tool 1 — retrieve_precedents
# ===========================================================================

@mcp.tool()
def retrieve_precedents(
    query: str,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """
    Search the AEGIS Precedent Memory for past human-reviewed ETL corrections
    that are semantically similar to the given query.

    Use this to surface relevant historical decisions before proposing a new
    anomaly resolution — for example, to check whether a similar account-status
    mapping bug was already handled, and how the human reviewer resolved it.

    Args:
        query:  Any natural-language or code-snippet description of the anomaly
                or correction you are investigating.
                Example: "dormant account is_active flag mapped incorrectly"
        top_k:  Maximum number of similar precedents to return (default 3, max 10).

    Returns:
        A list of precedent records, each containing:
          - packet_id:             The Stage B packet that triggered this review.
          - reviewer_name:         The analyst who authored the correction.
          - execution_logic:       The ETL Python snippet that contained the bug.
          - human_correction_note: Plain-English statement of the correct rule.
          - timestamp:             UTC ISO-8601 string when the record was committed.
        Returns an empty list if the memory store is empty.
    """
    top_k = min(max(1, top_k), 10)   # clamp to [1, 10]
    mem = _wait_for_memory()
    results = mem.retrieve_top_k(query, k=top_k)

    return [
        {
            "packet_id":             r.packet_id,
            "reviewer_name":         r.reviewer_name,
            "execution_logic":       r.execution_logic,
            "human_correction_note": r.human_correction_note,
            "timestamp":             r.timestamp.isoformat(),
        }
        for r in results
    ]


# ===========================================================================
# Tool 2 — check_conflict
# ===========================================================================

@mcp.tool()
def check_conflict(
    proposed_correction: str,
    execution_logic: str,
) -> dict[str, Any]:
    """
    Reflexion gate: detect whether a proposed ETL correction contradicts any
    existing precedent in the AEGIS memory store before committing it.

    How it works:
      1. Encodes the proposed correction + ETL snippet into a FAISS query.
      2. Retrieves the top-3 semantically similar past corrections.
      3. Calls the Tier 1 AI judge (Nemotron) to reason about contradictions.
      4. Returns a structured verdict.

    Use this before calling save_precedent — if has_conflict is True, do NOT
    save the new correction without first resolving the contradiction with the
    human analyst.

    Args:
        proposed_correction: Plain-English description of the new business rule
                             or correction being proposed.
                             Example: "Dormant accounts (ACCT_STAT_CD='D') should
                             always be mapped to is_active=False regardless of
                             legacy contract exceptions."
        execution_logic:     The Python ETL code snippet associated with the
                             proposed correction.
                             Example: "df['is_active'] = df['ACCT_STAT_CD'].map({'A': True, 'D': False})"

    Returns:
        A dict with:
          - has_conflict (bool):    True if the proposed correction contradicts
                                    an existing precedent.
          - conflict_reason (str):  If has_conflict is True, a concise explanation
                                    citing the conflicting reviewer and rule.
                                    If False: "No conflict detected".
    """
    mem = _wait_for_memory()
    result = mem.check_for_conflict(
        proposed_correction=proposed_correction,
        execution_logic=execution_logic,
    )
    return result


# ===========================================================================
# Tool 3 — save_precedent
# ===========================================================================

@mcp.tool()
def save_precedent(
    packet_id: str,
    reviewer_name: str,
    execution_logic: str,
    human_correction_note: str,
) -> dict[str, Any]:
    """
    Commit a new human-reviewed ETL correction to the AEGIS Precedent Memory.

    IMPORTANT: Call check_conflict first. Only call this tool after the human
    analyst has verified the correction does not contradict existing precedents,
    or has explicitly chosen to override a conflict.

    The correction is embedded using the all-MiniLM-L6-v2 sentence transformer
    and stored in the FAISS vector index so it can be retrieved by future
    semantic queries.

    Args:
        packet_id:             The Stage B packet ID that triggered this review
                               (e.g. "PKT-000001").
        reviewer_name:         Full name or username of the human analyst who
                               reviewed and approved this correction.
        execution_logic:       The Python ETL code snippet from the node that
                               contained the bug.
        human_correction_note: Plain-English statement of the correct business
                               rule — written as a complete sentence.
                               Example: "Dormant accounts with blank ACCT_STAT_CD
                               must always resolve to is_active=False per legacy
                               contract clause 7.4."

    Returns:
        A dict confirming the save:
          - status (str):       "saved"
          - packet_id (str):    Echo of the input packet_id.
          - reviewer_name (str): Echo of the input reviewer_name.
          - total_records (int): Total number of records now in the memory store.
    """
    mem = _wait_for_memory()
    from memory.precedent_store import PrecedentRecord  # noqa: PLC0415
    record = PrecedentRecord(
        packet_id=packet_id,
        reviewer_name=reviewer_name,
        execution_logic=execution_logic,
        human_correction_note=human_correction_note,
    )
    mem.save_precedent(record)

    total = len(mem._records)   # noqa: SLF001 — internal list, safe read
    logger.info(
        "[MemoryServer] Precedent saved | packet=%s reviewer=%s total=%d",
        packet_id, reviewer_name, total,
    )
    return {
        "status":        "saved",
        "packet_id":     packet_id,
        "reviewer_name": reviewer_name,
        "total_records": total,
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    logger.info("[MemoryServer] Starting AEGIS Memory MCP server (stdio transport)…")
    mcp.run()

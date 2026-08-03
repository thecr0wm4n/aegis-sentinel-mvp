"""
aegis_sandbox_server.py
=======================
AEGIS Sentinel — Phase 2: MCP Server for the ETL Execution Sandbox

Wraps evaluate_sandbox() (gatekeeper.py) as a Model Context Protocol server
using FastMCP.  Exposes one tool and one resource that any MCP-compatible
client (Claude Desktop, Cursor, future A2A agents) can use:

  • run_sandbox    (tool)     — Execute an ETL code snippet in the restricted
                               exec() namespace; returns {success, value, error}.
  • legacy_schema  (resource) — Returns the column names of legacy_db2_source.csv
                               so callers know what fields are available.

Sandbox security model (inherited from gatekeeper.py):
  - __builtins__ is a whitelist of safe builtins only (no open, import, eval, exec).
  - Only pd (pandas), math, and the supplied legacy_row dict are injected.
  - Any exception is caught and returned as a structured error — the server never crashes.

Transport: stdio (default).  Claude Desktop launches this as a subprocess.

Run for development/inspection:
    fastmcp dev src/mcp_servers/aegis_sandbox_server.py

Run as a plain Python script (for subprocess mode):
    python src/mcp_servers/aegis_sandbox_server.py
"""

from __future__ import annotations

import json
import logging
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
logger = logging.getLogger("aegis.mcp.sandbox")

# ---------------------------------------------------------------------------
# FastMCP + Gatekeeper imports
# ---------------------------------------------------------------------------
from fastmcp import FastMCP                          # noqa: E402
from gatekeeper import evaluate_sandbox              # noqa: E402

# ---------------------------------------------------------------------------
# Data paths
# ---------------------------------------------------------------------------
_LEGACY_CSV = _ROOT / "data" / "legacy_db2_source.csv"

# ---------------------------------------------------------------------------
# MCP Server definition
# ---------------------------------------------------------------------------
mcp = FastMCP(
    "aegis-sandbox",
    instructions=(
        "This server provides a safe, sandboxed Python execution environment for "
        "AEGIS Sentinel ETL anomaly analysis. Use run_sandbox to execute ETL code "
        "snippets against a legacy account row and verify the output value for a "
        "specific column. The sandbox has no file I/O, no imports, and no network "
        "access — only pandas, math, and safe builtins are available. "
        "Use the legacy_schema resource to discover what columns are available in "
        "the legacy source data before constructing a legacy_row."
    ),
)


# ===========================================================================
# Resource — legacy_schema
# ===========================================================================

@mcp.resource("aegis://legacy_schema")
def legacy_schema() -> str:
    """
    Returns the column names of the AEGIS Sentinel legacy DB2 source dataset
    as a JSON array of strings.

    Use this resource to discover what fields are available before constructing
    a legacy_row dict to pass to run_sandbox.

    If the legacy CSV file cannot be found, returns an explanatory message instead.
    """
    if not _LEGACY_CSV.exists():
        return json.dumps({
            "error": f"Legacy CSV not found at {_LEGACY_CSV}",
            "columns": [],
        })

    try:
        # Read only the header row — no need to load all data
        with _LEGACY_CSV.open(encoding="utf-8") as fh:
            header_line = fh.readline().strip()
        columns = [c.strip() for c in header_line.split(",")]
        return json.dumps({"columns": columns, "source": str(_LEGACY_CSV)})
    except Exception as exc:
        return json.dumps({"error": str(exc), "columns": []})


# ===========================================================================
# Tool — run_sandbox
# ===========================================================================

@mcp.tool()
def run_sandbox(
    execution_logic: str,
    legacy_row: dict[str, Any],
    column_flagged: str,
) -> dict[str, Any]:
    """
    Execute an ETL code snippet inside the AEGIS Sentinel restricted execution
    sandbox and return the value it produces for a specified column.

    This is the same sandbox used by Stage A (the Gatekeeper) to mathematically
    verify whether an ETL node reproduces an observed data anomaly.

    Sandbox constraints (for safety):
      - No file I/O (open, read, write are not available).
      - No imports (import, __import__ are blocked).
      - No eval, exec, compile, or globals access.
      - Only pandas (pd), math, and a safe whitelist of builtins are available.
      - The legacy_row dict is injected as a one-row pandas DataFrame named 'df'.
      - Any exception is caught and returned as a structured error.

    Args:
        execution_logic: A Python code string to execute. It should operate on
                         the variable 'df' (a one-row pandas DataFrame built from
                         legacy_row). It may mutate df columns in-place.
                         Example:
                           "STATUS_MAP = {'A': True, 'D': False}; "
                           "df['is_active'] = df['ACCT_STAT_CD'].map(STATUS_MAP)"
        legacy_row:      A dict of raw legacy field values for one account, e.g.:
                           {"ACCT_STAT_CD": "D", "BAL_AMT": 1500.00, "CUST_ID": "ACC-001"}
                         Use the legacy_schema resource to discover available columns.
        column_flagged:  The name of the column whose output value you want to
                         extract after execution_logic runs, e.g. "is_active".

    Returns:
        A dict with:
          - success (bool):  True if execution completed without error.
          - value (Any):     The scalar value produced for column_flagged,
                             or null on failure.
          - error (str):     Exception message if success is False, else "".
    """
    logger.info(
        "[SandboxServer] run_sandbox | column=%s | logic_len=%d chars",
        column_flagged, len(execution_logic),
    )
    result = evaluate_sandbox(
        execution_logic=execution_logic,
        legacy_row=legacy_row,
        column_flagged=column_flagged,
    )
    logger.info(
        "[SandboxServer] result | success=%s | value=%s | error=%s",
        result.get("success"), result.get("value"), result.get("error") or "(none)",
    )
    return result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    logger.info("[SandboxServer] Starting AEGIS Sandbox MCP server (stdio transport)…")
    mcp.run()

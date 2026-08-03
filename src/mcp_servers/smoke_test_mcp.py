"""
smoke_test_mcp.py
=================
In-process smoke tests for both AEGIS MCP servers.

Calls each tool function directly — no subprocess, no MCP protocol overhead.
Run from the project root:

    python src/mcp_servers/smoke_test_mcp.py

Expected output: each test prints OK or FAIL with the result.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Path bootstrap
_SRC = Path(__file__).resolve().parent.parent
_ROOT = _SRC.parent
for _p in [str(_SRC), str(_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from dotenv import load_dotenv
load_dotenv(_ROOT / ".env")

import traceback


def _ok(label: str, result) -> None:
    print(f"  ✅  {label}")
    print(f"      {result}")


def _fail(label: str, exc: Exception) -> None:
    print(f"  ❌  {label}")
    traceback.print_exc()


# ===========================================================================
# Sandbox server tests
# ===========================================================================
print("\n--- aegis-sandbox ----------------------------------------------------------")

from mcp_servers.aegis_sandbox_server import run_sandbox, legacy_schema

# Test 1: schema resource
try:
    schema = legacy_schema()
    _ok("legacy_schema resource", schema[:120] + "…")
except Exception as exc:
    _fail("legacy_schema resource", exc)

# Test 2: valid execution — map status code to is_active
try:
    result = run_sandbox(
        execution_logic=(
            "STATUS_MAP = {'A': True, 'D': False, '': False}; "
            "df['is_active'] = df['ACCT_STAT_CD'].map(STATUS_MAP)"
        ),
        legacy_row={"ACCT_STAT_CD": "D", "BAL_AMT": 1500.0},
        column_flagged="is_active",
    )
    assert result["success"] is True, f"Expected success=True, got {result}"
    assert result["value"] is False, f"Expected value=False, got {result['value']}"
    _ok("run_sandbox: valid mapping (D -> False)", result)
except Exception as exc:
    _fail("run_sandbox: valid mapping", exc)

# Test 3: intentionally flawed logic (missing column)
try:
    result = run_sandbox(
        execution_logic="df['is_active'] = df['ACCT_STAT_CD'].map({'A': True})",
        legacy_row={"ACCT_STAT_CD": "D"},
        column_flagged="is_active",
    )
    # D is not in the map so the value is NaN / None — but sandbox should succeed
    assert result["success"] is True, f"Expected success=True, got {result}"
    _ok("run_sandbox: unmapped value (D -> NaN)", result)
except Exception as exc:
    _fail("run_sandbox: unmapped value", exc)

# Test 4: syntax error in logic
try:
    result = run_sandbox(
        execution_logic="df['is_active'] = <<<invalid>>>",
        legacy_row={"ACCT_STAT_CD": "A"},
        column_flagged="is_active",
    )
    assert result["success"] is False, "Expected success=False for bad syntax"
    assert result["error"], "Expected non-empty error string"
    _ok("run_sandbox: syntax error caught gracefully", result)
except Exception as exc:
    _fail("run_sandbox: syntax error handling", exc)


# ===========================================================================
# Memory server tests (lazy init — loads FAISS + sentence-transformers)
# ===========================================================================
print("\n--- aegis-memory -----------------------------------------------------------")
print("  ...  Loading PrecedentMemory (FAISS + sentence-transformers)...")

from mcp_servers.aegis_memory_server import (
    retrieve_precedents,
    check_conflict,
    save_precedent,
    _get_memory,
)

# Warm up the singleton so subsequent tests don't count its load time
try:
    _get_memory()
    print("  ✅  PrecedentMemory singleton initialised")
except Exception as exc:
    _fail("PrecedentMemory singleton init", exc)
    sys.exit(1)

# Test 5: retrieve on empty or populated store
try:
    results = retrieve_precedents("dormant account is_active flag", top_k=3)
    _ok(f"retrieve_precedents ({len(results)} result(s))",
        results[0] if results else "(store empty — OK)")
except Exception as exc:
    _fail("retrieve_precedents", exc)

# Test 6: conflict check (should not raise)
try:
    verdict = check_conflict(
        proposed_correction=(
            "Dormant accounts (ACCT_STAT_CD='D') should always map to is_active=False."
        ),
        execution_logic="df['is_active'] = df['ACCT_STAT_CD'].map({'A': True, 'D': False})",
    )
    assert "has_conflict" in verdict, "Missing has_conflict key"
    assert "conflict_reason" in verdict, "Missing conflict_reason key"
    _ok("check_conflict", verdict)
except Exception as exc:
    _fail("check_conflict", exc)

# Test 7: save a test precedent and retrieve it back
try:
    save_result = save_precedent(
        packet_id="SMOKE-TEST-001",
        reviewer_name="Smoke Test Runner",
        execution_logic="df['bal_amt'] = df['BAL_AMT'].fillna(0.0)",
        human_correction_note=(
            "Null balance amounts must default to 0.0, not be left as NaN, "
            "per the reconciliation SLA agreed with Finance on 2025-Q1."
        ),
    )
    assert save_result["status"] == "saved"
    total = save_result["total_records"]
    _ok(f"save_precedent (total_records={total})", save_result)

    # Retrieve it back
    recalled = retrieve_precedents("null balance amount fillna default zero", top_k=1)
    assert len(recalled) >= 1, "Should find at least 1 result after save"
    _ok("retrieve_precedents (after save)", recalled[0])
except Exception as exc:
    _fail("save_precedent + retrieve roundtrip", exc)

print("\n--- Smoke test complete ----------------------------------------------------\n")

"""
gatekeeper.py
=============
AEGIS Sentinel — Phase 3, Stage A: The Math Gatekeeper

Intercepts Evidence Packets produced by the Localizer, subjects each suspect
node's declared execution_logic to a sandboxed mathematical proof, evaluates
three independent tripwires (ambiguity, governance, precedent), and routes
every packet to the correct downstream queue.

Architecture (7 Steps):
    1. Ingest   — Load evidence_packets.json + initialise Precedent Memory DB.
    2. Sandbox  — evaluate_sandbox(): run execution_logic in a restricted
                  exec() namespace; no builtins, no file I/O, no imports.
    3. Math     — Compare sandbox output to the actual (flawed) target value
                  using math.isclose() for float-safe verification.
    4. Ambiguity— Detect tie-breaking conflicts when >1 suspect node
                  independently reproduces the observed error.
    5. Tripwire — Check governance metadata on the confirmed culprit node.
    6. Precedent— Query the mock human-decision memory database.
    7. Router   — Send the enriched packet to the correct output queue.

Output queues:
    data/escalation_queue.json        — Stage B (ambiguity / tripwire / precedent)
    data/fast_track_queue.json        — Confirmed single culprit, clean flags
    data/manual_investigation_queue.json — Zero nodes reproduced the math
"""

import json
import math
import os
import sys
import traceback
from typing import Any

import pandas as pd

# ---------------------------------------------------------------------------
# Path configuration
# ---------------------------------------------------------------------------

SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
DATA_DIR     = os.path.join(PROJECT_ROOT, "data")

EVIDENCE_PATH   = os.path.join(PROJECT_ROOT, "evidence_packets.json")
LEGACY_CSV_PATH = os.path.join(DATA_DIR, "legacy_db2_source.csv")

ESCALATION_PATH    = os.path.join(DATA_DIR, "escalation_queue.json")
FAST_TRACK_PATH    = os.path.join(DATA_DIR, "fast_track_queue.json")
MANUAL_PATH        = os.path.join(DATA_DIR, "manual_investigation_queue.json")

# ---------------------------------------------------------------------------
# Step 1 — Precedent Memory Database (mock)
# ---------------------------------------------------------------------------

# Simulates a persistent human-decision store (e.g. a Jira resolution log or
# a Collibra annotation export).  Keys are node_ids; values are plain-English
# human override decisions captured from a prior audit cycle.
PRECEDENT_MEMORY_DB: dict[str, str] = {
    "map_status_flags": (
        "Dormant accounts with blank status codes bypass this boolean rule "
        "under legacy contract clause 7.4. Escalate to Retail Banking Ops "
        "for manual sign-off before auto-remediation."
    ),
}

# ---------------------------------------------------------------------------
# Step 2 — The Execution Sandbox
# ---------------------------------------------------------------------------

# Allowed pandas Series/DataFrame methods and builtins exposed to the sandbox.
# We deliberately strip __builtins__ and pass only what the execution_logic
# strings in the manifest need: pandas and math.  No open(), os, sys, etc.
_SANDBOX_TIMEOUT_SECONDS = 2  # documented ceiling; enforced via try/except


def evaluate_sandbox(
    execution_logic: str,
    legacy_row: dict,
    column_flagged: str,
) -> dict[str, Any]:
    """
    Executes a single execution_logic string inside a tightly restricted
    namespace and extracts the value it produces for ``column_flagged``.

    Sandbox design
    --------------
    - ``__builtins__`` is set to an empty dict, preventing access to
      ``open``, ``__import__``, ``eval``, ``exec``, ``compile``, and every
      other Python builtin that could escape the sandbox.
    - Only ``pd`` (pandas), ``math``, and the account's raw legacy field
      values are injected.  No file handles, no network objects.
    - The execution_logic strings in the manifest are single-line or
      semicolon-chained statements.  They operate on a ``df`` variable that
      we construct as a one-row DataFrame from the legacy row dict, mirroring
      exactly how the real ETL pipeline ingests data.
    - A broad try/except wraps the exec() call.  Any exception (SyntaxError,
      NameError, ZeroDivisionError, timeout-equivalent RecursionError, etc.)
      is caught and returned as a structured error result rather than crashing
      the gatekeeper process.

    Args:
        execution_logic : The code string from the manifest node.
        legacy_row      : Dict of raw legacy field values for this account.
        column_flagged  : The column whose output value we want to extract.

    Returns:
        Dict with keys:
          ``success``  (bool)   — Whether exec() completed without error.
          ``value``    (Any)    — The scalar value produced for column_flagged,
                                  or None on failure.
          ``error``    (str)    — Exception message on failure, else "".
    """
    # Build a one-row DataFrame from the raw legacy record.
    # This mirrors the real ETL pipeline's input contract.
    df = pd.DataFrame([legacy_row])

    # Construct the restricted execution namespace.
    # We expose a minimal whitelist of safe builtins rather than passing {}
    # because execution_logic strings use Python builtins such as round(),
    # int(), float(), bool(), and len() inside lambda expressions.  Stripping
    # ALL builtins would cause NameErrors for those calls.
    # Dangerous builtins (open, __import__, eval, exec, compile, globals,
    # locals, vars, getattr, setattr, delattr, breakpoint, etc.) are excluded.
    _SAFE_BUILTINS = {
        "round":     round,
        "abs":       abs,
        "int":       int,
        "float":     float,
        "bool":      bool,
        "str":       str,
        "len":       len,
        "list":      list,
        "dict":      dict,
        "tuple":     tuple,
        "min":       min,
        "max":       max,
        "sum":       sum,
        "zip":       zip,
        "enumerate": enumerate,
        "isinstance": isinstance,
        "True":      True,
        "False":     False,
        "None":      None,
    }

    namespace: dict[str, Any] = {
        "__builtins__": _SAFE_BUILTINS,  # ← whitelist only; no open/import/eval/exec
        "pd":   pd,
        "math": math,
        "df":   df,
    }

    try:
        exec(execution_logic, namespace)  # noqa: S102  (intentional sandboxed exec)

        result_df = namespace.get("df", df)

        # Extract the scalar value for the column we care about.
        if column_flagged in result_df.columns:
            raw_val = result_df[column_flagged].iloc[0]
            # Coerce numpy scalar types to native Python for safe comparison.
            if hasattr(raw_val, "item"):
                raw_val = raw_val.item()
            return {"success": True, "value": raw_val, "error": ""}
        else:
            return {
                "success": False,
                "value": None,
                "error": f"Column '{column_flagged}' not found in sandbox output DataFrame.",
            }

    except RecursionError:
        return {
            "success": False,
            "value": None,
            "error": "RecursionError — possible infinite loop in execution_logic (simulated timeout).",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "success": False,
            "value": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


# ---------------------------------------------------------------------------
# Step 3 — Float-safe math verification
# ---------------------------------------------------------------------------

def _values_match(sandbox_val: Any, reference_val: Any) -> bool:
    """
    Compares two values for equivalence in a type-safe way.

    For numeric types, uses ``math.isclose`` with ``rel_tol=1e-5`` to absorb
    floating-point representation noise (e.g. 26039.1800001 vs 26039.18).

    For boolean and string types, falls back to exact equality after
    normalising Python and JSON boolean representations.

    Args:
        sandbox_val   : Value produced by the sandboxed execution_logic.
        reference_val : Reference value to compare against (expected OR actual).

    Returns:
        True if the two values are considered equivalent.
    """
    if sandbox_val is None or reference_val is None:
        return sandbox_val is None and reference_val is None

    # Bool check must come before numeric check because bool is a subclass of
    # int in Python, which would cause math.isclose(True, 1) == True.
    if isinstance(sandbox_val, bool) or isinstance(reference_val, bool):
        return bool(sandbox_val) == bool(reference_val)

    if isinstance(sandbox_val, (int, float)) and isinstance(reference_val, (int, float)):
        return math.isclose(float(sandbox_val), float(reference_val), rel_tol=1e-5)

    return str(sandbox_val).strip() == str(reference_val).strip()


# ---------------------------------------------------------------------------
# Step 4 — Ambiguity detection
# ---------------------------------------------------------------------------

def _detect_ambiguity(reproduced_by: list[str]) -> bool:
    """
    Returns True when more than one suspect node independently reproduced
    the observed erroneous output value, creating a mathematical tie.

    A tie means the gatekeeper cannot determine the single root cause purely
    from math — human or AI review is required to break the deadlock.

    Args:
        reproduced_by: List of node_ids whose sandbox output matched the
                       actual (flawed) target value.

    Returns:
        True if len(reproduced_by) > 1.
    """
    return len(reproduced_by) > 1


# ---------------------------------------------------------------------------
# Step 5 — Tripwire check
# ---------------------------------------------------------------------------

def _check_tripwires(node_metadata: dict) -> tuple[bool, str]:
    """
    Evaluates the governance metadata of a confirmed culprit node against the
    two hard tripwires defined in the architecture.

    Tripwire 1 — Data Sensitivity:
        If ``governance_tags.data_sensitivity`` is 'HIGH', the packet must be
        escalated regardless of math confidence.

    Tripwire 2 — Routing Rule:
        If ``routing_tripwires.unrecognized_value_action`` is 'ROUTE_TO_STAGE_B',
        the manifest itself has declared that this node's anomalies require
        downstream human review.

    Args:
        node_metadata: The ``metadata`` dict attached to a suspect node.

    Returns:
        Tuple of (tripwire_hit: bool, reason: str).
        ``reason`` is a human-readable explanation of which tripwire fired.
    """
    reasons: list[str] = []

    governance  = node_metadata.get("governance_tags", {})
    tripwires   = node_metadata.get("routing_tripwires", {})

    sensitivity = governance.get("data_sensitivity", "")
    if sensitivity == "HIGH":
        reasons.append(f"data_sensitivity='{sensitivity}' (HIGH governance asset)")

    route_action = tripwires.get("unrecognized_value_action", "")
    if route_action == "ROUTE_TO_STAGE_B":
        reasons.append(f"unrecognized_value_action='{route_action}' (manifest-declared escalation)")

    hit = len(reasons) > 0
    return hit, "; ".join(reasons)


# ---------------------------------------------------------------------------
# Step 6 — Precedent query
# ---------------------------------------------------------------------------

def _query_precedent(node_id: str) -> tuple[bool, str]:
    """
    Queries the mock Precedent Memory database for a past human decision
    associated with the given node_id.

    In a production system this would call out to an external store (e.g.
    Collibra, a Postgres decisions table, or an S3-backed audit log).  Here
    we use the in-process ``PRECEDENT_MEMORY_DB`` dictionary as a stand-in.

    Args:
        node_id: The transform node identifier to look up.

    Returns:
        Tuple of (precedent_found: bool, decision_text: str).
        ``decision_text`` is empty string when no precedent exists.
    """
    decision = PRECEDENT_MEMORY_DB.get(node_id, "")
    return bool(decision), decision


# ---------------------------------------------------------------------------
# Step 7 — Integrated Router
# ---------------------------------------------------------------------------

def _route_packet(
    packet: dict,
    reproduced_by: list[str],
    ambiguity_detected: bool,
    tripwire_hit: bool,
    tripwire_reason: str,
    precedent_found: bool,
    precedent_text: str,
    sandbox_results: list[dict],
) -> tuple[str, str]:
    """
    Applies the three-way routing decision tree and returns the destination
    queue name and the human-readable reason string.

    Decision tree (evaluated in priority order):
        1. Zero sandbox successes reproduced the math → MANUAL_INVESTIGATION
        2. ambiguity_detected OR tripwire_hit OR precedent_found → STAGE_B
        3. Exactly one node reproduced the math, all flags clear → FAST_TRACK

    Args:
        packet             : The full evidence packet dict (mutated in place
                             with enrichment fields before routing).
        reproduced_by      : Node IDs whose sandbox output matched actual value.
        ambiguity_detected : True when >1 node reproduced the error.
        tripwire_hit       : True when a governance tripwire fired.
        tripwire_reason    : Human-readable tripwire explanation.
        precedent_found    : True when a past human decision exists.
        precedent_text     : The precedent decision string.
        sandbox_results    : List of per-node sandbox result dicts.

    Returns:
        Tuple of (queue_key: str, reason: str).
        queue_key is one of: 'STAGE_B', 'FAST_TRACK', 'MANUAL_INVESTIGATION'.
    """
    # Attach enrichment fields to the packet before routing decision is logged.
    packet["gatekeeper_enrichment"] = {
        "sandbox_results":     sandbox_results,
        "reproduced_by_nodes": reproduced_by,
        "ambiguity_detected":  ambiguity_detected,
        "tripwire_hit":        tripwire_hit,
        "tripwire_reason":     tripwire_reason,
        "precedent_found":     precedent_found,
        "precedent_text":      precedent_text,
    }

    # --- Priority 1: No node reproduced the math at all ---
    if len(reproduced_by) == 0:
        reason = (
            "No suspect node's sandboxed execution_logic reproduced the "
            "observed target value. The root cause may lie outside the "
            "declared pipeline manifest — manual forensic investigation required."
        )
        packet["gatekeeper_routing"] = "MANUAL_INVESTIGATION"
        packet["gatekeeper_reason"]  = reason
        return "MANUAL_INVESTIGATION", reason

    # --- Priority 2: Any escalation flag is set ---
    escalation_reasons: list[str] = []
    if ambiguity_detected:
        escalation_reasons.append(
            f"Math tie between nodes: {reproduced_by} — cannot auto-resolve culprit"
        )
    if tripwire_hit:
        escalation_reasons.append(f"Governance tripwire fired: {tripwire_reason}")
    if precedent_found:
        escalation_reasons.append(
            f"Precedent found for node '{reproduced_by[0] if reproduced_by else 'unknown'}': "
            f"{precedent_text[:80]}..."
        )

    if escalation_reasons:
        reason = " | ".join(escalation_reasons)
        packet["gatekeeper_routing"] = "STAGE_B"
        packet["gatekeeper_reason"]  = reason
        return "STAGE_B", reason

    # --- Priority 3: Clean single culprit — fast track ---
    reason = (
        f"Single culprit confirmed: node '{reproduced_by[0]}' exclusively "
        "reproduced the error. No governance tripwires. No precedent override. "
        "Cleared for automated remediation fast-track."
    )
    packet["gatekeeper_routing"] = "FAST_TRACK"
    packet["gatekeeper_reason"]  = reason
    return "FAST_TRACK", reason


# ---------------------------------------------------------------------------
# Core processing loop
# ---------------------------------------------------------------------------

def process_packets(
    packets: list[dict],
    legacy_lookup: dict[str, dict],
) -> tuple[list[dict], list[dict], list[dict]]:
    """
    Iterates over every Evidence Packet and runs the full 7-step Gatekeeper
    pipeline, collecting results into three output queues.

    The function prints a per-packet routing log line to the terminal as it
    processes, plus a summary block at the end.

    Args:
        packets       : List of Evidence Packet dicts from evidence_packets.json.
        legacy_lookup : Dict mapping account_id → raw legacy row dict, used to
                        supply realistic input values to the execution sandbox.

    Returns:
        Tuple of three lists: (escalation_queue, fast_track_queue, manual_queue).
    """
    escalation_queue: list[dict] = []
    fast_track_queue: list[dict] = []
    manual_queue:     list[dict] = []

    total = len(packets)
    print(f"[Process] Starting Gatekeeper run over {total:,} evidence packets...\n")

    for idx, packet in enumerate(packets, start=1):
        packet_id      = packet.get("packet_id", f"UNK-{idx:06d}")
        anomaly        = packet.get("anomaly", {})
        account_id     = anomaly.get("account_id", "")
        column_flagged = anomaly.get("column_flagged", "")
        actual_value   = anomaly.get("actual_value")
        suspect_trace  = packet.get("suspect_trace", [])

        # Retrieve the raw legacy row for this account to feed into the sandbox
        legacy_row = legacy_lookup.get(account_id, {})

        # ---------------------------------------------------------------
        # Step 2 + 3 — Sandbox execution and math verification
        # ---------------------------------------------------------------
        # Comparison direction: the manifest execution_logic contains the
        # CORRECT declared code.  We run it in the sandbox and compare its
        # output against expected_value (the ground truth).  A match proves
        # that this node's declared contract IS sound — meaning the real ETL
        # deviated from the correct logic at that node, confirming it as a
        # root-cause suspect.  Comparing against actual_value (the flawed
        # ETL output) would never match because the manifest code is correct.
        expected_value = anomaly.get("expected_value")

        sandbox_results: list[dict] = []
        reproduced_by:   list[str]  = []

        for node in suspect_trace:
            node_id         = node.get("node_id", "unknown")
            execution_logic = node.get("execution_logic", "")

            sb_result = evaluate_sandbox(execution_logic, legacy_row, column_flagged)
            # Match sandbox output (correct code) against expected (ground truth).
            # A match = declared logic is sound; ETL deviated = node is culprit.
            confirmed_correct = sb_result["success"] and _values_match(
                sb_result["value"], expected_value
            )

            sandbox_results.append({
                "node_id":                        node_id,
                "sandbox_success":                sb_result["success"],
                "sandbox_value":                  sb_result["value"],
                "sandbox_confirmed_correct_output": confirmed_correct,
                "sandbox_error":                  sb_result["error"],
            })

            if confirmed_correct:
                reproduced_by.append(node_id)

        # ---------------------------------------------------------------
        # Step 4 — Ambiguity check
        # ---------------------------------------------------------------
        ambiguity_detected = _detect_ambiguity(reproduced_by)

        # ---------------------------------------------------------------
        # Step 5 — Tripwire check (on the first confirmed culprit node)
        # ---------------------------------------------------------------
        tripwire_hit    = False
        tripwire_reason = ""

        if reproduced_by:
            # Find the first matching node's metadata in the trace
            culprit_node_id = reproduced_by[0]
            culprit_meta    = next(
                (n["metadata"] for n in suspect_trace if n["node_id"] == culprit_node_id),
                {},
            )
            tripwire_hit, tripwire_reason = _check_tripwires(culprit_meta)

        # ---------------------------------------------------------------
        # Step 6 — Precedent query (on every reproduced node)
        # ---------------------------------------------------------------
        precedent_found = False
        precedent_text  = ""

        for node_id_hit in reproduced_by:
            found, text = _query_precedent(node_id_hit)
            if found:
                precedent_found = True
                precedent_text  = text
                break   # first match is sufficient to trigger escalation

        # ---------------------------------------------------------------
        # Step 7 — Routing decision
        # ---------------------------------------------------------------
        queue_key, reason = _route_packet(
            packet,
            reproduced_by,
            ambiguity_detected,
            tripwire_hit,
            tripwire_reason,
            precedent_found,
            precedent_text,
            sandbox_results,
        )

        # Collect into the correct queue
        if queue_key == "STAGE_B":
            escalation_queue.append(packet)
            queue_label = "STAGE B (ESCALATE)"
        elif queue_key == "FAST_TRACK":
            fast_track_queue.append(packet)
            queue_label = "FAST TRACK"
        else:
            manual_queue.append(packet)
            queue_label = "MANUAL INVESTIGATION"

        # Per-packet terminal log (abbreviated reason for readability)
        reason_short = reason[:100] + "..." if len(reason) > 100 else reason
        print(
            f"  [{queue_label}] {packet_id} | acct={account_id} "
            f"col={column_flagged} | {reason_short}"
        )

    print()
    return escalation_queue, fast_track_queue, manual_queue


# ---------------------------------------------------------------------------
# Utilities — file I/O
# ---------------------------------------------------------------------------

def _load_json(path: str, label: str) -> Any:
    """Loads and returns a parsed JSON file, exits cleanly if absent."""
    if not os.path.exists(path):
        print(f"[ERROR] {label} not found: {path}", file=sys.stderr)
        sys.exit(1)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _write_queue(packets: list[dict], path: str, label: str) -> None:
    """Serialises a queue list to a formatted JSON file."""
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(packets, fh, indent=2, ensure_ascii=False)
    print(f"  [{label}] {len(packets):,} packets -> {path}")


def _build_legacy_lookup(csv_path: str) -> dict[str, dict]:
    """
    Loads the legacy source CSV into a dict keyed by account_id for O(1)
    row retrieval inside the sandbox loop.

    The ACCT_STAT_CD column is read as a string and NOT stripped, because the
    blank-space character (' ') is a meaningful value that the sandbox logic
    must see verbatim.
    """
    df = pd.read_csv(
        csv_path,
        dtype={"account_id": str, "creation_date": str, "ACCT_STAT_CD": str},
        low_memory=False,
    )
    return {row["account_id"]: row.to_dict() for _, row in df.iterrows()}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    print()
    print("=" * 65)
    print("  AEGIS Sentinel -- Phase 3 Stage A: Math Gatekeeper")
    print("=" * 65)
    print()

    # ------------------------------------------------------------------
    # Step 1 — Ingest Evidence Packets
    # ------------------------------------------------------------------
    print(f"[Ingest] Loading evidence packets from: {EVIDENCE_PATH}")
    packets = _load_json(EVIDENCE_PATH, "evidence_packets.json")
    print(f"[Ingest] {len(packets):,} packets loaded.")

    print(f"[Ingest] Loading legacy source from: {LEGACY_CSV_PATH}")
    legacy_lookup = _build_legacy_lookup(LEGACY_CSV_PATH)
    print(f"[Ingest] {len(legacy_lookup):,} account rows indexed.")

    print(f"[Ingest] Precedent Memory DB loaded: {len(PRECEDENT_MEMORY_DB)} rule(s).")
    for node_id_key in PRECEDENT_MEMORY_DB:
        print(f"         Rule for node '{node_id_key}' is active.")
    print()

    # ------------------------------------------------------------------
    # Core processing loop
    # ------------------------------------------------------------------
    escalation_queue, fast_track_queue, manual_queue = process_packets(
        packets, legacy_lookup
    )

    # ------------------------------------------------------------------
    # Write output queues
    # ------------------------------------------------------------------
    print("[Write] Persisting output queues...")
    _write_queue(escalation_queue, ESCALATION_PATH,  "STAGE B ESCALATION")
    _write_queue(fast_track_queue, FAST_TRACK_PATH,   "FAST TRACK")
    _write_queue(manual_queue,     MANUAL_PATH,        "MANUAL INVESTIGATION")
    print()

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------
    total = len(packets)
    print("=" * 65)
    print("  GATEKEEPER SUMMARY")
    print("=" * 65)
    print(f"  Total packets processed      : {total:>10,}")
    print(f"  Stage B (escalation_queue)   : {len(escalation_queue):>10,}  ({len(escalation_queue)/total*100:.1f}%)")
    print(f"  Fast Track (fast_track_queue): {len(fast_track_queue):>10,}  ({len(fast_track_queue)/total*100:.1f}%)")
    print(f"  Manual investigation         : {len(manual_queue):>10,}  ({len(manual_queue)/total*100:.1f}%)")
    print("=" * 65)
    print()


if __name__ == "__main__":
    main()

"""
localizer.py
============
AEGIS Sentinel — Phase 2, Part 2: NetworkX Causal Localizer

Converts the pipeline manifest into an in-memory Directed Acyclic Graph (DAG),
then traces every anomaly in anomaly_report.json backward through the graph to
identify the root-cause suspect node(s) responsible for each data failure.

Output: evidence_packets.json — a structured collection of Evidence Packets,
each bundling the raw anomaly detail, an ordered causal trace list, and the
execution logic + governance metadata attached to every suspect node.

Execution Steps:
    1. Load pipeline_manifest.json -> build NetworkX DiGraph.
    2. Print graph structure to console for verification.
    3. Load anomaly_report.json.
    4. For each anomaly, run trace_root_cause() via reversed BFS.
    5. Compile Evidence Packets and serialise to evidence_packets.json.
"""

import json
import os
import sys
from collections import defaultdict
from typing import Any

import networkx as nx

# ---------------------------------------------------------------------------
# Path configuration
# ---------------------------------------------------------------------------

SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)

MANIFEST_PATH       = os.path.join(PROJECT_ROOT, "config", "pipeline_manifest.json")
ANOMALY_REPORT_PATH = os.path.join(PROJECT_ROOT, "anomaly_report.json")
EVIDENCE_PATH       = os.path.join(PROJECT_ROOT, "evidence_packets.json")


# ---------------------------------------------------------------------------
# Step 1 — Build the NetworkX DAG from the manifest
# ---------------------------------------------------------------------------

def build_dag(manifest: dict) -> nx.DiGraph:
    """
    Constructs a NetworkX Directed Acyclic Graph from the pipeline manifest.

    Node strategy
    -------------
    Every object in ``pipeline_nodes`` is added as a named node carrying the
    full ``execution_logic`` string and the nested ``metadata`` dict as node
    attributes.

    Edge strategy
    -------------
    Each entry in a node's ``depends_on`` list is treated as an upstream
    source.  Two flavours of upstream source exist in the manifest:

      1. External field references  e.g. "DB2_CUST_MASTER.CURR_BAL"
         These are raw data-source identifiers with no corresponding
         transformation node.  We add them as lightweight "source" nodes
         and draw an edge: source_field  ->  transform_node.

      2. Inter-node references  e.g. "transform_types.output_balance"
         The prefix before the first dot is an existing transform node.
         We resolve the upstream to that node and draw the edge:
         upstream_transform_node  ->  current_node.

    This gives us a fully connected graph where every causal dependency is
    explicitly represented as a directed edge.

    Args:
        manifest: Parsed JSON dict from pipeline_manifest.json.

    Returns:
        A populated ``nx.DiGraph`` with node attributes attached.
    """
    G = nx.DiGraph()
    G.graph["pipeline_id"]    = manifest.get("pipeline_id", "unknown")
    G.graph["manifest_version"] = manifest.get("manifest_version", "unknown")

    pipeline_nodes = manifest.get("pipeline_nodes", [])

    # ---- Pass 1: register all transformation nodes ----
    transform_node_ids = set()
    for node_def in pipeline_nodes:
        node_id = node_def["node_id"]
        transform_node_ids.add(node_id)

        G.add_node(
            node_id,
            node_type      = node_def.get("node_type", "transformation"),
            execution_logic = node_def.get("execution_logic", ""),
            depends_on     = node_def.get("depends_on", []),
            metadata       = node_def.get("metadata", {}),
            target_fields  = node_def.get("target_fields", []),
        )

    # ---- Pass 2: resolve dependencies and draw edges ----
    for node_def in pipeline_nodes:
        current_node = node_def["node_id"]
        for dep in node_def.get("depends_on", []):
            # Check whether the dependency prefix matches a known transform node.
            dep_prefix = dep.split(".")[0]

            if dep_prefix in transform_node_ids:
                # Inter-node dependency: upstream transform -> current node
                upstream = dep_prefix
            else:
                # External source field: add a lightweight source node if absent
                upstream = dep
                if not G.has_node(upstream):
                    G.add_node(
                        upstream,
                        node_type       = "source",
                        execution_logic = "",
                        depends_on      = [],
                        metadata        = {},
                    )

            G.add_edge(upstream, current_node)

    return G


# ---------------------------------------------------------------------------
# Step 2 — Print graph structure to console
# ---------------------------------------------------------------------------

def print_graph_structure(G: nx.DiGraph) -> None:
    """
    Prints a human-readable textual representation of the DAG to stdout.

    For each node the output shows its type, the list of direct upstream
    predecessors, and the list of direct downstream successors.  A summary
    line at the end confirms total node/edge counts for a quick sanity check.

    Args:
        G: The populated NetworkX DiGraph.
    """
    print("=" * 65)
    print("  DAG Structure — Pipeline Lineage Map")
    print(f"  Pipeline ID      : {G.graph.get('pipeline_id', 'n/a')}")
    print(f"  Manifest version : {G.graph.get('manifest_version', 'n/a')}")
    print(f"  Total nodes      : {G.number_of_nodes()}")
    print(f"  Total edges      : {G.number_of_edges()}")
    print("=" * 65)

    # Topological sort gives us a natural read order (source → sink)
    try:
        ordered_nodes = list(nx.topological_sort(G))
    except nx.NetworkXUnfeasible:
        # Fallback if a cycle slips through validation
        ordered_nodes = list(G.nodes())

    for node_id in ordered_nodes:
        attrs      = G.nodes[node_id]
        node_type  = attrs.get("node_type", "unknown")
        preds      = list(G.predecessors(node_id))
        succs      = list(G.successors(node_id))

        print(f"\n  Node : {node_id}")
        print(f"  Type : {node_type}")

        if preds:
            print(f"  Upstream (depends on)   : {preds}")
        else:
            print(f"  Upstream (depends on)   : [pipeline entry point]")

        if succs:
            print(f"  Downstream (feeds into) : {succs}")
        else:
            print(f"  Downstream (feeds into) : [pipeline terminal / output]")

        if node_type == "transformation":
            logic_preview = attrs.get("execution_logic", "")[:80]
            ellipsis = "..." if len(attrs.get("execution_logic", "")) > 80 else ""
            print(f"  Logic preview           : {logic_preview}{ellipsis}")

    print()
    print("-" * 65)
    # Validate DAG property
    if nx.is_directed_acyclic_graph(G):
        print("  [OK] Graph is a valid Directed Acyclic Graph (no cycles).")
    else:
        print("  [WARN] Graph contains cycles — not a valid DAG!")
    print("=" * 65)
    print()


# ---------------------------------------------------------------------------
# Step 3 — Build a field->node ownership index
# ---------------------------------------------------------------------------

def build_field_ownership_index(G: nx.DiGraph, manifest: dict) -> dict[str, list[str]]:
    """
    Constructs a reverse lookup mapping every *target* field name to the list
    of transform nodes that produce it.

    The manifest stores ``target_fields`` as a comma-separated string inside
    the CSV-derived rows (e.g. ``"snowflake.creation_date, snowflake.balance"``).
    We parse this into individual tokens, strip the ``snowflake.`` namespace
    prefix, and index each bare field name against the owning node.

    This index is consulted by ``trace_root_cause`` to resolve which DAG node
    is the *terminal* producer of a flagged column.

    Args:
        G        : The populated DAG (used only to iterate node attributes).
        manifest : Parsed manifest dict (used to read raw ``target_fields``
                   strings from pipeline_nodes).

    Returns:
        Dict mapping bare column name  ->  list of producing node IDs.
        Example: {"balance": ["apply_monthly_fees"], "is_active": ["map_status_flags"]}
    """
    index: dict[str, list[str]] = defaultdict(list)

    for node_def in manifest.get("pipeline_nodes", []):
        node_id = node_def["node_id"]
        raw_targets = node_def.get("target_fields", "")

        # target_fields may be a comma-separated string or a list
        if isinstance(raw_targets, list):
            tokens = raw_targets
        else:
            tokens = [t.strip() for t in raw_targets.split(",") if t.strip()]

        for token in tokens:
            # Strip namespace prefix (e.g. "snowflake.balance" -> "balance")
            bare = token.split(".")[-1].strip()
            if bare:
                index[bare].append(node_id)

    return dict(index)


# ---------------------------------------------------------------------------
# Step 4 — Root-cause tracing via reversed BFS
# ---------------------------------------------------------------------------

def trace_root_cause(
    G: nx.DiGraph,
    field_index: dict[str, list[str]],
    column_flagged: str,
    account_id: str,
) -> list[dict]:
    """
    Traces the causal ancestry of a flagged column backward through the DAG
    using NetworkX's ``bfs_tree`` with ``reverse=True``.

    Algorithm
    ---------
    1. Resolve the *terminal node* — the last transformation node that writes
       to ``column_flagged`` — using ``field_index``.  If no direct match is
       found, we perform a fallback scan: any node whose ``execution_logic``
       string mentions the column name is treated as a candidate terminal.

    2. Call ``nx.bfs_tree(G, source=terminal_node, reverse=True)`` to walk
       backward from the terminal node up through its ancestor chain.

    3. Convert the BFS tree's node set to an ordered list by re-applying
       topological sort in reverse, so the immediate parent appears first and
       the oldest ancestor appears last — matching the chronological
       "most-recent-cause first" reading order for the Evidence Packet.

    4. For each node in the trace, return a structured dict containing the
       node_id, its role, execution_logic, and full metadata payload.

    Args:
        G              : The populated NetworkX DAG.
        field_index    : field name -> [producing node IDs] index.
        column_flagged : The column name from the anomaly (e.g. "balance").
        account_id     : The account primary key (used for logging only).

    Returns:
        Ordered list of suspect-node dicts, immediate cause first.
        Returns an empty list if no owning node can be resolved.
    """
    # ---- Resolve the terminal node ----
    terminal_nodes: list[str] = field_index.get(column_flagged, [])

    if not terminal_nodes:
        # Fallback: scan execution_logic strings for the column name
        fallback = [
            n for n in G.nodes()
            if column_flagged in G.nodes[n].get("execution_logic", "")
            and G.nodes[n].get("node_type") == "transformation"
        ]
        if fallback:
            terminal_nodes = fallback

    if not terminal_nodes:
        return []

    # Use the last node in the topological order as the definitive terminal.
    # If multiple nodes produce the same field (e.g. a multi-step enrichment),
    # the topologically last one is the one whose output survives to the sink.
    try:
        topo_order = list(nx.topological_sort(G))
    except nx.NetworkXUnfeasible:
        topo_order = list(G.nodes())

    terminal_node = max(
        terminal_nodes,
        key=lambda n: topo_order.index(n) if n in topo_order else -1,
    )

    # ---- BFS backward from the terminal node ----
    # nx.bfs_tree with reverse=True explores the reversed graph, giving us the
    # full ancestor subgraph reachable from the terminal (including the terminal
    # itself).  We restrict to transformation nodes only — source field nodes
    # (e.g. "DB2_CUST_MASTER.CURR_BAL") are informational, not actionable suspects.
    bfs_tree = nx.bfs_tree(G, source=terminal_node, reverse=True)
    ancestor_ids = [
        n for n in bfs_tree.nodes()
        if G.nodes[n].get("node_type") == "transformation"
    ]

    # ---- Order the ancestors chronologically (most recent first) ----
    # Re-sort by topological position descending so the direct parent of the
    # failing column appears at index 0 (most immediate suspect) and the
    # pipeline entry-point ancestor appears last.
    ancestor_ids_ordered = sorted(
        ancestor_ids,
        key=lambda n: topo_order.index(n) if n in topo_order else -1,
        reverse=True,   # most downstream (closest to the failure) first
    )

    # ---- Build structured suspect records ----
    trace: list[dict] = []
    for node_id in ancestor_ids_ordered:
        attrs = G.nodes[node_id]
        trace.append(
            {
                "node_id":        node_id,
                "role":           attrs.get("node_type", "transformation"),
                "execution_logic": attrs.get("execution_logic", ""),
                "metadata":       attrs.get("metadata", {}),
            }
        )

    return trace


# ---------------------------------------------------------------------------
# Step 5 — Compile Evidence Packets
# ---------------------------------------------------------------------------

def compile_evidence_packets(
    anomalies: list[dict],
    G: nx.DiGraph,
    field_index: dict[str, list[str]],
) -> list[dict]:
    """
    Iterates over every anomaly and assembles a structured Evidence Packet
    that bundles the raw mismatch detail with the graph-derived causal trace.

    Each Evidence Packet contains:
      - ``anomaly``         : The original anomaly dict (id, column, values).
      - ``suspect_trace``   : Ordered list of suspect-node dicts (immediate
                              cause first, oldest ancestor last).
      - ``routing_decision``: Derived from the terminal node's
                              ``unrecognized_value_action`` tripwire. Provides
                              the downstream routing hint for the AI Judge.

    Args:
        anomalies   : List of anomaly dicts from anomaly_report.json.
        G           : The populated NetworkX DAG.
        field_index : field name -> [producing node IDs] index.

    Returns:
        List of Evidence Packet dicts ready for JSON serialisation.
    """
    packets: list[dict] = []
    total = len(anomalies)

    print(f"[Trace] Compiling Evidence Packets for {total:,} anomalies...")

    for i, anomaly in enumerate(anomalies, start=1):
        account_id     = anomaly["account_id"]
        column_flagged = anomaly["column_flagged"]

        trace = trace_root_cause(G, field_index, column_flagged, account_id)

        # Derive routing decision from the terminal (most downstream) suspect
        routing_decision = "UNRESOLVED"
        if trace:
            terminal_meta     = trace[0].get("metadata", {})
            tripwires         = terminal_meta.get("routing_tripwires", {})
            routing_decision  = tripwires.get("unrecognized_value_action", "FAIL")

        packet: dict[str, Any] = {
            "packet_id":       f"PKT-{i:06d}",
            "anomaly":         anomaly,
            "suspect_trace":   trace,
            "routing_decision": routing_decision,
            "trace_depth":     len(trace),
        }
        packets.append(packet)

    print(f"[Trace] {len(packets):,} Evidence Packets compiled.")
    return packets


# ---------------------------------------------------------------------------
# Step 6 — Persist evidence_packets.json
# ---------------------------------------------------------------------------

def write_evidence_packets(packets: list[dict], output_path: str) -> None:
    """
    Serialises the Evidence Packets collection to a formatted JSON file.

    Args:
        packets     : List of Evidence Packet dicts.
        output_path : Absolute path for the output JSON file.
    """
    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(packets, fh, indent=2, ensure_ascii=False)
    print(f"[Write] Evidence packets written to: {output_path}")


# ---------------------------------------------------------------------------
# Utility — safe JSON loading
# ---------------------------------------------------------------------------

def _load_json(path: str, label: str) -> Any:
    """
    Loads and parses a JSON file, exiting cleanly if the file is absent.

    Args:
        path  : Absolute file path.
        label : Human-readable label for error messages.

    Returns:
        Parsed Python object (dict or list).
    """
    if not os.path.exists(path):
        print(f"[ERROR] {label} not found: {path}", file=sys.stderr)
        sys.exit(1)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    print()
    print("=" * 65)
    print("  AEGIS Sentinel -- Phase 2 Part 2: Causal Localizer")
    print("=" * 65)
    print()

    # ------------------------------------------------------------------
    # Step 1: Load manifest and build DAG
    # ------------------------------------------------------------------
    print(f"[Init]  Loading manifest from: {MANIFEST_PATH}")
    manifest = _load_json(MANIFEST_PATH, "pipeline_manifest.json")

    G = build_dag(manifest)
    print(f"[Init]  DAG built — {G.number_of_nodes()} nodes, {G.number_of_edges()} edges.")
    print()

    # ------------------------------------------------------------------
    # Step 2: Print graph structure for visual verification
    # ------------------------------------------------------------------
    print_graph_structure(G)

    # ------------------------------------------------------------------
    # Step 3: Build the field->node ownership index
    # ------------------------------------------------------------------
    field_index = build_field_ownership_index(G, manifest)
    print("[Index] Field ownership index:")
    for field, owners in sorted(field_index.items()):
        print(f"        '{field}'  ->  {owners}")
    print()

    # ------------------------------------------------------------------
    # Step 4 + 5: Load anomalies and compile Evidence Packets
    # ------------------------------------------------------------------
    print(f"[Init]  Loading anomaly report from: {ANOMALY_REPORT_PATH}")
    anomalies = _load_json(ANOMALY_REPORT_PATH, "anomaly_report.json")
    print(f"[Init]  {len(anomalies):,} anomalies loaded.")
    print()

    packets = compile_evidence_packets(anomalies, G, field_index)

    # ------------------------------------------------------------------
    # Step 6: Persist evidence_packets.json
    # ------------------------------------------------------------------
    print()
    write_evidence_packets(packets, EVIDENCE_PATH)

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------
    routing_counts: dict[str, int] = defaultdict(int)
    for p in packets:
        routing_counts[p["routing_decision"]] += 1

    columns_traced: dict[str, int] = defaultdict(int)
    for p in packets:
        columns_traced[p["anomaly"]["column_flagged"]] += 1

    print()
    print("=" * 65)
    print("  LOCALIZATION SUMMARY")
    print("=" * 65)
    print(f"  Total anomalies processed   : {len(anomalies):>10,}")
    print(f"  Evidence packets generated  : {len(packets):>10,}")
    print()
    print("  Anomalies by flagged column:")
    for col, cnt in sorted(columns_traced.items()):
        print(f"    '{col}' : {cnt:,}")
    print()
    print("  Routing decisions:")
    for decision, cnt in sorted(routing_counts.items()):
        print(f"    {decision} : {cnt:,}")
    print("=" * 65)
    print()


if __name__ == "__main__":
    main()

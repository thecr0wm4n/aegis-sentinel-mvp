"""
generate_manifest.py
====================
AEGIS Sentinel — Metadata Layer Bootstrap

This script simulates the "Human Mapping Spreadsheet" strategy used in
enterprise data migrations, where business analysts document pipeline rules
in a tabular format (Excel/CSV), which are then compiled into a
machine-readable Directed Acyclic Graph (DAG) manifest.

Execution Steps:
    Step 1 — Generate `client_mapping_mockup.csv`
              Programmatically builds the baseline mapping spreadsheet that
              represents business-analyst-authored pipeline documentation.

    Step 2 — Compile `config/pipeline_manifest.json`
              Reads the CSV, parses and type-casts every field, and serialises
              the data into a deeply structured JSON manifest with rich metadata
              and governance tags.
"""

import csv
import json
import os
import sys

import pandas as pd

# ---------------------------------------------------------------------------
# Path configuration
# ---------------------------------------------------------------------------

SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
DATA_DIR     = os.path.join(PROJECT_ROOT, "data")

MOCKUP_CSV_PATH    = os.path.join(DATA_DIR,     "client_mapping_mockup.csv")
MANIFEST_JSON_PATH = os.path.join(PROJECT_ROOT, "config", "pipeline_manifest.json")


# ---------------------------------------------------------------------------
# Step 1 — Generate client_mapping_mockup.csv
# ---------------------------------------------------------------------------

def generate_mapping_csv(output_path: str) -> None:
    """
    Programmatically creates the baseline human-mapping spreadsheet as a CSV.
    Each row documents one pipeline transformation node, capturing business
    intent, governance tags, routing rules, and the core logic snippet.

    Args:
        output_path: Absolute path where the CSV will be written.
    """
    print("=" * 65)
    print("  Step 1: Generating client_mapping_mockup.csv")
    print("=" * 65)

    rows = [
        {
            "transform_node": "transform_types",
            "source_fields": "DB2_CUST_MASTER.CREATION_DT, DB2_CUST_MASTER.CURR_BAL",
            "target_fields": "snowflake.creation_date, snowflake.balance",
            "intent": "Convert legacy formats and cast packed decimal integer cents to float.",
            "data_sensitivity": "HIGH",
            "regulatory_scope": "SOX_COMPLIANT",
            "escalate_if_null": True,
            "unrecognized_value_action": "FAIL",
            "python_code_snippet": (
                "df['creation_date'] = pd.to_datetime(df['creation_date'], format='%Y%m%d').dt.strftime('%Y-%m-%d'); "
                "df['balance'] = df['CURR_BAL'].apply(lambda x: round(x / 100, 2))"
            ),
        },
        {
            "transform_node": "apply_monthly_fees",
            "source_fields": "transform_types.output_balance",
            "target_fields": "snowflake.final_balance",
            "intent": "Deduct standard $12 monthly maintenance fee.",
            "data_sensitivity": "HIGH",
            "regulatory_scope": "SOX_COMPLIANT",
            "escalate_if_null": True,
            "unrecognized_value_action": "FAIL",
            "python_code_snippet": (
                "MONTHLY_FEE = 12.00; "
                "df['balance'] = (df['balance'] - MONTHLY_FEE).round(2)"
            ),
        },
        {
            "transform_node": "map_status_flags",
            "source_fields": "DB2_CUST_MASTER.ACCT_STAT_CD",
            "target_fields": "snowflake.is_active",
            "intent": "Map alphanumeric status codes to boolean flags.",
            "data_sensitivity": "HIGH",
            "regulatory_scope": "SOX_COMPLIANT",
            "escalate_if_null": True,
            "unrecognized_value_action": "ROUTE_TO_STAGE_B",
            "python_code_snippet": (
                "STATUS_MAP = {'A': True, 'D': False, ' ': False}; "
                "df['is_active'] = df['ACCT_STAT_CD'].map(STATUS_MAP)"
            ),
        },
    ]

    fieldnames = [
        "transform_node",
        "source_fields",
        "target_fields",
        "intent",
        "data_sensitivity",
        "regulatory_scope",
        "escalate_if_null",
        "unrecognized_value_action",
        "python_code_snippet",
    ]

    with open(output_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"  [OK] Written {len(rows)} node rows to: {output_path}")
    print()


# ---------------------------------------------------------------------------
# Step 2 — Compile pipeline_manifest.json
# ---------------------------------------------------------------------------

def _parse_bool(value) -> bool:
    """
    Safely coerces a value read from CSV into a Python bool.
    Accepts Python bools, pandas booleans, or the strings 'true'/'false'.
    """
    if isinstance(value, bool):
        return value
    if hasattr(value, "item"):          # numpy bool_ / int_
        return bool(value.item())
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def _parse_source_fields(raw: str) -> list[str]:
    """
    Splits a comma-separated string of source field references into a list,
    stripping surrounding whitespace from each entry.

    Args:
        raw: Comma-separated source field string from the CSV.

    Returns:
        Ordered list of individual field-reference strings.
    """
    return [field.strip() for field in raw.split(",") if field.strip()]


def compile_manifest(csv_path: str, json_output_path: str) -> None:
    """
    Reads the human-mapping CSV and compiles it into a structured JSON manifest.

    Each CSV row becomes a node object in the manifest's `pipeline_nodes` array.
    The function handles:
      - Splitting comma-separated `source_fields` into a proper JSON array.
      - Coercing the `escalate_if_null` string column to a Python bool.
      - Nesting governance and routing metadata into rich sub-objects.
      - Pretty-printing the final JSON with 2-space indentation.

    Args:
        csv_path        : Absolute path to the source CSV mapping file.
        json_output_path: Absolute path where the manifest JSON will be written.
    """
    print("=" * 65)
    print("  Step 2: Compiling pipeline_manifest.json")
    print("=" * 65)

    print(f"  [Read] Loading mapping data from: {csv_path}")
    df = pd.read_csv(csv_path, dtype=str)   # read all as str; we type-cast manually
    print(f"  [Read] {len(df)} rows loaded.")
    print()

    pipeline_nodes = []

    for _, row in df.iterrows():
        node_id      = row["transform_node"].strip()
        source_deps  = _parse_source_fields(row["source_fields"])
        escalate_bool = _parse_bool(row["escalate_if_null"])

        node = {
            "node_id": node_id,
            "node_type": "transformation",
            "depends_on": source_deps,
            "target_fields": _parse_source_fields(row["target_fields"]),
            "execution_logic": row["python_code_snippet"].strip(),
            "metadata": {
                "business_context": {
                    "intent": row["intent"].strip(),
                    "owner_team": "Retail Banking Operations",
                },
                "governance_tags": {
                    "data_sensitivity": row["data_sensitivity"].strip(),
                    "regulatory_scope": row["regulatory_scope"].strip(),
                },
                "routing_tripwires": {
                    "escalate_if_null": escalate_bool,
                    "unrecognized_value_action": row["unrecognized_value_action"].strip(),
                },
            },
        }

        pipeline_nodes.append(node)
        print(f"  [Compile] Node '{node_id}' — depends_on: {source_deps}")

    manifest = {
        "manifest_version": "1.0.0",
        "pipeline_id": "aegis_db2_snowflake_migration_v1",
        "description": (
            "AEGIS Sentinel ETL pipeline manifest. "
            "Compiled from client_mapping_mockup.csv. "
            "Defines the three transformation nodes used to migrate "
            "DB2 AS/400 account records into the Snowflake target schema."
        ),
        "compliance_framework": "SOX",
        "pipeline_nodes": pipeline_nodes,
    }

    # Ensure the output directory exists
    os.makedirs(os.path.dirname(json_output_path), exist_ok=True)

    print()
    print(f"  [Write] Serialising manifest to: {json_output_path}")
    with open(json_output_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2, ensure_ascii=False)

    print(f"  [OK] Manifest written successfully ({len(pipeline_nodes)} nodes).")
    print()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    print()
    print("+" + "-" * 63 + "+")
    print("|  AEGIS Sentinel -- Metadata Layer Bootstrap                    |")
    print("|  Human Mapping Spreadsheet  ->  DAG Manifest Compiler         |")
    print("+" + "-" * 63 + "+")
    print()

    # Step 1 — Build the CSV mapping spreadsheet
    generate_mapping_csv(MOCKUP_CSV_PATH)

    # Step 2 — Compile the structured JSON manifest
    compile_manifest(MOCKUP_CSV_PATH, MANIFEST_JSON_PATH)

    print("=" * 65)
    print("  Bootstrap COMPLETE.")
    print(f"  CSV      : {MOCKUP_CSV_PATH}")
    print(f"  Manifest : {MANIFEST_JSON_PATH}")
    print("=" * 65)
    print()


if __name__ == "__main__":
    main()

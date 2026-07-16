"""
flawed_etl_pipeline.py
======================
Simulated ETL Migration Pipeline: DB2 AS/400 → Snowflake

This script ingests the legacy source file (legacy_db2_source.csv), applies
three business transformation stages, and writes the result to
actual_target_snowflake.csv.

WARNING: This pipeline contains intentionally injected bugs for validation
testing purposes. Do NOT use in a production environment.

Pipeline Stages:
    Node 1 — transform_types     : Type casting, date parsing, balance conversion
    Node 2 — apply_monthly_fees  : Deduct monthly maintenance fees
    Node 3 — map_status_flags    : Map alphanumeric status codes to booleans
"""

import pandas as pd
import os
import sys

# ---------------------------------------------------------------------------
# Path configuration
# ---------------------------------------------------------------------------

# Resolve paths relative to this script's location so the pipeline can be
# run from any working directory.
SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
DATA_DIR     = os.path.join(PROJECT_ROOT, "data")

INPUT_FILE  = os.path.join(DATA_DIR, "legacy_db2_source.csv")
OUTPUT_FILE = os.path.join(DATA_DIR, "actual_target_snowflake.csv")


# ---------------------------------------------------------------------------
# Node 1 — Type Casting & Extraction
# ---------------------------------------------------------------------------

def transform_types(df: pd.DataFrame) -> pd.DataFrame:
    """
    Stage 1: Converts raw legacy types into target-compatible formats.

    Operations:
      - creation_date : Parse YYYYMMDD string  ->  ISO 8601 string (YYYY-MM-DD)
      - balance       : Convert integer cents   ->  floating-point dollars
                        by dividing CURR_BAL by 100.

    *** INJECTED BUG -- Accumulated Math Error ***
        For accounts whose account_tier is 'VIP', the balance is accidentally
        divided by 10 instead of 100, producing a value that is 10x too large.
        Downstream nodes receive this inflated balance without any correction.
    """
    print("[Node 1] transform_types -- Starting type casting and extraction...")

    result = df.copy()

    # --- Date conversion: YYYYMMDD (string) -> YYYY-MM-DD (ISO string) ---
    print("[Node 1]   Converting creation_date from YYYYMMDD to ISO format...")
    result["creation_date"] = pd.to_datetime(
        result["creation_date"], format="%Y%m%d"
    ).dt.strftime("%Y-%m-%d")

    # --- Balance conversion: integer cents -> floating-point dollars ---
    print("[Node 1]   Converting CURR_BAL (cents) to balance (dollars)...")

    # BUG: VIP accounts use a divisor of 10 instead of the correct 100.
    #      This inflates their balance by a factor of 10.
    def convert_balance(row):
        if row["account_tier"] == "VIP":
            # <<<< INJECTED BUG: should be / 100 >>>>
            return round(row["CURR_BAL"] / 10, 2)
        else:
            return round(row["CURR_BAL"] / 100, 2)

    result["balance"] = result.apply(convert_balance, axis=1)

    # Drop the now-redundant legacy column
    result.drop(columns=["CURR_BAL"], inplace=True)

    vip_count = (result["account_tier"] == "VIP").sum()
    print(f"[Node 1]   NOTE: Applied erroneous /10 divisor to {vip_count} VIP accounts.")
    print(f"[Node 1] transform_types -- Complete. Shape: {result.shape}")
    return result


# ---------------------------------------------------------------------------
# Node 2 — Fee Application
# ---------------------------------------------------------------------------

def apply_monthly_fees(df: pd.DataFrame) -> pd.DataFrame:
    """
    Stage 2: Applies standard banking monthly maintenance fees to all accounts.

    Operations:
      - Deducts a $12.00 monthly maintenance fee from every account's balance.

    *** INJECTED BUG -- Truncation / Value Error ***
        For accounts whose creation_date falls in the year 2024, the script
        accidentally deducts $15.00 instead of the correct $12.00, causing a
        $3.00 discrepancy per affected record.
    """
    print("[Node 2] apply_monthly_fees -- Starting fee application...")

    STANDARD_FEE = 12.00
    # BUG: This fee is wrongly applied to 2024-created accounts instead of
    #      the standard fee.
    ERRONEOUS_FEE_2024 = 15.00

    result = df.copy()

    # Extract the year from the ISO-formatted creation_date string
    creation_year = pd.to_datetime(result["creation_date"]).dt.year

    # BUG: Accounts created in 2024 have $15.00 deducted instead of $12.00.
    fee_applied = creation_year.apply(
        # <<<< INJECTED BUG: 2024 accounts charged $15 instead of $12 >>>>
        lambda yr: ERRONEOUS_FEE_2024 if yr == 2024 else STANDARD_FEE
    )

    result["balance"] = (result["balance"] - fee_applied).round(2)

    affected_count = (creation_year == 2024).sum()
    print(f"[Node 2]   Standard fee  : ${STANDARD_FEE:.2f} (applied to non-2024 accounts)")
    print(
        f"[Node 2]   Erroneous fee : ${ERRONEOUS_FEE_2024:.2f} "
        f"(erroneously applied to {affected_count} accounts created in 2024)"
    )
    print(f"[Node 2] apply_monthly_fees -- Complete. Shape: {result.shape}")
    return result


# ---------------------------------------------------------------------------
# Node 3 — Status Flag Mapping
# ---------------------------------------------------------------------------

def map_status_flags(df: pd.DataFrame) -> pd.DataFrame:
    """
    Stage 3: Maps legacy alphanumeric status codes to Snowflake boolean values.

    Expected mapping:
      'A'  (Active)  -> True
      'D'  (Deleted) -> False
      ' '  (Pending) -> False   <- CORRECT behaviour

    *** INJECTED BUG -- Logical Flag Default Error ***
        The blank-space character (' '), which represents a pending/unresolved
        account, is incorrectly mapped to True (Active) instead of False.
        This silently marks all pending accounts as active in the target system.
    """
    print("[Node 3] map_status_flags -- Starting status code mapping...")

    result = df.copy()

    def map_status(code):
        if code == "A":
            return True
        elif code == "D":
            return False
        else:
            # <<<< INJECTED BUG: blank ' ' should map to False (pending),
            #      but is incorrectly mapped to True (active) >>>>
            return True

    result["is_active"] = result["ACCT_STAT_CD"].apply(map_status)

    # Drop the now-redundant legacy column
    result.drop(columns=["ACCT_STAT_CD"], inplace=True)

    pending_count = (df["ACCT_STAT_CD"] == " ").sum()
    print(f"[Node 3]   Mapped 'A'  -> True  (Active)")
    print(f"[Node 3]   Mapped 'D'  -> False (Deleted)")
    print(
        f"[Node 3]   BUG: Mapped ' ' -> True  "
        f"(should be False) for {pending_count} pending accounts"
    )
    print(f"[Node 3] map_status_flags -- Complete. Shape: {result.shape}")
    return result


# ---------------------------------------------------------------------------
# Pipeline Orchestrator
# ---------------------------------------------------------------------------

def run_pipeline(input_path: str, output_path: str) -> None:
    """
    Orchestrates the full ETL pipeline by executing each transformation node
    in sequence and persisting the final output to disk.

    Args:
        input_path  : Absolute path to the legacy source CSV file.
        output_path : Absolute path where the Snowflake target CSV will be written.
    """
    print("=" * 65)
    print("  AEGIS Sentinel -- Flawed ETL Pipeline")
    print("  DB2 AS/400  ->  Snowflake Migration Simulation")
    print("=" * 65)

    # ------------------------------------------------------------------
    # Ingestion
    # ------------------------------------------------------------------
    print(f"\n[Ingest] Reading source file: {input_path}")
    if not os.path.exists(input_path):
        print(f"[ERROR] Input file not found: {input_path}", file=sys.stderr)
        sys.exit(1)

    df_raw = pd.read_csv(
        input_path,
        dtype={"creation_date": str, "ACCT_STAT_CD": str},
    )
    print(f"[Ingest] Loaded {len(df_raw):,} records with columns: {list(df_raw.columns)}")

    # ------------------------------------------------------------------
    # Transformation Nodes
    # ------------------------------------------------------------------
    print()
    df_stage1 = transform_types(df_raw)

    print()
    df_stage2 = apply_monthly_fees(df_stage1)

    print()
    df_stage3 = map_status_flags(df_stage2)

    # ------------------------------------------------------------------
    # Column reordering — align with Snowflake target schema
    # ------------------------------------------------------------------
    print("\n[Output] Reordering columns to match Snowflake target schema...")
    target_column_order = [
        "account_id",
        "creation_date",
        "customer_name",
        "is_active",
        "balance",
        "account_tier",
    ]
    df_final = df_stage3[target_column_order]

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    print(f"[Output] Writing {len(df_final):,} records to: {output_path}")
    df_final.to_csv(output_path, index=False)

    print()
    print("=" * 65)
    print("  Pipeline execution COMPLETE.")
    print(f"  Output : {output_path}")
    print("  REMINDER: This output contains 3 known injected bugs.")
    print("=" * 65)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    run_pipeline(INPUT_FILE, OUTPUT_FILE)

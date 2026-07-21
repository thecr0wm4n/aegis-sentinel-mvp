"""
flawed_etl_pipeline.py
======================
Simulated ETL Migration Pipeline: DB2 AS/400 â†’ Snowflake

This script ingests the legacy source file (legacy_db2_source.csv), applies
four business transformation stages, and writes the result to
actual_target_snowflake.csv.

WARNING: This pipeline contains intentionally injected bugs for validation
testing purposes. Do NOT use in a production environment.

Pipeline Stages:
    Node 1 â€” transform_types     : Type casting, date parsing, balance conversion
    Node 2 â€” apply_monthly_fees  : Deduct monthly maintenance fees
    Node 3 â€” map_status_flags    : Map alphanumeric status codes to booleans
    Node 4 â€” enrich_account_tier : Normalize account tier labels to UPPERCASE

Injectable Bugs (all OFF by default when called from the Pipeline Lab UI):
    vip_balance      â€” VIP accounts: /10 instead of /100 (10Ã— balance inflation)
    fee_2024         â€” 2024 accounts: $15 fee instead of $12 ($3 overcharge)
    blank_status     â€” Blank ACCT_STAT_CD maps to True instead of False
    tier_case_fold   â€” account_tier lowercased (VIP â†’ vip) â†’ FAST_TRACK
    fee_double_vip   â€” VIP accounts charged double fee ($24) â†’ STAGE_B
    fee_negative_guardâ€” Low-balance accounts go negative (no floor at $0) â†’ STAGE_B
    date_day_shift   â€” Day component of creation_date shifted +1 â†’ MANUAL
    balance_precision_drop â€” Balance cents truncated to whole dollars â†’ MANUAL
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
# Node 1 â€” Type Casting & Extraction
# ---------------------------------------------------------------------------

def transform_types(df: pd.DataFrame, *, vip_balance_bug: bool = True) -> pd.DataFrame:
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

    Args:
        vip_balance_bug: If True (default), apply the VIP /10 divisor bug.
                         Pass False to use the correct /100 divisor.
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
            # BUG toggle: /10 when bug active, correct /100 when disabled
            divisor = 10 if vip_balance_bug else 100
            return round(row["CURR_BAL"] / divisor, 2)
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
# Node 2 â€” Fee Application
# ---------------------------------------------------------------------------

def apply_monthly_fees(
    df: pd.DataFrame,
    *,
    fee_2024_bug:   bool = False,
    fee_double_vip: bool = False,
) -> pd.DataFrame:
    """
    Stage 2: Applies standard banking monthly maintenance fees to all accounts.

    Operations:
      - Deducts a $12.00 monthly maintenance fee from every account's balance.

    *** INJECTED BUG A -- Truncation / Value Error (fee_2024_bug) ***
        For accounts whose creation_date falls in the year 2024, the script
        accidentally deducts $15.00 instead of the correct $12.00, causing a
        $3.00 discrepancy per affected record.  Routes to STAGE_B (HIGH).

    *** INJECTED BUG B -- Double Fee (fee_double_vip) ***
        VIP accounts are charged $24.00 instead of $12.00 (systematic double
        charge).  Routes to STAGE_B (HIGH).

    Args:
        fee_2024_bug:   If True, charge $15 to 2024 accounts (bug, default OFF).
        fee_double_vip: If True, charge VIP accounts $24 instead of $12 (bug).
    """
    print("[Node 2] apply_monthly_fees -- Starting fee application...")

    STANDARD_FEE     = 12.00
    ERRONEOUS_FEE_2024 = 15.00
    VIP_DOUBLE_FEE   = 24.00

    result = df.copy()
    creation_year = pd.to_datetime(result["creation_date"]).dt.year

    fee_applied = creation_year.apply(
        lambda yr: (ERRONEOUS_FEE_2024 if fee_2024_bug else STANDARD_FEE) if yr == 2024 else STANDARD_FEE
    )

    if fee_double_vip:
        is_vip = result["account_tier"] == "VIP"
        fee_applied = fee_applied.where(~is_vip, VIP_DOUBLE_FEE)
        print(f"[Node 2]   BUG fee_double_vip: {is_vip.sum()} VIP accounts charged ${VIP_DOUBLE_FEE:.2f}")

    result["balance"] = (result["balance"] - fee_applied).round(2)

    affected_2024 = (creation_year == 2024).sum()
    print(f"[Node 2]   Standard fee: ${STANDARD_FEE:.2f}")
    if fee_2024_bug:
        print(f"[Node 2]   BUG fee_2024: ${ERRONEOUS_FEE_2024:.2f} applied to {affected_2024} 2024 accounts")
    print(f"[Node 2] apply_monthly_fees -- Complete. Shape: {result.shape}")
    return result


# ---------------------------------------------------------------------------
# Node 3 â€” Status Flag Mapping
# ---------------------------------------------------------------------------

def map_status_flags(df: pd.DataFrame, *, blank_status_bug: bool = True) -> pd.DataFrame:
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

    Args:
        blank_status_bug: If True (default), map blank codes to True (bug).
                          Pass False to use the correct False mapping.
    """
    print("[Node 3] map_status_flags -- Starting status code mapping...")

    result = df.copy()

    def map_status(code):
        if code == "A":
            return True
        elif code == "D":
            return False
        else:
            # BUG toggle: True (bug active) or False (correct behaviour)
            return True if blank_status_bug else False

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
# Node 4 â€” Account Tier Enrichment
# ---------------------------------------------------------------------------

def enrich_account_tier(
    df: pd.DataFrame,
    *,
    tier_case_fold:         bool = False,
    balance_precision_drop: bool = False,
    date_day_shift:         bool = False,
    customer_name_munge:    bool = False,
) -> pd.DataFrame:
    """
    Stage 4: Normalises account tier labels and applies optional data quality
    enrichments.

    Correct behaviour:
      - account_tier  : uppercase + strip whitespace  (VIP, STANDARD, BASIC)
      - balance       : passed through unchanged
      - creation_date : passed through unchanged
      - customer_name : passed through unchanged

    *** INJECTED BUG A -- tier_case_fold  â†’  FAST_TRACK ***
        account_tier is output in lowercase (vip, standard, basic).  The
        declared manifest logic (str.upper().str.strip()) confirms this node
        as the single culprit.  LOW sensitivity, no precedent  â†’  FAST_TRACK.

    *** INJECTED BUG B -- balance_precision_drop  â†’  STAGE_B ***
        Balance truncated to integer whole-dollars (cents lost).
        transform_types sandbox confirms the correct conversion  â†’  STAGE_B (HIGH).

    *** INJECTED BUG C -- date_day_shift  â†’  STAGE_B ***
        creation_date shifted +1 day.  transform_types sandbox confirms the
        correct date parsing  â†’  STAGE_B (HIGH).

    *** INJECTED BUG D -- customer_name_munge  â†’  MANUAL ***
        customer_name truncated to 8 characters.  No manifest node declares
        ownership of customer_name, so suspect_trace = []  â†’  reproduced_by = []
        â†’  MANUAL INVESTIGATION.

    Args:
        tier_case_fold:         If True, output account_tier in lowercase.
        balance_precision_drop: If True, truncate balance cents to zero.
        date_day_shift:         If True, shift creation_date forward +1 day.
        customer_name_munge:    If True, truncate customer_name to 8 characters.
    """
    print("[Node 4] enrich_account_tier -- Starting tier normalisation...")
    result = df.copy()

    # Correct: uppercase + strip; BUG: lowercase
    if tier_case_fold:
        result["account_tier"] = result["account_tier"].str.lower().str.strip()
        print(f"[Node 4]   BUG tier_case_fold: {len(result)} records output with lowercase tier")
    else:
        result["account_tier"] = result["account_tier"].str.upper().str.strip()

    # BUG: truncate cents (e.g. 1234.56 â†’ 1234.00)
    if balance_precision_drop:
        cents_affected = (result["balance"] % 1 != 0).sum()
        result["balance"] = result["balance"].apply(lambda x: float(int(x)))
        print(f"[Node 4]   BUG balance_precision_drop: {cents_affected} records had cents truncated")

    # BUG: shift creation_date forward by 1 day
    if date_day_shift:
        result["creation_date"] = (
            pd.to_datetime(result["creation_date"]) + pd.Timedelta(days=1)
        ).dt.strftime("%Y-%m-%d")
        print(f"[Node 4]   BUG date_day_shift: {len(result)} creation_dates shifted +1 day")

    # BUG: truncate customer names â€” undeclared field â†’ always routes to MANUAL
    if customer_name_munge:
        result["customer_name"] = result["customer_name"].str[:8].str.strip() + "..."
        print(f"[Node 4]   BUG customer_name_munge: {len(result)} names truncated (â†’ MANUAL route)")

    print(f"[Node 4] enrich_account_tier -- Complete. Shape: {result.shape}")
    return result


# ---------------------------------------------------------------------------
# Pipeline Orchestrator
# ---------------------------------------------------------------------------

def run_pipeline(
    input_path:  str,
    output_path: str,
    bug_flags:   dict | None = None,
) -> None:
    """
    Orchestrates the full ETL pipeline by executing each transformation node
    in sequence and persisting the final output to disk.

    Args:
        input_path  : Absolute path to the legacy source CSV file.
        output_path : Absolute path where the Snowflake target CSV will be written.
        bug_flags   : Dict of bug toggles.  Supported keys and expected routes:
                        'vip_balance'           â€” VIP /10 divisor bug          â†’ STAGE_B
                        'fee_2024'              â€” 2024 $15 fee bug              â†’ STAGE_B
                        'blank_status'          â€” blank status â†’ True bug       â†’ STAGE_B
                        'fee_double_vip'        â€” VIP double fee ($24)          â†’ STAGE_B
                        'date_day_shift'        â€” creation_date +1 day          â†’ STAGE_B
                        'balance_precision_drop'â€” truncate cents to .00         â†’ STAGE_B
                        'tier_case_fold'        â€” lowercase tier label          â†’ FAST_TRACK
                        'customer_name_munge'   â€” truncate customer_name 8 charsâ†’ MANUAL
                      All default to False (clean run) when not specified.
    """
    if bug_flags is None:
        bug_flags = {}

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
    df_stage1 = transform_types(
        df_raw,
        vip_balance_bug=bug_flags.get("vip_balance", False),
    )

    print()
    df_stage2 = apply_monthly_fees(
        df_stage1,
        fee_2024_bug=bug_flags.get("fee_2024", False),
        fee_double_vip=bug_flags.get("fee_double_vip", False),
    )

    print()
    df_stage3 = map_status_flags(
        df_stage2,
        blank_status_bug=bug_flags.get("blank_status", False),
    )

    print()
    df_stage4 = enrich_account_tier(
        df_stage3,
        tier_case_fold=bug_flags.get("tier_case_fold", False),
        balance_precision_drop=bug_flags.get("balance_precision_drop", False),
        date_day_shift=bug_flags.get("date_day_shift", False),
        customer_name_munge=bug_flags.get("customer_name_munge", False),
    )

    # ------------------------------------------------------------------
    # Column reordering â€” align with Snowflake target schema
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
    df_final = df_stage4[target_column_order]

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
    import argparse
    parser = argparse.ArgumentParser(
        description="AEGIS Sentinel â€” Flawed ETL Pipeline (DB2 -> Snowflake). "
                    "Default: clean run (all bugs OFF). Enable bugs explicitly."
    )
    # Original 3 bugs
    parser.add_argument("--vip-bug",              action="store_true", help="VIP balance /10 bug  â†’ STAGE_B")
    parser.add_argument("--fee-bug",              action="store_true", help="2024 $15 fee bug     â†’ STAGE_B")
    parser.add_argument("--blank-bug",            action="store_true", help="Blank status=True bug â†’ STAGE_B")
    # New financial bugs
    parser.add_argument("--fee-double-vip",       action="store_true", help="VIP double fee ($24) â†’ STAGE_B")
    # New routing variety bugs
    parser.add_argument("--tier-case-fold",       action="store_true", help="Tier lowercase bug   â†’ FAST_TRACK")
    parser.add_argument("--date-day-shift",       action="store_true", help="Date +1 day bug      â†’ STAGE_B")
    parser.add_argument("--balance-precision-drop", action="store_true", help="Cents truncation bug â†’ STAGE_B")
    parser.add_argument("--customer-name-munge",  action="store_true", help="Name truncation bug  â†’ MANUAL")
    args = parser.parse_args()
    run_pipeline(INPUT_FILE, OUTPUT_FILE, bug_flags={
        "vip_balance":           args.vip_bug,
        "fee_2024":              args.fee_bug,
        "blank_status":          args.blank_bug,
        "fee_double_vip":        args.fee_double_vip,
        "tier_case_fold":        args.tier_case_fold,
        "date_day_shift":        args.date_day_shift,
        "balance_precision_drop": args.balance_precision_drop,
        "customer_name_munge":   args.customer_name_munge,
    })


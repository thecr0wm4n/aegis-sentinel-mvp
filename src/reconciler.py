"""
reconciler.py
=============
AEGIS Sentinel — Phase 2, Part 1: Row-Level Reconciliation Engine

Performs a deterministic, column-by-column diff between the ground-truth
dataset and the actual ETL output. Every mismatch is captured as a typed
"Anomaly Object" and serialised to anomaly_report.json.

Design Goals:
  - Memory-conscious: columns are compared one at a time so that only a
    single pair of Series (plus the mismatch boolean mask) is held in memory
    per iteration — no full cross-join or wide temp DataFrame is needed.
  - Fully dynamic: no column names (other than the shared primary key) are
    hard-coded. The script derives the comparison set at runtime.
  - Type-safe: values written to JSON are coerced from numpy scalars to
    native Python types so the file is always valid JSON.
  - Scale-ready: the column-at-a-time loop is trivially parallelisable or
    convertible to a chunked-read strategy for datasets that exceed RAM.

Usage:
    python src/reconciler.py
"""

import json
import os
import sys
from typing import Any

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Path configuration
# ---------------------------------------------------------------------------

SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
DATA_DIR     = os.path.join(PROJECT_ROOT, "data")

TRUTH_PATH    = os.path.join(DATA_DIR, "expected_target_truth.csv")
ACTUAL_PATH   = os.path.join(DATA_DIR, "actual_target_snowflake.csv")
REPORT_PATH   = os.path.join(PROJECT_ROOT, "anomaly_report.json")

PRIMARY_KEY = "account_id"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _to_python_scalar(value: Any) -> Any:
    """
    Coerces a numpy scalar (or any non-serialisable type) to a native Python
    equivalent so that json.dump never raises a TypeError.

    Args:
        value: Any value that may originate from a pandas/numpy cell.

    Returns:
        A JSON-serialisable Python object (str, int, float, bool, or None).
    """
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    return value


def _load_dataframe(path: str, label: str) -> pd.DataFrame:
    """
    Loads a CSV file into a DataFrame, parsing boolean columns correctly and
    setting the primary key as the index.

    Args:
        path  : Absolute path to the CSV file.
        label : Human-readable label used in console messages.

    Returns:
        DataFrame indexed by PRIMARY_KEY with inferred types.
    """
    if not os.path.exists(path):
        print(f"[ERROR] {label} file not found: {path}", file=sys.stderr)
        sys.exit(1)

    # Read with low_memory=False to avoid mixed-type inference warnings on
    # large files; dtype=str for the primary key avoids any int-cast edge cases.
    df = pd.read_csv(path, dtype={PRIMARY_KEY: str}, low_memory=False)

    # Coerce any column whose values look like 'True'/'False' strings into real
    # Python booleans so that comparisons are type-safe.
    for col in df.columns:
        if col == PRIMARY_KEY:
            continue
        if df[col].dropna().astype(str).str.lower().isin({"true", "false"}).all():
            df[col] = df[col].astype(str).str.strip().str.lower() == "true"

    df.set_index(PRIMARY_KEY, inplace=True)
    print(f"[Load]  {label}: {len(df):>10,} rows  |  {len(df.columns)} columns  ->  {path}")
    return df


# ---------------------------------------------------------------------------
# Core reconciliation engine
# ---------------------------------------------------------------------------

def reconcile(df_truth: pd.DataFrame, df_actual: pd.DataFrame) -> list[dict]:
    """
    Performs a column-at-a-time diff between the truth and actual DataFrames
    and collects every cell-level mismatch as a structured Anomaly Object.

    Memory strategy:
        Only one column pair (two Series) is loaded into the comparison
        workspace at a time. A boolean mismatch mask isolates the broken rows,
        and only those rows are iterated over to build anomaly dicts. The
        temporary Series and mask are discarded before the next column is
        processed.

    Args:
        df_truth  : Ground-truth DataFrame, indexed by PRIMARY_KEY.
        df_actual : Actual ETL output DataFrame, indexed by PRIMARY_KEY.

    Returns:
        A list of Anomaly Object dicts, one entry per cell-level mismatch.
    """
    # Determine the shared index (accounts present in both datasets)
    shared_index = df_truth.index.intersection(df_actual.index)
    only_in_truth  = df_truth.index.difference(df_actual.index)
    only_in_actual = df_actual.index.difference(df_truth.index)

    if len(only_in_truth):
        print(f"[WARN]  {len(only_in_truth):,} account(s) present in truth but missing from actual — skipped.")
    if len(only_in_actual):
        print(f"[WARN]  {len(only_in_actual):,} account(s) present in actual but missing from truth — skipped.")

    # Restrict both frames to common rows and identical column sets
    common_columns = [c for c in df_truth.columns if c in df_actual.columns]
    truth_aligned  = df_truth.loc[shared_index, common_columns]
    actual_aligned = df_actual.loc[shared_index, common_columns]

    print(f"\n[Diff]  Auditing {len(shared_index):,} shared records across {len(common_columns)} columns...")
    print(f"[Diff]  Columns under comparison: {common_columns}\n")

    anomalies: list[dict] = []

    # -----------------------------------------------------------------------
    # Column-at-a-time comparison loop (memory-conscious)
    # -----------------------------------------------------------------------
    for col in common_columns:
        truth_series  = truth_aligned[col]   # one Series in memory
        actual_series = actual_aligned[col]  # one Series in memory

        # Numeric columns: use a small absolute tolerance to avoid floating-
        # point noise raising false positives on values that are functionally
        # identical.  All other dtypes fall back to exact equality.
        if pd.api.types.is_float_dtype(truth_series) or pd.api.types.is_float_dtype(actual_series):
            # Convert both to float64 before comparison so mixed int/float
            # columns (which can occur after boolean coercion) don't cause
            # erroneous mismatches.
            truth_float  = truth_series.astype(float)
            actual_float = actual_series.astype(float)
            mismatch_mask = ~np.isclose(truth_float, actual_float, rtol=0, atol=1e-6,
                                        equal_nan=True)
        else:
            mismatch_mask = truth_series != actual_series

        # Collect only the rows that actually differ
        mismatched_ids = shared_index[mismatch_mask]

        col_anomaly_count = len(mismatched_ids)
        if col_anomaly_count:
            print(f"  [!] '{col}': {col_anomaly_count:,} mismatch(es) found.")
        else:
            print(f"  [OK] '{col}': no mismatches.")

        for acct_id in mismatched_ids:
            anomaly: dict = {
                "account_id":    str(acct_id),
                "column_flagged": col,
                "expected_value": _to_python_scalar(truth_series.at[acct_id]),
                "actual_value":   _to_python_scalar(actual_series.at[acct_id]),
            }
            anomalies.append(anomaly)

        # Explicitly release the per-column temporaries before the next
        # iteration so that the garbage collector can reclaim their memory
        # on very large datasets.
        del truth_series, actual_series, mismatch_mask

    return anomalies


# ---------------------------------------------------------------------------
# Report writer
# ---------------------------------------------------------------------------

def write_report(anomalies: list[dict], output_path: str) -> None:
    """
    Serialises the master anomaly list to a formatted JSON file.

    Args:
        anomalies   : List of Anomaly Object dicts produced by reconcile().
        output_path : Absolute path for the output JSON file.
    """
    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(anomalies, fh, indent=2, ensure_ascii=False)
    print(f"\n[Report] Anomaly report written to: {output_path}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    print()
    print("=" * 65)
    print("  AEGIS Sentinel -- Phase 2 Part 1: Reconciliation Engine")
    print("=" * 65)
    print()

    # ------------------------------------------------------------------
    # Ingest
    # ------------------------------------------------------------------
    df_truth  = _load_dataframe(TRUTH_PATH,  "expected_target_truth ")
    df_actual = _load_dataframe(ACTUAL_PATH, "actual_target_snowflake")
    print()

    # ------------------------------------------------------------------
    # Reconcile
    # ------------------------------------------------------------------
    anomalies = reconcile(df_truth, df_actual)

    # ------------------------------------------------------------------
    # Persist report
    # ------------------------------------------------------------------
    write_report(anomalies, REPORT_PATH)

    # ------------------------------------------------------------------
    # Statistical summary
    # ------------------------------------------------------------------
    total_records  = len(df_truth.index.intersection(df_actual.index))
    total_anomalies = len(anomalies)
    affected_accounts = len({a["account_id"] for a in anomalies})
    affected_columns  = sorted({a["column_flagged"] for a in anomalies})

    print()
    print("=" * 65)
    print("  RECONCILIATION SUMMARY")
    print("=" * 65)
    print(f"  Total records audited       : {total_records:>10,}")
    print(f"  Total cell-level anomalies  : {total_anomalies:>10,}")
    print(f"  Distinct accounts affected  : {affected_accounts:>10,}")
    print(f"  Columns with mismatches     : {affected_columns}")
    print("=" * 65)
    print()


if __name__ == "__main__":
    main()

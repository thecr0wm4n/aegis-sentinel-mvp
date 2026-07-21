import os
import random
import argparse
from pathlib import Path

import pandas as pd
from faker import Faker

# ---------------------------------------------------------------------------
# Path configuration — absolute so this module is importable from anywhere
# ---------------------------------------------------------------------------

SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
_DATA_DIR    = os.path.join(PROJECT_ROOT, "data")


def generate_datasets(
    num_records: int = 10000,
    seed: int = 42,
    output_dir: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Generates two synthetic datasets for migration validation:

    1. ``legacy_db2_source.csv``   — DB2 AS/400 representation
    2. ``expected_target_truth.csv`` — clean Snowflake target

    Args:
        num_records: Number of account records to generate.
        seed:        Random seed for full reproducibility.
        output_dir:  Directory to write CSVs.  If ``None``, uses the project's
                     default ``data/`` directory.  Pass a custom path to
                     redirect output for isolated test scenarios.

    Returns:
        ``(df_legacy, df_target)`` as Pandas DataFrames (also written to disk).
    """
    out = Path(output_dir) if output_dir else Path(_DATA_DIR)
    out.mkdir(parents=True, exist_ok=True)

    print(f"Initializing data generation with seed={seed}...")

    # Seed all randomness for reproducibility
    Faker.seed(seed)
    fake = Faker()
    random.seed(seed)

    legacy_records: list[dict] = []
    target_records: list[dict] = []

    status_choices = ["A", "D", " "]
    tier_choices   = ["VIP", "STANDARD", "BASIC"]

    # Pre-generate unique 6-digit account IDs to ensure no collisions
    unique_ids = random.sample(range(100_000, 999_999), num_records)

    print(f"Generating {num_records} records...")
    for i in range(num_records):
        acc_id = f"ACC-{unique_ids[i]}"

        # creation_date
        c_date      = fake.date_between(start_date="-20y", end_date="today")
        db2_date    = c_date.strftime("%Y%m%d")       # YYYYMMDD (DB2 packed)
        target_date = c_date.strftime("%Y-%m-%d")     # ISO-8601 (Snowflake)

        name     = fake.name()
        db2_stat = random.choice(status_choices)

        # Ground-truth mapping: 'A' → True, everything else → False
        target_stat = db2_stat == "A"

        # Balance: stored as integer cents in DB2, float dollars in Snowflake
        bal_float  = round(random.uniform(10.0, 50_000.0), 2)
        db2_bal    = int(bal_float * 100)
        target_bal = bal_float

        tier = random.choice(tier_choices)

        legacy_records.append({
            "account_id":    acc_id,
            "creation_date": db2_date,
            "customer_name": name,
            "ACCT_STAT_CD":  db2_stat,
            "CURR_BAL":      db2_bal,
            "account_tier":  tier,
        })
        target_records.append({
            "account_id":    acc_id,
            "creation_date": target_date,
            "customer_name": name,
            "is_active":     target_stat,
            "balance":       target_bal,
            "account_tier":  tier,
        })

    df_legacy = pd.DataFrame(legacy_records)
    df_target = pd.DataFrame(target_records)

    legacy_path = out / "legacy_db2_source.csv"
    target_path = out / "expected_target_truth.csv"

    print("Writing files to disk...")
    df_legacy.to_csv(legacy_path, index=False)
    df_target.to_csv(target_path, index=False)
    print("Success!")
    print(f" -> {legacy_path} (Legacy DB2 Source)")
    print(f" -> {target_path} (Expected Cloud Target)")

    return df_legacy, df_target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="AEGIS Sentinel — Synthetic Dataset Generator"
    )
    parser.add_argument(
        "--n", type=int, default=10_000,
        metavar="NUM_RECORDS",
        help="Number of account records to generate (default: 10000)",
    )
    parser.add_argument(
        "--seed", type=int, default=42,
        help="Random seed for reproducibility (default: 42)",
    )
    args = parser.parse_args()
    generate_datasets(num_records=args.n, seed=args.seed)

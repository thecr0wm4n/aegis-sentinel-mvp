import random
import pandas as pd
from faker import Faker

def generate_datasets(num_records: int = 10000, seed: int = 42):
    """
    Generates two synthetic datasets for migration validation:
    1. legacy_db2_source.csv (simulating DB2 AS/400 constraints)
    2. expected_target_truth.csv (simulating the clean Snowflake target)
    """
    print(f"Initializing data generation with seed={seed}...")
    
    # Initialize Faker and seed randomness for reproducibility
    Faker.seed(seed)
    fake = Faker()
    random.seed(seed)

    legacy_records = []
    target_records = []

    # Potential categorical choices
    status_choices = ['A', 'D', ' ']
    tier_choices = ['VIP', 'STANDARD', 'BASIC']

    # Pre-generate unique 6-digit account IDs to ensure no collisions
    unique_ids = random.sample(range(100000, 999999), num_records)

    print(f"Generating {num_records} records...")
    for i in range(num_records):
        # 1. account_id
        acc_id = f"ACC-{unique_ids[i]}"
        
        # 2. creation_date
        # Random date within the last 20 years
        c_date = fake.date_between(start_date='-20y', end_date='today')
        db2_date = c_date.strftime('%Y%m%d')      # e.g., '20230514'
        target_date = c_date.strftime('%Y-%m-%d') # e.g., '2023-05-14'
        
        # 3. customer_name
        name = fake.name()
        
        # 4. ACCT_STAT_CD / is_active
        db2_stat = random.choice(status_choices)
        # 'A' maps to True, 'D' maps to False, ' ' (blank) maps to False
        target_stat = True if db2_stat == 'A' else False
        
        # 5. CURR_BAL / balance
        # Generate a float balance, simulating standard monetary values
        bal_float = round(random.uniform(10.0, 50000.0), 2)
        # DB2 stores as packed decimal, simulate by storing cents as an integer
        db2_bal = int(bal_float * 100)
        target_bal = bal_float
        
        # 6. account_tier
        tier = random.choice(tier_choices)
        
        # Append to legacy dataset (DB2 representation)
        legacy_records.append({
            'account_id': acc_id,
            'creation_date': db2_date,
            'customer_name': name,
            'ACCT_STAT_CD': db2_stat,
            'CURR_BAL': db2_bal,
            'account_tier': tier
        })
        
        # Append to target dataset (Snowflake representation)
        target_records.append({
            'account_id': acc_id,
            'creation_date': target_date,
            'customer_name': name,
            'is_active': target_stat,
            'balance': target_bal,
            'account_tier': tier
        })

    # Convert to DataFrames
    df_legacy = pd.DataFrame(legacy_records)
    df_target = pd.DataFrame(target_records)

    # Save to the data directory as per project scaffold
    legacy_filename = 'data/legacy_db2_source.csv'
    target_filename = 'data/expected_target_truth.csv'
    
    print("Writing files to disk...")
    df_legacy.to_csv(legacy_filename, index=False)
    df_target.to_csv(target_filename, index=False)
    
    print("Success!")
    print(f" -> {legacy_filename} (Legacy DB2 Source)")
    print(f" -> {target_filename} (Expected Cloud Target)")

if __name__ == "__main__":
    generate_datasets()

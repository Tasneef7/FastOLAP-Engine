import polars as pl
import numpy as np
from datetime import datetime, timedelta
import os

print("Generating 1,000,000 rows of synthetic ERP telemetry data...")

# Generate 1 million rows of mock data
num_rows = 1_000_000
start_date = datetime(2025, 1, 1)

data = {
    "transaction_id": np.arange(1, num_rows + 1),
    "timestamp": [start_date + timedelta(minutes=x) for x in range(num_rows)],
    "module": np.random.choice(["manufacturing", "supply_chain", "sales_crm", "finance"], num_rows),
    "status": np.random.choice(["success", "pending", "failed"], num_rows, p=[0.85, 0.10, 0.05]),
    "processing_time_ms": np.random.normal(150, 45, num_rows).clip(10, 1000)
}

df = pl.DataFrame(data)

# Ensure data directory exists
os.makedirs("data", exist_ok=True)

# Save as heavily compressed Parquet
file_path = "data/erp_telemetry.parquet"
df.write_parquet(file_path)

print(f"Dataset generated successfully at: {file_path}")
from fastapi import FastAPI
import duckdb
import time

app = FastAPI(title="FastOLAP Engine API")

# Initialize DuckDB connection (in-memory)
con = duckdb.connect(database=':memory:')

@app.get("/api/v1/telemetry/stats")
def get_telemetry_stats():
    start_time = time.time()
    
    # DuckDB queries the Parquet file directly using standard SQL
    query = """
        SELECT 
            module,
            COUNT(*) as total_transactions,
            AVG(processing_time_ms) as avg_latency_ms,
            SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) as failure_count
        FROM 'data/erp_telemetry.parquet'
        GROUP BY module
        ORDER BY total_transactions DESC
    """
    
    # Execute and fetch as dictionary
    result = con.execute(query).df().to_dict(orient="records")
    
    execution_time = round((time.time() - start_time) * 1000, 2)
    
    return {
        "execution_time_ms": execution_time,
        "data": result
    }

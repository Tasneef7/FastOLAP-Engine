# FastOLAP-Engine: High-Throughput Analytical Microservice

FastOLAP is a lightweight, ultra-fast analytical processing engine. It bypasses traditional relational databases by leveraging DuckDB and Polars to execute vectorized SQL queries directly against heavily compressed Parquet files. A FastAPI backend serves the aggregations with sub-second latency.

## 🏗️ Architecture & Data Flow

1. **Storage (Apache Parquet):** Raw, high-volume transactional logs (1M+ rows) are compressed via Polars into columnar Parquet files, drastically reducing storage footprint.
2. **Query Engine (DuckDB):** An embedded OLAP engine runs vectorized SQL aggregations directly on the Parquet files in memory, eliminating network overhead and database bottlenecks.
3. **Serving API (FastAPI):** Exposes REST endpoints that trigger the DuckDB engine, returning heavy mathematical aggregations to downstream applications in milliseconds.

---

## 📂 Repository Structure

```text
fastolap-engine/
├── app/
│   ├── main.py                  # FastAPI application and DuckDB execution logic
│   └── generate_data.py         # Polars script to generate massive Parquet datasets
├── data/                        # Directory for .parquet storage
├── docker-compose.yml           # Infrastructure deployment
├── Dockerfile                   # Application containerization
├── requirements.txt             # Python dependencies
└── README.md
```

---

## 🚀 Execution Commands

### Step 1: Generate the Analytical Dataset

Before starting the API, generate the 1-million-row synthetic Parquet dataset locally.

```bash
# Install dependencies locally for data generation
pip install -r requirements.txt

# Run the generation script
python app/generate_data.py
```

### Step 2: Start the API Server

Deploy the microservice using Docker.

```bash
docker-compose up --build -d
```

### Step 3: Test the Latency

Open your browser or use `curl` to hit the API endpoint. You will see DuckDB aggregate 1 million rows in just a few milliseconds.

```bash
curl http://localhost:8000/api/v1/telemetry/stats
```
# FastOLAP-Engine

[![CI](https://github.com/Tasneef7/FastOLAP-Engine/actions/workflows/ci.yml/badge.svg)](https://github.com/Tasneef7/FastOLAP-Engine/actions/workflows/ci.yml)

An API that answers a lender's risk questions in milliseconds, directly from Parquet files and
without a database server.

**Stack:** DuckDB · Polars · FastAPI · Apache Parquet · Docker

## The problem

A lending company saves the state of every loan at the end of each month. After two years that is
millions of rows, and the risk team asks the same questions every month:

- How much of the book is overdue, and how much is NPA?
- Of the loans that were 30 days late last month, how many got worse?
- Which batch of loans is going bad faster than the others?

Running this on the production database slows down daily operations. Exporting it to Excel takes hours
and stops at about a million rows. A full data warehouse is expensive for a handful of reports.

## The result

6.2 million loan records (24 months) fit into 83 MB of Parquet. One API call finds the weak batch:

```bash
curl "http://localhost:8000/api/v1/portfolio/vintage?product=Business%20Loan&state=Rajasthan"
```

Share of business loans that were ever more than 90 days overdue within 12 months:

| Disbursed in | Rajasthan | Maharashtra |
|---|---:|---:|
| Jan–Mar 2025 | 6.6% | 6.5% |
| Apr–Jun 2025 | 7.2% | 7.8% |
| **Jul–Sep 2025** | **22.9%** | 7.5% |
| Oct–Dec 2025 | 4.8% | 7.6% |

The loans disbursed in Rajasthan between July and September default three times as often. In the
overall NPA figure this is invisible.

> **The data is synthetic.** [`generate_data.py`](scripts/generate_data.py) simulates how loans move
> between overdue stages and plants this weak batch on purpose. No real customer data is used.

## API

| Endpoint | Answers |
|---|---|
| `GET /api/v1/portfolio/summary` | Book size, PAR 30/60, gross NPA and the SMA buckets for a month |
| `GET /api/v1/portfolio/par-trend` | How overdue and NPA shares develop, per product or state |
| `GET /api/v1/portfolio/roll-rates` | Where last month's loans in each bucket are now |
| `GET /api/v1/portfolio/vintage` | Share of each disbursal quarter that ever became NPA |
| `GET /api/v1/portfolio/watchlist` | Segments that got worse the fastest |
| `GET /health` | Status and date range of the data |

Interactive documentation is at `/docs`. Overdue loans are grouped by the RBI rules: SMA-0 (1–30 days),
SMA-1 (31–60), SMA-2 (61–90) and NPA (more than 90).

## How fast is it?

The same 3.5 million rows (12 months) and the same queries in three formats. The script
fails if the results differ:

| Query | **Parquet + DuckDB** | CSV + DuckDB | SQLite with index |
|---|---:|---:|---:|
| Summary of one month | **13 ms** | 960 ms | 202 ms |
| Trend over 12 months | **126 ms** | 1,133 ms | 6,503 ms |
| Compare two months loan by loan | **32 ms** | 1,897 ms | 816 ms |
| Size on disk | **47 MB** | 300 MB | 369 MB |

Median times on a laptop (Intel i5-8300H, 4 cores). Run it yourself with `python -m scripts.benchmark`.

Parquet wins for two reasons. The files are split by month, so a question about one month opens one
file. And the format stores each column separately, so a query reads only the columns it needs.

**Under load** the limit is the CPU. With 8 clients sending requests at the same time on the same
laptop, which also ran the clients, half of the requests were answered within:

| Endpoint | Typical (p50) | Slow (p95) |
|---|---:|---:|
| `summary` | 130 ms | 165 ms |
| `watchlist` | 135 ms | 174 ms |
| `roll-rates` | 245 ms | 304 ms |
| `vintage` | 495 ms | 747 ms |
| `par-trend` | 1,040 ms | 1,585 ms |

`par-trend` reads all 24 months. Past months never change, so with more users the first improvement
would be to cache its result.

## How it works

```mermaid
flowchart LR
    GEN[Polars<br/>loan simulation] --> PQ[(Parquet<br/>one folder per month)]
    PQ --> DDB[DuckDB<br/>inside the API process]
    DDB --> API[FastAPI]
    API --> BI[Dashboards, scripts, Excel]
```

- **DuckDB runs inside the API.** There is no database server to operate. Every request gets its own
  cursor, because a DuckDB connection cannot be shared between threads.
- **Request values are never pasted into SQL.** They are passed as parameters, and column names come
  from a fixed list.
- **Files appear complete or not at all.** The generator writes a temporary file and renames it.
- **Vintage uses only loans disbursed inside the data period.** For older loans the first months are
  missing, and with them the early defaults. Including them would make old batches look too good.

## Run it

```bash
git clone https://github.com/Tasneef7/FastOLAP-Engine.git
cd FastOLAP-Engine
docker compose up --build -d
```

The first start creates the data and takes about a minute. Then open <http://localhost:8000/docs>.

Without Docker, with Python 3.12:

```bash
pip install -r requirements.txt
python -m scripts.generate_data
uvicorn app.main:app
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The tests calculate every metric a second time with Polars and compare it with the API. If the SQL
were wrong, the two would disagree. CI also starts the Docker stack and queries the running API.

## Project structure

```text
app/main.py                 Endpoints
app/queries.py              SQL for the risk metrics
app/engine.py               DuckDB connection and the view over the Parquet files
app/schemas.py              Response models
scripts/generate_data.py    Loan simulation
scripts/benchmark.py        Parquet, CSV and SQLite compared
scripts/load_test.py        Response times with several clients
```

## License

[MIT](LICENSE)

"""Compare the API's queries on Parquet, CSV and an indexed row store (SQLite).

All three hold exactly the same rows. Each query runs once to warm up, then repeats and reports
the median. Fast queries repeat `--runs` times. Slow ones stop after three repeats once they have
used their time budget. `--months` limits the data because filling SQLite takes the longest.

    python -m scripts.benchmark
"""

import argparse
import shutil
import sqlite3
import statistics
import time
from collections.abc import Callable
from pathlib import Path

import duckdb

SUMMARY = """
SELECT count(*), sum(outstanding_principal),
       sum(CASE WHEN dpd > 30 THEN outstanding_principal ELSE 0 END)
FROM {source} WHERE snapshot_month = '2026-12-01'
"""
TREND = """
SELECT snapshot_month, product, sum(outstanding_principal),
       sum(CASE WHEN dpd > 30 THEN outstanding_principal ELSE 0 END)
FROM {source} GROUP BY snapshot_month, product
"""
ROLL_RATES = """
SELECT before.overdue, after.overdue, count(*)
FROM (SELECT loan_id, {bucket} AS overdue FROM {source} WHERE snapshot_month = '2026-11-01') before
JOIN (SELECT loan_id, {bucket} AS overdue FROM {source} WHERE snapshot_month = '2026-12-01') after
  ON before.loan_id = after.loan_id
GROUP BY before.overdue, after.overdue
"""
BUCKET = (
    "CASE WHEN dpd = 0 THEN 0 WHEN dpd <= 30 THEN 1 WHEN dpd <= 60 THEN 2 "
    "WHEN dpd <= 90 THEN 3 ELSE 4 END"
)
QUERIES = {
    "One-month summary": SUMMARY,
    "Full trend by product": TREND,
    "Month-on-month join": ROLL_RATES,
}


def build_sqlite(con: duckdb.DuckDBPyConnection, parquet: str, path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.executescript("PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;")
    db.execute(
        "CREATE TABLE loans (snapshot_month TEXT, loan_id INT, product TEXT, state TEXT, "
        "disbursal_month TEXT, disbursed_amount REAL, outstanding_principal REAL, emi REAL, "
        "dpd INT)"
    )
    cursor = con.execute(
        "SELECT snapshot_month::VARCHAR, loan_id, product, state, disbursal_month::VARCHAR, "
        f"disbursed_amount, outstanding_principal, emi, dpd FROM {parquet}"
    )
    while rows := cursor.fetchmany(200_000):
        db.executemany("INSERT INTO loans VALUES (?,?,?,?,?,?,?,?,?)", rows)
    db.execute("CREATE INDEX loans_month_loan ON loans (snapshot_month, loan_id)")
    db.commit()
    return db


MIN_RUNS, BUDGET_MS = 3, 5_000


def median_ms(run: Callable[[], object], runs: int) -> float:
    """Median of the timed repeats. The caller has already run the query once to warm up."""
    timings: list[float] = []
    while len(timings) < runs and (len(timings) < MIN_RUNS or sum(timings) < BUDGET_MS):
        started = time.perf_counter()
        run()
        timings.append((time.perf_counter() - started) * 1000)
    return statistics.median(timings)


def comparable(rows: list[tuple]) -> list[tuple]:
    """Ignore row order, date types and the last digits of floating point sums."""
    return sorted(
        tuple(round(v, -2) if isinstance(v, float) else str(v) for v in row) for row in rows
    )


def size_mb(*paths: Path) -> float:
    return sum(path.stat().st_size for path in paths) / 1e6


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--work-dir", type=Path, default=Path("bench_data"))
    parser.add_argument("--runs", type=int, default=9)
    parser.add_argument("--months", type=int, default=12, help="latest snapshots to compare")
    args = parser.parse_args()

    args.work_dir.mkdir(exist_ok=True)
    csv_path, sqlite_path = args.work_dir / "loans.csv", args.work_dir / "loans.sqlite"
    sqlite_path.unlink(missing_ok=True)
    snapshots = args.data_dir / "loan_snapshots"
    partitions = sorted(snapshots.iterdir())[-args.months :]
    files = [f"{partition.as_posix()}/*.parquet" for partition in partitions]
    parquet = f"read_parquet({files}, hive_partitioning = true)"

    con = duckdb.connect()
    con.execute("SET threads = 4")
    rows = con.execute(f"SELECT count(*) FROM {parquet}").fetchone()[0]
    con.execute(f"COPY (SELECT * FROM {parquet}) TO '{csv_path.as_posix()}' (HEADER)")
    db = build_sqlite(con, parquet, sqlite_path)

    stores = {
        "Parquet + DuckDB": (con, parquet),
        "CSV + DuckDB": (con, f"read_csv('{csv_path.as_posix()}')"),
        "SQLite + index": (db, "loans"),
    }
    sizes = {
        "Parquet + DuckDB": size_mb(*(file for p in partitions for file in p.glob("*.parquet"))),
        "CSV + DuckDB": size_mb(csv_path),
        "SQLite + index": size_mb(sqlite_path),
    }
    print(
        f"{rows:,} rows in {len(partitions)} months, median of {MIN_RUNS} to {args.runs} runs, "
        "DuckDB limited to 4 threads\n"
    )
    print("| Query | " + " | ".join(sizes) + " |")
    print("|---|" + "---:|" * len(sizes))
    for name, sql in QUERIES.items():
        answers, cells = [], []
        for connection, source in stores.values():
            text = sql.format(source=source, bucket=BUCKET)

            def run(connection=connection, text=text) -> list[tuple]:
                return connection.execute(text).fetchall()

            answers.append(comparable(run()))
            cells.append(f"{median_ms(run, args.runs):,.0f} ms")
        if any(answer != answers[0] for answer in answers):
            raise RuntimeError(f"{name}: the formats returned different results")
        print(f"| {name} | " + " | ".join(cells) + " |")
    print("| Size on disk | " + " | ".join(f"{size:,.0f} MB" for size in sizes.values()) + " |")

    db.close()
    shutil.rmtree(args.work_dir)


if __name__ == "__main__":
    main()

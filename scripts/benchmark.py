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
SELECT min(a.dpd / 31, 3), min(b.dpd / 31, 3), count(*)
FROM (SELECT * FROM {source} WHERE snapshot_month = '2026-11-01') a
JOIN (SELECT * FROM {source} WHERE snapshot_month = '2026-12-01') b ON a.loan_id = b.loan_id
GROUP BY 1, 2
"""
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
    # DuckDB has no two-argument scalar min(), which SQLite uses for the bucket number.
    con.execute("CREATE MACRO bucket(dpd) AS least(dpd // 31, 3)")
    rows = con.execute(f"SELECT count(*) FROM {parquet}").fetchone()[0]
    con.execute(f"COPY (SELECT * FROM {parquet}) TO '{csv_path.as_posix()}' (HEADER)")
    db = build_sqlite(con, parquet, sqlite_path)

    sources = {"Parquet + DuckDB": parquet, "CSV + DuckDB": f"read_csv('{csv_path.as_posix()}')"}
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
        duck_sql = sql.replace("min(a.dpd / 31, 3)", "bucket(a.dpd)").replace(
            "min(b.dpd / 31, 3)", "bucket(b.dpd)"
        )
        answers, cells = [], []
        for source in sources.values():
            text = duck_sql.format(source=source)
            answers.append(con.execute(text).fetchall())
            cells.append(median_ms(lambda text=text: con.execute(text).fetchall(), args.runs))
        text = sql.format(source="loans")
        answers.append(db.execute(text).fetchall())
        cells.append(median_ms(lambda text=text: db.execute(text).fetchall(), args.runs))
        counts = {sum(row[-1] if name.startswith("Month") else 1 for row in a) for a in answers}
        assert len(counts) == 1, f"{name}: the three stores returned different results"
        print(f"| {name} | " + " | ".join(f"{cell:,.0f} ms" for cell in cells) + " |")
    print("| Size on disk | " + " | ".join(f"{size:,.0f} MB" for size in sizes.values()) + " |")

    db.close()
    shutil.rmtree(args.work_dir)


if __name__ == "__main__":
    main()

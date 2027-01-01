"""Thin wrapper around an in-memory DuckDB that queries the Parquet files in place."""

import time
from typing import Any

import duckdb

from app.config import Settings

# RBI classifies an overdue account by days past due (DPD):
# SMA-0 (1-30), SMA-1 (31-60), SMA-2 (61-90) and NPA (more than 90).
SNAPSHOT_VIEW = """
CREATE VIEW loan_snapshots AS
SELECT
    *,
    CASE
        WHEN dpd = 0   THEN 'CURRENT'
        WHEN dpd <= 30 THEN 'SMA-0'
        WHEN dpd <= 60 THEN 'SMA-1'
        WHEN dpd <= 90 THEN 'SMA-2'
        ELSE 'NPA'
    END AS bucket
FROM read_parquet(
    '{glob}',
    hive_partitioning = true,
    hive_types = {{'snapshot_month': DATE}}
)
"""


class DatasetMissingError(RuntimeError):
    """Raised at startup when no Parquet files exist yet."""


class OlapEngine:
    def __init__(self, settings: Settings) -> None:
        self._con = duckdb.connect(":memory:")
        self._con.execute(f"SET threads = {settings.duckdb_threads}")
        self._con.execute(f"SET memory_limit = '{settings.duckdb_memory_limit}'")
        try:
            self._con.execute(SNAPSHOT_VIEW.format(glob=settings.snapshot_glob))
        except duckdb.IOException as exc:
            raise DatasetMissingError(
                f"No Parquet files match {settings.snapshot_glob}. "
                "Run `python -m scripts.generate_data` first."
            ) from exc

    def query(
        self, sql: str, params: dict[str, Any] | None = None
    ) -> tuple[list[dict[str, Any]], float]:
        """Run a query and return (rows, elapsed milliseconds).

        FastAPI runs sync endpoints in a thread pool and a DuckDB connection is not safe to
        share between threads, so every call gets its own cursor on the same database.
        """
        started = time.perf_counter()
        with self._con.cursor() as cursor:
            result = cursor.execute(sql, params or {})
            columns = [column[0] for column in result.description]
            rows = [dict(zip(columns, row, strict=True)) for row in result.fetchall()]
        return rows, round((time.perf_counter() - started) * 1000, 2)

    def close(self) -> None:
        self._con.close()

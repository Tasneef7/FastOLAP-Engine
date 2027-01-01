from datetime import date

import polars as pl
import pytest
from fastapi.testclient import TestClient

from scripts.generate_data import generate


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory):
    path = tmp_path_factory.mktemp("data")
    generate(path, loans=20_000, months=24, last_month=date(2026, 12, 1), seed=7)
    return path


@pytest.fixture(scope="session")
def client(data_dir):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("FASTOLAP_DATA_DIR", str(data_dir))
        from app.main import app

        with TestClient(app) as test_client:
            yield test_client


@pytest.fixture(scope="session")
def loans(data_dir) -> pl.DataFrame:
    """The same rows read with Polars, to recompute every metric without DuckDB."""
    files = sorted((data_dir / "loan_snapshots").glob("*/*.parquet"))
    return pl.concat(
        pl.read_parquet(file, hive_partitioning=False).with_columns(
            pl.lit(date.fromisoformat(file.parent.name.split("=")[1])).alias("snapshot_month")
        )
        for file in files
    )

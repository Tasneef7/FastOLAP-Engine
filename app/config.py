"""Runtime settings, read from environment variables."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FASTOLAP_")

    data_dir: Path = Path("data")
    # DuckDB uses every core by default. Cap it so one query cannot starve the others.
    duckdb_threads: int = 4
    duckdb_memory_limit: str = "2GB"

    @property
    def snapshot_glob(self) -> str:
        return (self.data_dir / "loan_snapshots" / "*" / "*.parquet").as_posix()

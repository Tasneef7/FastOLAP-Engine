"""Response models. They double as the contract shown in the Swagger UI at /docs."""

from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

Rounded = Annotated[float, AfterValidator(lambda value: round(value, 2))]
Bucket = Literal["CURRENT", "SMA-0", "SMA-1", "SMA-2", "NPA"]


class Timed(BaseModel):
    query_ms: float = Field(description="Time spent inside DuckDB, in milliseconds")


class Health(BaseModel):
    status: Literal["ok"]
    total_rows: int
    first_month: date
    last_month: date
    months: int


class BucketShare(BaseModel):
    bucket: Bucket
    loans: int
    outstanding: Rounded
    share_pct: Rounded


class PortfolioSummary(Timed):
    month: date
    active_loans: int
    aum: Rounded = Field(description="Assets under management: total outstanding principal")
    par_30_pct: Rounded = Field(description="Share of outstanding principal more than 30 DPD")
    par_60_pct: Rounded
    gnpa_pct: Rounded = Field(description="Gross NPA: share of outstanding more than 90 DPD")
    buckets: list[BucketShare]


class TrendPoint(BaseModel):
    month: date
    segment: str
    aum: Rounded
    par_30_pct: Rounded
    gnpa_pct: Rounded


class ParTrend(Timed):
    group_by: str
    data: list[TrendPoint]


class RollRate(BaseModel):
    from_bucket: Bucket
    to_bucket: Bucket | Literal["EXITED"]
    loans: int
    opening_outstanding: Rounded
    pct_of_loans: Rounded


class RollRates(Timed):
    previous_month: date
    month: date
    data: list[RollRate]


class VintagePoint(BaseModel):
    cohort: date = Field(description="First day of the disbursal quarter")
    loans: int
    months_on_book: int
    ever_90_pct: Rounded


class Vintage(Timed):
    data: list[VintagePoint]


class WatchlistItem(BaseModel):
    product: str
    state: str
    loans: int
    aum: Rounded
    par_30_pct: Rounded
    change_pct_points: Rounded


class Watchlist(Timed):
    month: date
    compare_month: date
    data: list[WatchlistItem]

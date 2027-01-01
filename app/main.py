"""REST API for loan portfolio risk metrics."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request

from app import queries, schemas
from app.config import Settings
from app.engine import OlapEngine

MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"
Month = Annotated[str, Query(pattern=MONTH_PATTERN, examples=["2026-12"])]
OptionalMonth = Annotated[str | None, Query(pattern=MONTH_PATTERN)]
SegmentFilter = Annotated[str | None, Query(max_length=50)]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.engine = OlapEngine(Settings())
    yield
    app.state.engine.close()


app = FastAPI(
    title="FastOLAP Engine",
    description="Loan portfolio risk metrics served by DuckDB straight from Parquet.",
    version="1.0.0",
    lifespan=lifespan,
)


def get_engine(request: Request) -> OlapEngine:
    return request.app.state.engine


Engine = Annotated[OlapEngine, Depends(get_engine)]


def parse_month(value: str | None) -> date | None:
    return date.fromisoformat(f"{value}-01") if value else None


def months_before(month: date, count: int) -> date:
    index = month.year * 12 + (month.month - 1) - count
    return date(index // 12, index % 12 + 1, 1)


def require_rows(rows: list[dict[str, Any]], detail: str) -> list[dict[str, Any]]:
    if not rows:
        raise HTTPException(status_code=404, detail=detail)
    return rows


@app.get("/health")
def health(engine: Engine) -> schemas.Health:
    rows, _ = engine.query(queries.DATASET_INFO)
    return schemas.Health(status="ok", **rows[0])


@app.get("/api/v1/portfolio/summary")
def portfolio_summary(
    engine: Engine, month: Month, product: SegmentFilter = None, state: SegmentFilter = None
) -> schemas.PortfolioSummary:
    """Book size, PAR 30/60 and gross NPA for one month, with the RBI bucket split."""
    params = {"month": parse_month(month), "product": product, "state": state}
    totals, totals_ms = engine.query(queries.SUMMARY, params)
    buckets, buckets_ms = engine.query(queries.BUCKETS, params)
    require_rows(buckets, "No loans match this month and filter")
    # A SUM with FILTER returns NULL when no loan is in that range, which means 0 percent.
    summary = {key: value or 0 for key, value in totals[0].items()}
    return schemas.PortfolioSummary(
        month=params["month"],
        buckets=buckets,
        query_ms=round(totals_ms + buckets_ms, 2),
        **summary,
    )


@app.get("/api/v1/portfolio/par-trend")
def par_trend(
    engine: Engine,
    group_by: Literal["portfolio", "product", "state"] = "portfolio",
    from_month: OptionalMonth = None,
    to_month: OptionalMonth = None,
) -> schemas.ParTrend:
    """PAR 30 and gross NPA over time, for the whole book or per product or state."""
    sql = queries.PAR_TREND.format(group_column=queries.GROUP_COLUMNS[group_by])
    rows, query_ms = engine.query(
        sql, {"from_month": parse_month(from_month), "to_month": parse_month(to_month)}
    )
    require_rows(rows, "No data in this month range")
    data = [{key: value or 0 for key, value in row.items()} for row in rows]
    return schemas.ParTrend(group_by=group_by, data=data, query_ms=query_ms)


@app.get("/api/v1/portfolio/roll-rates")
def roll_rates(
    engine: Engine, month: Month, product: SegmentFilter = None, state: SegmentFilter = None
) -> schemas.RollRates:
    """How loans moved between overdue buckets from the previous month to this one."""
    current = parse_month(month)
    previous = months_before(current, 1)
    require_month(engine, current)
    rows, query_ms = engine.query(
        queries.ROLL_RATES,
        {"month": current, "previous_month": previous, "product": product, "state": state},
    )
    require_rows(rows, "No loans in the previous month for this filter")
    return schemas.RollRates(previous_month=previous, month=current, data=rows, query_ms=query_ms)


@app.get("/api/v1/portfolio/vintage")
def vintage(
    engine: Engine, product: SegmentFilter = None, state: SegmentFilter = None
) -> schemas.Vintage:
    """Share of each disbursal quarter that ever crossed 90 DPD, by months on book."""
    rows, query_ms = engine.query(queries.VINTAGE, {"product": product, "state": state})
    require_rows(rows, "No cohort is old enough for this filter")
    return schemas.Vintage(data=rows, query_ms=query_ms)


@app.get("/api/v1/portfolio/watchlist")
def watchlist(
    engine: Engine,
    month: Month,
    lookback_months: Annotated[int, Query(ge=1, le=12)] = 3,
    min_loans: Annotated[int, Query(ge=1)] = 100,
    limit: Annotated[int, Query(ge=1, le=50)] = 5,
) -> schemas.Watchlist:
    """Product and state segments where PAR 30 rose the most over the lookback period."""
    current = parse_month(month)
    compare = months_before(current, lookback_months)
    rows, query_ms = engine.query(
        queries.WATCHLIST,
        {"month": current, "compare_month": compare, "min_loans": min_loans, "limit": limit},
    )
    require_rows(rows, "No segment has data in both months")
    return schemas.Watchlist(month=current, compare_month=compare, data=rows, query_ms=query_ms)


def require_month(engine: OlapEngine, month: date) -> None:
    """Without this, a month with no file would look like every loan had left the book."""
    rows, _ = engine.query(
        "SELECT 1 AS found FROM loan_snapshots WHERE snapshot_month = $month LIMIT 1",
        {"month": month},
    )
    require_rows(rows, f"No snapshot for {month:%Y-%m}")

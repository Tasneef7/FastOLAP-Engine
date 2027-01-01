"""Every metric is recomputed with Polars, so a wrong SQL query cannot agree with itself."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date

import polars as pl
import pytest

# The API rounds to two decimals.
TOLERANCE = 0.0051
MONTH = date(2026, 12, 1)
PREVIOUS = date(2026, 11, 1)


def get(client, path, **params):
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def par(frame: pl.DataFrame, days: int) -> float:
    overdue = frame.filter(pl.col("dpd") > days)["outstanding_principal"].sum()
    return 100 * overdue / frame["outstanding_principal"].sum()


def test_health_reports_dataset_range(client, loans):
    body = get(client, "/health")
    assert body["total_rows"] == loans.height
    assert (body["first_month"], body["last_month"]) == ("2025-01-01", "2026-12-01")


@pytest.mark.parametrize(
    "filters", [{}, {"product": "Business Loan"}, {"product": "Gold Loan", "state": "Gujarat"}]
)
def test_summary_matches_polars(client, loans, filters):
    expected = loans.filter(
        pl.col("snapshot_month") == MONTH, *[pl.col(k) == v for k, v in filters.items()]
    )
    body = get(client, "/api/v1/portfolio/summary", month="2026-12", **filters)
    assert body["active_loans"] == expected.height
    assert body["aum"] == pytest.approx(expected["outstanding_principal"].sum(), abs=TOLERANCE)
    assert body["par_30_pct"] == pytest.approx(par(expected, 30), abs=TOLERANCE)
    assert body["par_60_pct"] == pytest.approx(par(expected, 60), abs=TOLERANCE)
    assert body["gnpa_pct"] == pytest.approx(par(expected, 90), abs=TOLERANCE)
    assert sum(b["loans"] for b in body["buckets"]) == expected.height
    assert sum(b["share_pct"] for b in body["buckets"]) == pytest.approx(100, abs=0.03)


def test_bucket_boundaries_follow_rbi_rules(client, loans):
    december = loans.filter(pl.col("snapshot_month") == MONTH)
    ranges = {"CURRENT": (0, 0), "SMA-0": (1, 30), "SMA-1": (31, 60), "SMA-2": (61, 90)}
    body = get(client, "/api/v1/portfolio/summary", month="2026-12")
    counts = {b["bucket"]: b["loans"] for b in body["buckets"]}
    for bucket, (low, high) in ranges.items():
        assert counts[bucket] == december.filter(pl.col("dpd").is_between(low, high)).height
    assert counts["NPA"] == december.filter(pl.col("dpd") > 90).height


def test_par_trend_by_product(client, loans):
    body = get(client, "/api/v1/portfolio/par-trend", group_by="product", from_month="2026-10")
    assert len(body["data"]) == 3 * 4
    for point in body["data"]:
        segment = loans.filter(
            pl.col("snapshot_month") == date.fromisoformat(point["month"]),
            pl.col("product") == point["segment"],
        )
        assert point["par_30_pct"] == pytest.approx(par(segment, 30), abs=TOLERANCE)


def test_roll_rates_account_for_every_loan(client, loans):
    before = loans.filter(pl.col("snapshot_month") == PREVIOUS)
    after = loans.filter(pl.col("snapshot_month") == MONTH)
    body = get(client, "/api/v1/portfolio/roll-rates", month="2026-12")
    cells = {(r["from_bucket"], r["to_bucket"]): r for r in body["data"]}

    assert sum(r["loans"] for r in body["data"]) == before.height
    exited = before.join(after, on="loan_id", how="anti").height
    assert sum(r["loans"] for r in body["data"] if r["to_bucket"] == "EXITED") == exited
    slipped = (
        before.filter(pl.col("dpd").is_between(61, 90))
        .join(after.filter(pl.col("dpd") > 90), on="loan_id")
        .height
    )
    assert cells[("SMA-2", "NPA")]["loans"] == slipped
    # A loan can miss only one instalment a month, so no bucket can be skipped on the way up.
    assert ("CURRENT", "SMA-1") not in cells


def test_vintage_is_cumulative_and_matches_polars(client, loans):
    body = get(client, "/api/v1/portfolio/vintage", product="Business Loan")
    cohort = loans.filter(
        pl.col("product") == "Business Loan",
        pl.col("disbursal_month").is_between(date(2025, 7, 1), date(2025, 9, 1)),
    )
    defaulted = cohort.filter(
        pl.col("dpd") > 90,
        pl.col("snapshot_month") <= pl.col("disbursal_month").dt.offset_by("12mo"),
    )["loan_id"].n_unique()
    points = {(p["cohort"], p["months_on_book"]): p["ever_90_pct"] for p in body["data"]}
    assert points[("2025-07-01", 12)] == pytest.approx(
        100 * defaulted / cohort["loan_id"].n_unique(), abs=TOLERANCE
    )
    assert points[("2025-07-01", 6)] <= points[("2025-07-01", 9)] <= points[("2025-07-01", 12)]


def test_planted_weak_cohort_stands_out(client):
    def ever_90(state):
        body = get(client, "/api/v1/portfolio/vintage", product="Business Loan", state=state)
        return {(p["cohort"], p["months_on_book"]): p["ever_90_pct"] for p in body["data"]}

    weak, normal = ever_90("Rajasthan"), ever_90("Maharashtra")
    assert weak[("2025-07-01", 12)] > 2 * normal[("2025-07-01", 12)]


def test_watchlist_is_sorted_by_deterioration(client):
    body = get(client, "/api/v1/portfolio/watchlist", month="2026-03", min_loans=50, limit=10)
    changes = [item["change_pct_points"] for item in body["data"]]
    assert body["compare_month"] == "2025-12-01"
    assert changes == sorted(changes, reverse=True)
    assert all(item["loans"] >= 50 for item in body["data"])


@pytest.mark.parametrize(
    ("path", "params", "status"),
    [
        ("summary", {"month": "2026-13"}, 422),
        ("summary", {"month": "2030-01"}, 404),
        ("summary", {"month": "2026-12", "product": "x' OR 1=1 --"}, 404),
        ("par-trend", {"group_by": "loan_id"}, 422),
        ("roll-rates", {"month": "2027-01"}, 404),
        ("roll-rates", {"month": "2025-01"}, 404),
    ],
)
def test_bad_requests_are_rejected(client, path, params, status):
    assert client.get(f"/api/v1/portfolio/{path}", params=params).status_code == status


def test_concurrent_requests_do_not_mix_results(client):
    months = [f"2026-{m:02d}" for m in range(1, 13)] * 4
    expected = {
        m: get(client, "/api/v1/portfolio/summary", month=m)["active_loans"] for m in months
    }
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = pool.map(
            lambda m: (m, get(client, "/api/v1/portfolio/summary", month=m)["active_loans"]), months
        )
    assert all(expected[month] == loans for month, loans in results)

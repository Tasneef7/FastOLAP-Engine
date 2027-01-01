"""SQL for the risk metrics.

Values from the request are always bound as parameters. The only text ever formatted into a
query is a column name, and that comes from the GROUP_COLUMNS whitelist.
"""

GROUP_COLUMNS = {"product": "product", "state": "state", "portfolio": "'ALL'"}

DATASET_INFO = """
SELECT
    count(*) AS total_rows,
    min(snapshot_month) AS first_month,
    max(snapshot_month) AS last_month,
    count(DISTINCT snapshot_month) AS months
FROM loan_snapshots
"""


def _overdue_pct(days: int) -> str:
    """Portfolio at risk: share of outstanding principal more than `days` past due."""
    return (
        f"100 * sum(outstanding_principal) FILTER (WHERE dpd > {days}) / sum(outstanding_principal)"
    )


# A NULL parameter switches that filter off.
_FILTERS = """
    ($product IS NULL OR product = $product)
    AND ($state IS NULL OR state = $state)
"""

SUMMARY = f"""
SELECT
    count(*) AS active_loans,
    sum(outstanding_principal) AS aum,
    {_overdue_pct(30)} AS par_30_pct,
    {_overdue_pct(60)} AS par_60_pct,
    {_overdue_pct(90)} AS gnpa_pct
FROM loan_snapshots
WHERE snapshot_month = $month AND {_FILTERS}
"""

BUCKETS = f"""
SELECT
    bucket,
    count(*) AS loans,
    sum(outstanding_principal) AS outstanding,
    100 * sum(outstanding_principal) / sum(sum(outstanding_principal)) OVER () AS share_pct
FROM loan_snapshots
WHERE snapshot_month = $month AND {_FILTERS}
GROUP BY bucket
ORDER BY min(dpd)
"""

PAR_TREND = f"""
SELECT
    snapshot_month AS month,
    {{group_column}} AS segment,
    sum(outstanding_principal) AS aum,
    {_overdue_pct(30)} AS par_30_pct,
    {_overdue_pct(90)} AS gnpa_pct
FROM loan_snapshots
WHERE ($from_month IS NULL OR snapshot_month >= $from_month)
  AND ($to_month   IS NULL OR snapshot_month <= $to_month)
GROUP BY ALL
ORDER BY month, segment
"""

# Where did last month's loans in each bucket end up this month?
# EXITED means the loan is no longer on the book: repaid in full or written off.
ROLL_RATES = f"""
WITH previous AS (
    SELECT loan_id, bucket, dpd, outstanding_principal
    FROM loan_snapshots
    WHERE snapshot_month = $previous_month AND {_FILTERS}
),
latest AS (
    SELECT loan_id, bucket, dpd
    FROM loan_snapshots
    WHERE snapshot_month = $month
)
SELECT
    previous.bucket AS from_bucket,
    coalesce(latest.bucket, 'EXITED') AS to_bucket,
    count(*) AS loans,
    sum(previous.outstanding_principal) AS opening_outstanding,
    100 * count(*) / sum(count(*)) OVER (PARTITION BY previous.bucket) AS pct_of_loans
FROM previous
LEFT JOIN latest USING (loan_id)
GROUP BY previous.bucket, latest.bucket
ORDER BY min(previous.dpd), min(latest.dpd) NULLS LAST
"""

# Share of each disbursal cohort that has EVER crossed 90 DPD, by months on book.
# Only cohorts disbursed inside the data window are used. For older loans the early months,
# including defaults that already left the book, were never observed.
VINTAGE = f"""
WITH loans AS (
    SELECT
        loan_id,
        date_trunc('quarter', any_value(disbursal_month)) AS cohort,
        min(date_diff('month', disbursal_month, snapshot_month))
            FILTER (WHERE dpd > 90) AS first_npa_mob
    FROM loan_snapshots
    WHERE disbursal_month >= (SELECT min(snapshot_month) FROM loan_snapshots)
      AND {_FILTERS}
    GROUP BY loan_id
),
cohorts AS (
    SELECT
        cohort,
        count(*) AS loans,
        -- Youngest loans in the cohort set how far the whole cohort can be compared.
        date_diff('month', cohort + INTERVAL 2 MONTH,
                  (SELECT max(snapshot_month) FROM loan_snapshots)) AS max_mob
    FROM loans
    GROUP BY cohort
)
SELECT
    cohorts.cohort,
    cohorts.loans,
    checkpoint.mob AS months_on_book,
    100 * count(*) FILTER (WHERE loans.first_npa_mob <= checkpoint.mob)
        / cohorts.loans AS ever_90_pct
FROM cohorts
JOIN loans USING (cohort)
CROSS JOIN (SELECT unnest([6, 9, 12, 18]) AS mob) AS checkpoint
WHERE checkpoint.mob <= cohorts.max_mob
GROUP BY cohorts.cohort, cohorts.loans, checkpoint.mob
ORDER BY cohorts.cohort, months_on_book
"""

WATCHLIST = f"""
WITH segments AS (
    SELECT
        snapshot_month,
        product,
        state,
        count(*) AS loans,
        sum(outstanding_principal) AS aum,
        {_overdue_pct(30)} AS par_30_pct
    FROM loan_snapshots
    WHERE snapshot_month IN ($month, $compare_month)
    GROUP BY ALL
)
SELECT
    now.product,
    now.state,
    now.loans,
    now.aum,
    coalesce(now.par_30_pct, 0) AS par_30_pct,
    coalesce(now.par_30_pct, 0) - coalesce(before.par_30_pct, 0) AS change_pct_points
FROM segments AS now
JOIN segments AS before
  ON  before.product = now.product
  AND before.state = now.state
  AND before.snapshot_month = $compare_month
WHERE now.snapshot_month = $month
  AND now.loans >= $min_loans
ORDER BY change_pct_points DESC
LIMIT $limit
"""

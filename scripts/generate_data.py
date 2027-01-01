"""Simulate a lending book and write one Parquet partition per month-end snapshot.

The data is synthetic. Each month every loan either pays its instalment, misses it, or clears
its arrears, so overdue buckets move the way they do in a real book. One weak cohort is planted
on purpose (see WEAK_COHORT) so the API has something real to find.

    python -m scripts.generate_data --loans 200000 --months 24
"""

import argparse
import shutil
import time
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl

#           name               mix   min_amt    max_amt    rate  terms (months)  risk
PRODUCTS = [
    ("Loan Against Property", 0.30, 500_000, 5_000_000, 0.125, (84, 120, 180), 0.9),
    ("Home Loan", 0.25, 800_000, 6_000_000, 0.090, (180, 240, 300), 0.6),
    ("Business Loan", 0.25, 100_000, 1_500_000, 0.180, (24, 36, 48), 1.5),
    ("Gold Loan", 0.20, 20_000, 400_000, 0.110, (12, 18, 24), 0.8),
]
STATES = [
    ("Maharashtra", 0.28),
    ("Gujarat", 0.18),
    ("Karnataka", 0.16),
    ("Tamil Nadu", 0.14),
    ("Rajasthan", 0.12),
    ("Uttar Pradesh", 0.12),
]
# Business loans disbursed in Rajasthan in Jul-Sep 2025 miss instalments 4x as often.
WEAK_COHORT = {
    "product": "Business Loan",
    "state": "Rajasthan",
    "from": date(2025, 7, 1),
    "to": date(2025, 9, 1),
    "risk": 4.0,
}

BASE_MISS = 0.025  # chance that a current loan misses an instalment
MISS_AGAIN = np.array([0.0, 0.35, 0.50, 0.65])  # by missed instalments already due: -, 1, 2, 3
CURE = np.array([0.0, 0.45, 0.25, 0.12])  # clears all arrears at once
NPA_CURE, NPA_WRITE_OFF = 0.03, 0.04  # monthly, once a loan is past 90 DPD


def month_number(value: date) -> int:
    return value.year * 12 + value.month - 1


def month_date(number: int) -> date:
    return date(number // 12, number % 12 + 1, 1)


class Book:
    """Column arrays for every loan ever created, plus a mask of the ones still on the book."""

    def __init__(self, seed: int) -> None:
        self.rng = np.random.default_rng(seed)
        self.columns: dict[str, np.ndarray] = {}
        self.next_id = 1_000_001

    def originate(self, count: int, disbursal_month: np.ndarray) -> None:
        rng = self.rng
        product = rng.choice(len(PRODUCTS), count, p=[p[1] for p in PRODUCTS])
        state = rng.choice(len(STATES), count, p=[s[1] for s in STATES])
        low = np.array([p[2] for p in PRODUCTS])[product]
        high = np.array([p[3] for p in PRODUCTS])[product]
        # Log-uniform amounts: many small loans and a few large ones.
        amount = np.round(np.exp(rng.uniform(np.log(low), np.log(high))), -3)
        rate = np.array([p[4] for p in PRODUCTS])[product] / 12
        term = np.array([p[5] for p in PRODUCTS])[product, rng.integers(0, 3, count)]
        emi = amount * rate / (1 - (1 + rate) ** -term)

        weak = (
            (product == [p[0] for p in PRODUCTS].index(WEAK_COHORT["product"]))
            & (state == [s[0] for s in STATES].index(WEAK_COHORT["state"]))
            & (disbursal_month >= month_number(WEAK_COHORT["from"]))
            & (disbursal_month <= month_number(WEAK_COHORT["to"]))
        )
        risk = np.array([p[6] for p in PRODUCTS])[product] * np.where(weak, WEAK_COHORT["risk"], 1)

        new = {
            "loan_id": np.arange(self.next_id, self.next_id + count),
            "product": product,
            "state": state,
            "disbursal_month": disbursal_month,
            "amount": amount,
            "principal": amount.copy(),
            "rate": rate,
            "emi": emi,
            "risk": risk,
            "missed": np.zeros(count, dtype=np.int64),
            "due_day": rng.integers(1, 29, count),
            "active": np.ones(count, dtype=bool),
        }
        self.next_id += count
        self.columns = (
            {key: np.concatenate([self.columns[key], new[key]]) for key in new}
            if self.columns
            else new
        )

    def advance_one_month(self, month: int) -> None:
        c, rng = self.columns, self.rng
        due = c["active"] & (c["disbursal_month"] < month)
        roll = rng.random(due.size)
        missed = c["missed"]
        regular, npa = due & (missed <= 3), due & (missed > 3)
        stage = np.minimum(missed, 3)

        miss_chance = np.where(missed == 0, BASE_MISS * c["risk"], MISS_AGAIN[stage])
        misses = regular & (roll < miss_chance)
        cures = regular & ~misses & (missed > 0) & (roll < miss_chance + CURE[stage])
        pays = regular & ~misses
        npa_cures = npa & (roll < NPA_CURE)
        written_off = npa & (roll > 1 - NPA_WRITE_OFF)

        interest = c["principal"] * c["rate"]
        c["principal"] = np.where(pays, c["principal"] - (c["emi"] - interest), c["principal"])
        c["missed"] = np.where(misses | (npa & ~npa_cures), missed + 1, missed)
        c["missed"][cures | npa_cures] = 0
        c["active"] &= ~written_off & (c["principal"] > 1)

    def snapshot(self, month: int) -> pl.DataFrame:
        c = self.columns
        mask = c["active"] & (c["disbursal_month"] <= month)
        missed = c["missed"][mask]
        # The oldest unpaid instalment was due on due_day, so month-end DPD sits inside its bucket.
        dpd = np.where(missed == 0, 0, missed * 30 - c["due_day"][mask] + 1)
        months_since_1970 = c["disbursal_month"][mask] - 1970 * 12
        disbursal = months_since_1970.astype("datetime64[M]").astype("datetime64[D]")
        return pl.DataFrame(
            {
                "loan_id": c["loan_id"][mask].astype(np.int32),
                "product": pl.Series([p[0] for p in PRODUCTS])[c["product"][mask]],
                "state": pl.Series([s[0] for s in STATES])[c["state"][mask]],
                "disbursal_month": disbursal,
                "disbursed_amount": c["amount"][mask],
                "outstanding_principal": c["principal"][mask].round(2),
                "emi": c["emi"][mask].round(2),
                "dpd": dpd.astype(np.int16),
            }
        ).sort("product", "state", "loan_id")


def write_partition(frame: pl.DataFrame, root: Path, month: date) -> None:
    partition = root / f"snapshot_month={month:%Y-%m-%d}"
    partition.mkdir(parents=True, exist_ok=True)
    temporary = partition / "part-0.parquet.tmp"
    frame.write_parquet(temporary, compression="zstd", row_group_size=100_000)
    # Rename last, so a reader never sees a half-written file.
    temporary.replace(partition / "part-0.parquet")


def generate(output: Path, loans: int, months: int, last_month: date, seed: int = 42) -> int:
    root = output / "loan_snapshots"
    if root.exists():
        shutil.rmtree(root)
    book = Book(seed)
    last = month_number(last_month)
    first = last - months + 1
    warm_up = 24  # age the opening book so it starts with realistic arrears

    opening = book.rng.integers(first - warm_up, first, loans)
    book.originate(loans, np.sort(opening))
    total_rows = 0
    for month in range(first - warm_up + 1, last + 1):
        if month >= first:
            new_loans = loans // 25
            book.originate(new_loans, np.full(new_loans, month))
        book.advance_one_month(month)
        if month >= first:
            frame = book.snapshot(month)
            write_partition(frame, root, month_date(month))
            total_rows += frame.height
    return total_rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=Path("data"))
    parser.add_argument("--loans", type=int, default=200_000, help="loans in the opening book")
    parser.add_argument("--months", type=int, default=24)
    parser.add_argument("--last-month", type=date.fromisoformat, default=date(2026, 12, 1))
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    started = time.perf_counter()
    rows = generate(args.output, args.loans, args.months, args.last_month, args.seed)
    size_mb = sum(f.stat().st_size for f in args.output.rglob("*.parquet")) / 1e6
    print(
        f"{rows:,} rows in {args.months} monthly partitions, {size_mb:.0f} MB, "
        f"{time.perf_counter() - started:.1f}s"
    )


if __name__ == "__main__":
    main()

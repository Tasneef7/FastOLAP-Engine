"""Measure end-to-end HTTP latency of a running API with several clients at once.

python -m scripts.load_test --url http://127.0.0.1:8000 --requests 400 --clients 8
"""

import argparse
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ENDPOINTS = {
    "summary": "/api/v1/portfolio/summary?month=2026-{month:02d}",
    "par-trend": "/api/v1/portfolio/par-trend?group_by=product",
    "roll-rates": "/api/v1/portfolio/roll-rates?month=2026-{month:02d}",
    "vintage": "/api/v1/portfolio/vintage?product=Business%20Loan",
    "watchlist": "/api/v1/portfolio/watchlist?month=2026-{month:02d}",
}


def timed_get(url: str) -> float:
    started = time.perf_counter()
    with urllib.request.urlopen(url, timeout=30) as response:
        response.read()
    return (time.perf_counter() - started) * 1000


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    # Not "localhost": Windows tries IPv6 first and adds about two seconds to every connection.
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=200, help="requests per endpoint")
    parser.add_argument("--clients", type=int, default=8)
    args = parser.parse_args()

    print(f"{args.requests} requests per endpoint, {args.clients} concurrent clients\n")
    print("| Endpoint | p50 | p95 | Requests/s |\n|---|---:|---:|---:|")
    for name, path in ENDPOINTS.items():
        urls = [args.url + path.format(month=i % 12 + 1) for i in range(args.requests)]
        timed_get(urls[0])
        started = time.perf_counter()
        with ThreadPoolExecutor(args.clients) as pool:
            timings = list(pool.map(timed_get, urls))
        elapsed = time.perf_counter() - started
        cuts = statistics.quantiles(timings, n=100)
        print(f"| `{name}` | {cuts[49]:.0f} ms | {cuts[94]:.0f} ms | {len(urls) / elapsed:.0f} |")


if __name__ == "__main__":
    main()

"""Small read-only HTTP load check for a running local or CI QA instance."""
import argparse
import concurrent.futures
import json
import math
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def request(url: str, timeout: float) -> tuple[float, int, str | None]:
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            response.read()
            status = response.status
            error = None if status == 200 else f"HTTP {status}"
    except urllib.error.HTTPError as exc:
        status = exc.code
        error = f"HTTP {status}"
    except (OSError, TimeoutError) as exc:
        status = 0
        error = f"{type(exc).__name__}: {exc}"
    return (time.perf_counter() - started) * 1000, status, error


def run(url: str, requests: int, concurrency_levels: list[int], warmups: int,
        timeout: float) -> dict:
    results = []
    failures = 0
    for _ in range(warmups):
        _, _, _ = request(url, timeout)

    for concurrency in concurrency_levels:
        started = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            rows = list(pool.map(lambda _: request(url, timeout), range(requests)))
        elapsed = time.perf_counter() - started
        latencies = sorted(row[0] for row in rows)
        errors = [row[2] for row in rows if row[2] is not None]
        failures += len(errors)
        results.append({
            "concurrency": concurrency,
            "requests": requests,
            "duration_s": round(elapsed, 3),
            "rps": round(requests / elapsed, 2) if elapsed else 0,
            "median_ms": round(statistics.median(latencies), 2),
            "p95_ms": round(latencies[math.ceil(len(latencies) * 0.95) - 1], 2),
            "max_ms": round(max(latencies), 2),
            "errors": len(errors),
            "error_samples": errors[:5],
        })
    return {
        "url": url,
        "warmups_per_run": warmups,
        "total_requests": requests * len(concurrency_levels),
        "total_errors": failures,
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:18080/api/products?limit=24",
                        help="read-only endpoint to exercise")
    parser.add_argument("--requests", type=int, default=100, help="requests per concurrency level")
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 5, 10])
    parser.add_argument("--warmups", type=int, default=5, help="ignored warm-up requests per run")
    parser.add_argument("--timeout", type=float, default=15, help="request timeout in seconds")
    parser.add_argument("--output", type=Path, help="also save the JSON report to this path")
    args = parser.parse_args()

    if args.requests < 1 or args.warmups < 0 or args.timeout <= 0 or any(c < 1 for c in args.concurrency):
        parser.error("requests/concurrency must be positive, warmups non-negative, timeout positive")

    report = run(args.url, args.requests, args.concurrency, args.warmups, args.timeout)
    encoded = json.dumps(report, indent=2)
    print(encoded)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    if report["total_errors"]:
        print(f"Load check failed: {report['total_errors']} of {report['total_requests']} requests failed.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

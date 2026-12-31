"""Open-loop HTTP load generator (standard library only).

Sends prediction requests at a fixed rate for a fixed time and prints one JSON summary.
Every request uses a new connection, so each one is balanced by the Service on its own
(the hard case during a rollout: a new connection must never land on a pod that is going
away). The schedule is fixed in advance, so a slow response does not delay later requests
and hide a stall.

Environment: TARGET (base URL), API_KEY, RATE (requests/s, default 20), DURATION (s,
default 60), MODEL_PATH and BODY (JSON) to change the request. In a cluster, pass the
release's own key list as BOOTSTRAP_KEYS ("name:secret:role,...") with KEY_NAME to pick
one, so the key comes from the Secret and never appears in a manifest.
"""

import http.client
import json
import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

TARGET = urlsplit(os.environ.get("TARGET", "http://localhost:8000"))
API_KEY = os.environ.get("API_KEY", "")
if not API_KEY and os.environ.get("BOOTSTRAP_KEYS"):
    _wanted = os.environ.get("KEY_NAME", "loadtest")
    API_KEY = next(
        (
            spec.split(":")[1]
            for spec in os.environ["BOOTSTRAP_KEYS"].split(",")
            if spec.split(":")[0] == _wanted
        ),
        "",
    )
RATE = float(os.environ.get("RATE", "20"))
DURATION = float(os.environ.get("DURATION", "60"))
PATH = os.environ.get("MODEL_PATH", "/models/school-recommender/versions/production/predict")
BODY = os.environ.get("BODY", '{"school_name": "Accelerated Learning Center", "k": 3}').encode()
HEADERS = {"X-API-Key": API_KEY, "Content-Type": "application/json", "Connection": "close"}

lock = threading.Lock()
statuses: Counter[str] = Counter()
latencies: list[float] = []
failures_by_second: Counter[int] = Counter()
started = time.monotonic()


def one(planned: float) -> None:
    t0 = time.monotonic()
    try:
        conn = http.client.HTTPConnection(TARGET.hostname, TARGET.port or 80, timeout=10)
        conn.request("POST", PATH, body=BODY, headers=HEADERS)
        resp = conn.getresponse()
        resp.read()
        conn.close()
        outcome = str(resp.status)
    except Exception as e:
        outcome = type(e).__name__
    elapsed = time.monotonic() - t0
    with lock:
        statuses[outcome] += 1
        if outcome == "200":
            latencies.append(elapsed)
        else:
            failures_by_second[int(planned)] += 1


def percentile(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def main() -> None:
    total = int(RATE * DURATION)
    with ThreadPoolExecutor(max_workers=128) as pool:
        for i in range(total):
            planned = i / RATE
            delay = started + planned - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            pool.submit(one, planned)
    ok = statuses.get("200", 0)
    print(
        json.dumps(
            {
                "target": f"{TARGET.scheme}://{TARGET.netloc}{PATH}",
                "rate_per_second": RATE,
                "duration_seconds": DURATION,
                "requests": total,
                "ok": ok,
                "failed": total - ok,
                "outcomes": dict(statuses),
                "failures_by_second": dict(sorted(failures_by_second.items())),
                "latency_ms": {
                    "p50": round(percentile(latencies, 0.50) * 1000, 1),
                    "p95": round(percentile(latencies, 0.95) * 1000, 1),
                    "p99": round(percentile(latencies, 0.99) * 1000, 1),
                    "max": round(max(latencies, default=float("nan")) * 1000, 1),
                },
                "achieved_seconds": round(time.monotonic() - started, 1),
            }
        )
    )


if __name__ == "__main__":
    main()

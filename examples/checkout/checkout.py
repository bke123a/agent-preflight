import hashlib
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

VERSION = os.getenv("CHECKOUT_VERSION", "v1")
TIMEOUT_MS = int(os.getenv("PAYMENT_TIMEOUT_MS", "150"))
BUCKETS = (0.025, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 1.0)
lock = Lock()
counts = {"success": 0, "error": 0}
buckets = [0] * len(BUCKETS)
duration_sum = 0.0
priority_counts = {"success": 0, "error": 0}


def gateway_latency(request_id: str) -> int:
    # Both versions encounter the same deterministic downstream latency distribution.
    seed = int.from_bytes(hashlib.sha256(request_id.encode()).digest()[:4])
    return 55 if seed % 10 < 4 else 20 + seed % 16


def record(result: str, seconds: float, priority: bool) -> None:
    global duration_sum
    with lock:
        if priority:
            priority_counts[result] += 1
            return
        counts[result] += 1
        duration_sum += seconds
        for index, bucket in enumerate(BUCKETS):
            if seconds <= bucket:
                buckets[index] += 1


def metrics() -> str:
    with lock:
        total = sum(counts.values())
        lines = [
            "# TYPE checkout_requests_total counter",
            *(
                f'checkout_requests_total{{endpoint="checkout",result="{label}"}} {count}'
                for label, count in counts.items()
            ),
            "# TYPE checkout_duration_seconds histogram",
            *(
                f'checkout_duration_seconds_bucket{{endpoint="checkout",le="{bucket}"}} '
                f"{buckets[index]}"
                for index, bucket in enumerate(BUCKETS)
            ),
            f'checkout_duration_seconds_bucket{{endpoint="checkout",le="+Inf"}} {total}',
            f'checkout_duration_seconds_count{{endpoint="checkout"}} {total}',
            f'checkout_duration_seconds_sum{{endpoint="checkout"}} {duration_sum}',
        ]
        priority_total = sum(priority_counts.values())
        lines.extend(
            f'checkout_requests_total{{endpoint="priority",result="{label}"}} {count}'
            for label, count in priority_counts.items()
        )
        lines.extend(
            f'checkout_duration_seconds_bucket{{endpoint="priority",le="{bucket}"}} '
            f"{priority_total}"
            for bucket in (*BUCKETS, "+Inf")
        )
        lines.append(f'checkout_duration_seconds_count{{endpoint="priority"}} {priority_total}')
    return "\n".join(lines) + "\n"


class Checkout(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/health":
            self.send(200, b"ready", "text/plain")
        elif self.path == "/metrics":
            self.send(200, metrics().encode(), "text/plain; version=0.0.4")
        else:
            self.send(404, b"Not found", "text/plain")

    def do_POST(self) -> None:
        if self.path == "/priority":
            success = VERSION != "v3-priority"
            record("success" if success else "error", 0, priority=True)
            self.send(200 if success else 503, b"priority order", "text/plain")
            return
        if self.path != "/checkout":
            self.send(404, b"Not found", "text/plain")
            return
        request_id = self.headers.get("X-Order-ID", "checkout")
        latency = gateway_latency(request_id)
        started = time.monotonic()
        time.sleep(min(latency, TIMEOUT_MS) / 1_000)
        success = latency <= TIMEOUT_MS
        record("success" if success else "error", time.monotonic() - started, priority=False)
        body = {"version": VERSION, "payment": "approved" if success else "timeout"}
        self.send(200 if success else 504, json.dumps(body).encode(), "application/json")

    def send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Checkout-Version", VERSION)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        # Prometheus records aggregate request outcomes. Avoid logging order IDs.
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Checkout).serve_forever()

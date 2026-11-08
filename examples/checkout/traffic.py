import argparse
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPException
from itertools import count

HOST = "checkout.checkout.svc.cluster.local"


def checkout(sequence: int) -> tuple[str, int]:
    connection = HTTPConnection(HOST, 8080, timeout=2)
    try:
        path = "/priority" if sequence % 25 == 0 else "/checkout"
        connection.request("POST", path, headers={"X-Order-ID": str(sequence)})
        result = connection.getresponse()
        result.read()
        return result.getheader("X-Checkout-Version", "unknown"), result.status
    except (OSError, HTTPException):
        return "network-error", 0
    finally:
        connection.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rate", type=int, default=50)
    parser.add_argument("--seconds", type=int, default=0)
    args = parser.parse_args()
    if not 1 <= args.rate <= 120 or args.seconds < 0:
        parser.error("rate must be between 1 and 120 and seconds must be nonnegative")
    sequence = count(time.time_ns())
    totals = Counter()
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=16) as pool:
        for tick in count():
            batch = pool.map(checkout, (next(sequence) for _ in range(args.rate)))
            totals.update(f"{version}:{status}" for version, status in batch)
            if args.seconds and tick + 1 >= args.seconds:
                print(json.dumps(dict(totals)), flush=True)
                break
            if (tick + 1) % 15 == 0:
                print(json.dumps(dict(totals)), flush=True)
            time.sleep(max(0, start + tick + 1 - time.monotonic()))


if __name__ == "__main__":
    main()

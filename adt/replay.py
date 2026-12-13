"""Replay the ADT feed into the MLLP listener on an accelerated clock (FR-ADT1).

Sends raw_phi.adt_feed in order, each message when its simulated time comes round: with
``--speed 8640`` a simulated day passes every 10 seconds, so the default one-year feed takes
about an hour. Each message waits for its acknowledgement; a NAK of ``AE`` (the broker could
not take it) is sent again, up to three times. Prints the counts and the acknowledgement times.

Usage (normally through `make adt-replay`):
    uv run python -m adt.replay [--speed 8640] [--limit N]
"""

import argparse
import json
import os
import socket
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime

import psycopg

from adt.hl7 import MllpDecoder, frame, parse_ack
from hdp_env import warehouse_dsn

DEFAULT_SPEED = 8640.0
ACK_TIMEOUT_SECONDS = 30.0
RESENDS = 3


def offsets(event_times: Sequence[datetime], speed: float) -> list[float]:
    """When to send each message, in real seconds from the start of the replay."""
    if not event_times:
        return []
    first = event_times[0]
    return [(at - first).total_seconds() / speed for at in event_times]


def percentile(values: Sequence[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))] if ordered else 0.0


class Sender:
    """One MLLP connection: send a message, wait for its acknowledgement."""

    def __init__(self, host: str, port: int) -> None:
        self.sock = socket.create_connection((host, port), timeout=ACK_TIMEOUT_SECONDS)
        self.decoder = MllpDecoder()

    def send(self, message: str) -> str:
        self.sock.sendall(frame(message))
        while True:
            data = self.sock.recv(65536)
            if not data:
                raise ConnectionError("the listener closed the connection")
            for reply in self.decoder.feed(data):
                return reply

    def close(self) -> None:
        self.sock.close()


def replay(
    rows: Sequence[tuple[datetime, str]],
    speed: float,
    send: Callable[[str], str],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    codes: Counter[str] = Counter()
    ack_ms: list[float] = []
    start = clock()
    for offset, (_, message) in zip(offsets([at for at, _ in rows], speed), rows, strict=True):
        wait = start + offset - clock()
        if wait > 0:
            sleep(wait)
        for _ in range(RESENDS + 1):
            sent = clock()
            code = parse_ack(send(message))[0]
            ack_ms.append((clock() - sent) * 1000)
            if code != "AE":
                break
        codes[code] += 1
    return {
        "sent": len(rows),
        "acknowledgements": dict(sorted(codes.items())),
        "ack_ms_p50": round(statistics.median(ack_ms), 1) if ack_ms else 0.0,
        "ack_ms_p95": round(percentile(ack_ms, 0.95), 1),
        "seconds": round(clock() - start, 1),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--speed", type=float, default=DEFAULT_SPEED)
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args(argv)
    with psycopg.connect(warehouse_dsn()) as conn:
        rows = [
            (row[0], row[1])
            for row in conn.execute(
                "SELECT event_at, message FROM raw_phi.adt_feed ORDER BY seq LIMIT %s",
                (args.limit,),
            ).fetchall()
        ]
    if not rows:
        raise SystemExit("raw_phi.adt_feed is empty: run make adt-generate")
    sender = Sender(
        os.environ.get("HDP_MLLP_HOST", "127.0.0.1"), int(os.environ.get("HDP_MLLP_PORT", "42575"))
    )
    try:
        print(json.dumps(replay(rows, args.speed, sender.send), indent=2))
    finally:
        sender.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Empty the live census, the received-message log and the ADT queues, for a fresh replay.

The generated feed (raw_phi.adt_feed) and its truth are kept: `make adt-generate` replaces
those. Stop nothing first: the consumer simply finds the census empty.

Usage (normally through `make adt-reset`):
    uv run python -m adt.reset
"""

import json
import sys

import pika
import psycopg

from adt import broker
from hdp_env import warehouse_dsn

CENSUS_TABLES = (
    "census.visit_state",
    "census.bed_state",
    "census.bed_history",
    "census.applied_message",
    "census.held_event",
    "census.review",
    "raw_phi.adt_message",
)


def main() -> int:
    connection = pika.BlockingConnection(broker.parameters())
    try:
        channel = connection.channel()
        broker.declare(channel)
        purged = {
            queue: channel.queue_purge(queue).method.message_count
            for queue in (broker.EVENTS_QUEUE, broker.DEAD_QUEUE)
        }
    finally:
        connection.close()
    with psycopg.connect(warehouse_dsn()) as conn:
        conn.execute("TRUNCATE " + ", ".join(CENSUS_TABLES))
    print(json.dumps({"purged": purged, "emptied": list(CENSUS_TABLES)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The live ADT intake (FR-ADT2, ADR-004): RabbitMQ's queues as declared, and a message that is
not valid HL7v2 refused with a NAK, recorded and dead-lettered.

The accepted path is exercised by `make adt-replay`, whose messages the census consumer
applies; these tests send nothing that could change the census.
"""

import os
import uuid
from collections.abc import Iterator

import pika
import psycopg
import pytest

from adt import broker, hl7
from adt.replay import Sender
from hdp_env import warehouse_dsn

pytestmark = pytest.mark.adt


@pytest.fixture
def channel() -> Iterator[pika.adapters.blocking_connection.BlockingChannel]:
    connection = pika.BlockingConnection(broker.parameters())
    try:
        yield connection.channel()
    finally:
        connection.close()


@pytest.fixture
def sender() -> Iterator[Sender]:
    client = Sender(
        os.environ.get("HDP_MLLP_HOST", "127.0.0.1"), int(os.environ.get("HDP_MLLP_PORT", "42575"))
    )
    try:
        yield client
    finally:
        client.close()


def _depth(channel: pika.adapters.blocking_connection.BlockingChannel, queue: str) -> int:
    count = channel.queue_declare(queue, passive=True).method.message_count
    assert count is not None
    return count


def test_the_queues_exist_with_the_arguments_of_adr_004(
    channel: pika.adapters.blocking_connection.BlockingChannel,
) -> None:
    # Declaring again with the same arguments succeeds only if they match what exists.
    broker.declare(channel)
    _depth(channel, broker.EVENTS_QUEUE)
    _depth(channel, broker.DEAD_QUEUE)


def test_an_invalid_message_is_refused_recorded_and_dead_lettered(
    channel: pika.adapters.blocking_connection.BlockingChannel, sender: Sender
) -> None:
    control_id = f"TEST{uuid.uuid4().hex[:12]}"
    before = _depth(channel, broker.DEAD_QUEUE)
    text = f"MSH|^~\\&|TEST|TEST|HDP|HDP|20261213100000||ORU^R01|{control_id}|P|2.5.1\r"
    code, acked, reason = hl7.parse_ack(sender.send(text))
    assert (code, acked) == ("AR", control_id)
    assert "not an ADT" in reason
    assert _depth(channel, broker.DEAD_QUEUE) == before + 1
    with psycopg.connect(warehouse_dsn()) as conn:
        row = conn.execute(
            "SELECT status, reason FROM raw_phi.adt_message WHERE control_id = %s", (control_id,)
        ).fetchone()
    assert row == ("rejected", reason)

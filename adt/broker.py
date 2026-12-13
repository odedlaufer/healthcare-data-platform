"""RabbitMQ for the ADT feed (ADR-004): connection settings and the queues.

``adt.events`` is a durable quorum queue with a single active consumer, so messages are taken
in the order they were accepted; a message that fails ``x-delivery-limit`` times is
dead-lettered to ``adt.dead``, as are messages the listener refuses. Both are declared, with
the same arguments, by every client that uses them.

The password is the secret RABBITMQ_PASSWORD (hdp_env). The broker's address defaults to the
local stack's published port; the containers set ``HDP_AMQP_HOST`` and ``HDP_AMQP_PORT``.
"""

import os
from typing import Any

import pika

from hdp_env import secret

EVENTS_QUEUE = "adt.events"
DEAD_QUEUE = "adt.dead"
USER = "hdp"
DELIVERY_LIMIT = 5
EVENTS_ARGUMENTS: dict[str, Any] = {
    "x-queue-type": "quorum",
    "x-single-active-consumer": True,
    "x-delivery-limit": DELIVERY_LIMIT,
    "x-dead-letter-exchange": "",
    "x-dead-letter-routing-key": DEAD_QUEUE,
    "x-dead-letter-strategy": "at-least-once",
    "x-overflow": "reject-publish",
}
DEAD_ARGUMENTS: dict[str, Any] = {"x-queue-type": "quorum"}


def parameters() -> pika.ConnectionParameters:
    return pika.ConnectionParameters(
        host=os.environ.get("HDP_AMQP_HOST", "127.0.0.1"),
        port=int(os.environ.get("HDP_AMQP_PORT", "45672")),
        credentials=pika.PlainCredentials(USER, secret("RABBITMQ_PASSWORD")),
        heartbeat=600,
        connection_attempts=10,
        retry_delay=3,
    )


def declare(channel: pika.adapters.blocking_connection.BlockingChannel) -> None:
    channel.queue_declare(DEAD_QUEUE, durable=True, arguments=DEAD_ARGUMENTS)
    channel.queue_declare(EVENTS_QUEUE, durable=True, arguments=EVENTS_ARGUMENTS)

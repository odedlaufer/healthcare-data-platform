"""MLLP listener for the ADT feed (FR-ADT2).

Receives HL7v2 messages over MLLP and answers each with an acknowledgement:

- a valid ADT message is published to ``adt.events``, and acknowledged ``AA`` only once
  RabbitMQ has confirmed it (publisher confirms), so an ACK means the message is safe;
- a message that is not valid HL7v2 ADT gets a NAK (``AR``, with the reason) and is
  published to the dead-letter queue ``adt.dead``;
- if the broker cannot take a valid message, it gets ``AE`` and the sender sends it again.

Every message received is also recorded in raw_phi.adt_message with what was done with it;
the messages identify patients, so the table is steward-only and audited. Duplicates are
accepted here: the census consumer ignores a control id it has already applied (FR-ADT3).

Runs as the Compose service adt-listener (`make adt-up`), on port 2575 in the container.
"""

import logging
import os
import socket
import socketserver
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import pika
import psycopg

from adt import broker
from adt.hl7 import (
    FIELD,
    SEGMENT_END,
    HL7Error,
    Message,
    MllpDecoder,
    acknowledgement,
    frame,
    parse,
)
from hdp_env import warehouse_dsn

log = logging.getLogger("adt.listener")
PORT = 2575


@dataclass(frozen=True, slots=True)
class Received:
    received_at: datetime
    control_id: str
    event_type: str
    status: str
    reason: str
    message: str


def control_id_of(text: str) -> str:
    """MSH-10 read leniently, so even a refused message can be acknowledged by its id."""
    first = text.replace("\n", SEGMENT_END).split(SEGMENT_END, 1)[0]
    fields = first.split(FIELD)
    return fields[9] if first.startswith("MSH" + FIELD) and len(fields) > 9 else ""


class Intake:
    """What the listener does with one message; the broker and the store are passed in."""

    def __init__(
        self,
        publish: Callable[[str, Message, datetime], None],
        dead_letter: Callable[[str, str], None],
        record: Callable[[Received], None],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.publish = publish
        self.dead_letter = dead_letter
        self.record = record
        self.clock = clock

    def handle(self, text: str) -> str:
        received_at = self.clock()
        try:
            message = parse(text)
        except HL7Error as error:
            control_id = control_id_of(text)
            reason = str(error)
            try:
                self.dead_letter(text, reason)
                self.record(Received(received_at, control_id, "", "rejected", reason, text))
            except Exception:
                log.exception("could not set aside refused message %s", control_id)
                return acknowledgement("AE", control_id, "could not store the message")
            return acknowledgement("AR", control_id, reason)
        try:
            self.publish(text, message, received_at)
            self.record(
                Received(received_at, message.control_id, message.event_type, "accepted", "", text)
            )
        except Exception:
            log.exception("could not accept message %s", message.control_id)
            return acknowledgement("AE", message.control_id, "not accepted: send again", message)
        return acknowledgement("AA", message.control_id, "", message)


class Broker:
    """One confirmed channel to RabbitMQ, shared by the connection threads under a lock, and
    opened again when it has dropped."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._connection: pika.BlockingConnection | None = None
        self._channel: pika.adapters.blocking_connection.BlockingChannel | None = None

    def _open(self) -> pika.adapters.blocking_connection.BlockingChannel:
        if self._channel is None or not self._channel.is_open:
            self._connection = pika.BlockingConnection(broker.parameters())
            self._channel = self._connection.channel()
            self._channel.confirm_delivery()
            broker.declare(self._channel)
        return self._channel

    def _send(self, queue: str, body: str, properties: pika.BasicProperties) -> None:
        with self._lock:
            for attempt in (1, 2):
                try:
                    self._open().basic_publish(
                        exchange="",
                        routing_key=queue,
                        body=body.encode(),
                        properties=properties,
                        mandatory=True,
                    )
                    return
                except pika.exceptions.AMQPConnectionError:
                    self._channel = None
                    if attempt == 2:
                        raise

    def publish(self, text: str, message: Message, received_at: datetime) -> None:
        self._send(
            broker.EVENTS_QUEUE,
            text,
            pika.BasicProperties(
                delivery_mode=pika.DeliveryMode.Persistent,
                message_id=message.control_id,
                timestamp=int(received_at.timestamp()),
                headers={"received_at": received_at.isoformat(), "event_type": message.event_type},
            ),
        )

    def dead_letter(self, text: str, reason: str) -> None:
        self._send(
            broker.DEAD_QUEUE,
            text,
            pika.BasicProperties(
                delivery_mode=pika.DeliveryMode.Persistent, headers={"reason": reason}
            ),
        )


class Store:
    """raw_phi.adt_message, through one connection under a lock, opened again when needed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._conn: psycopg.Connection[tuple[object, ...]] | None = None

    def record(self, received: Received) -> None:
        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._conn is None or self._conn.closed:
                        self._conn = psycopg.connect(warehouse_dsn(), autocommit=True)
                    self._conn.execute(
                        "INSERT INTO raw_phi.adt_message (received_at, control_id, event_type,"
                        " status, reason, message) VALUES (%s, %s, %s, %s, %s, %s)",
                        (
                            received.received_at,
                            received.control_id,
                            received.event_type,
                            received.status,
                            received.reason,
                            received.message,
                        ),
                    )
                    return
                except psycopg.OperationalError:
                    self._conn = None
                    if attempt == 2:
                        raise


def serve(intake: Intake, host: str, port: int) -> None:
    class Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            sock: socket.socket = self.request
            decoder = MllpDecoder()
            while data := sock.recv(65536):
                for text in decoder.feed(data):
                    sock.sendall(frame(intake.handle(text)))

    socketserver.ThreadingTCPServer.allow_reuse_address = True
    socketserver.ThreadingTCPServer.daemon_threads = True
    with socketserver.ThreadingTCPServer((host, port), Handler) as server:
        log.info("MLLP listener on %s:%d", host, port)
        server.serve_forever()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    amqp, store = Broker(), Store()
    intake = Intake(amqp.publish, amqp.dead_letter, store.record)
    serve(intake, os.environ.get("HDP_MLLP_BIND", "127.0.0.1"), PORT)
    return 0


if __name__ == "__main__":
    sys.exit(main())

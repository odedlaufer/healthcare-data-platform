"""Census consumer (FR-ADT3, FR-ADT4): applies the ADT feed to the live bed census.

Takes messages from ``adt.events`` (one consumer at a time, in the order the listener accepted
them, ADR-004) and, for each, in one transaction:

- a control id already taken is ignored, so a message sent twice changes nothing (FR-ADT3);
- an admission or registration (A01, A04) puts the visit in its bed; a transfer (A02) moves it;
  a discharge (A03) frees the bed; an update (A08) changes no bed;
- an event that needs another first is held: an A03 or A02 before the visit's A01, or an
  admission or transfer into a bed another visit has not left yet. When what it waits for is
  applied, the held events are tried again in event order; after 60 s they go to the review
  queue (FR-ADT4). So a bed is never given to two visits (DQ-13);
- an event that contradicts the census goes to review: an admission of a visit already
  admitted or discharged, or anything after the visit's discharge.

The message is acknowledged to RabbitMQ only after the transaction commits; one that keeps
failing is dead-lettered after the queue's delivery limit. The census tables hold the visit's
person_key (the pseudonymous key deid uses, from the MRN through the patient index) and are
read by the steward only; census_viewer reads counts (FR-ADT5).

Runs as the Compose service census-consumer (`make adt-up`).
"""

import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pika
import psycopg
from psycopg.rows import TupleRow

from adt import broker
from adt.hl7 import Message, parse, parse_timestamp
from deid.keys import Keys, load_key
from hdp_env import warehouse_dsn

log = logging.getLogger("adt.census")
HOLD_SECONDS = 60.0
SOURCE = "hospital_a"
PREFETCH = 50

Conn = psycopg.Connection[TupleRow]


@dataclass(frozen=True, slots=True)
class Event:
    control_id: str
    event_type: str
    event_at: datetime
    visit_id: str
    patient_class: str
    unit: str
    bed: str
    mrn: str


def event_of(message: Message) -> Event:
    return Event(
        control_id=message.control_id,
        event_type=message.event_type,
        event_at=parse_timestamp(message.field("EVN", 2)),
        visit_id=message.field("PV1", 19),
        patient_class=message.field("PV1", 2),
        unit=message.field("PV1", 3, 1),
        bed=message.field("PV1", 3, 3),
        mrn=message.field("PID", 3),
    )


@dataclass(frozen=True, slots=True)
class Visit:
    status: str
    unit: str
    bed: str


@dataclass(frozen=True, slots=True)
class Decision:
    action: str  # apply, hold or review
    reason: str = ""


def decide(event: Event, visit: Visit | None, occupant: str | None) -> Decision:
    """What to do with an event, given the visit's state and who is in the event's bed."""
    taken = occupant is not None and occupant != event.visit_id
    if event.event_type in ("A01", "A04"):
        if visit is not None:
            return Decision("review", f"visit already {visit.status}")
        if taken:
            return Decision("hold", f"bed {event.bed} is still taken by another visit")
        return Decision("apply")
    if visit is None:
        return Decision("hold", f"{event.event_type} before the visit's admission")
    if visit.status == "discharged":
        return Decision("review", f"{event.event_type} after the visit's discharge")
    if event.event_type == "A02" and taken:
        return Decision("hold", f"bed {event.bed} is still taken by another visit")
    return Decision("apply")


class Census:
    """The census tables, changed one event at a time."""

    def __init__(self, conn: Conn, person_key: Callable[[str], str | None]) -> None:
        self.conn = conn
        self.person_key = person_key

    def _visit(self, visit_id: str) -> Visit | None:
        row = self.conn.execute(
            "SELECT status, unit, bed FROM census.visit_state WHERE visit_id = %s FOR UPDATE",
            (visit_id,),
        ).fetchone()
        return Visit(*row) if row else None

    def _occupant(self, unit: str, bed: str) -> str | None:
        row = self.conn.execute(
            "SELECT visit_id FROM census.bed_state WHERE unit = %s AND bed = %s AND occupied"
            " FOR UPDATE",
            (unit, bed),
        ).fetchone()
        return str(row[0]) if row else None

    def _occupy(self, event: Event, person_key: str | None) -> None:
        self.conn.execute(
            "INSERT INTO census.bed_state (unit, bed, occupied, visit_id, person_key, since)"
            " VALUES (%s, %s, true, %s, %s, %s)"
            " ON CONFLICT (unit, bed) DO UPDATE SET occupied = true, visit_id = excluded.visit_id,"
            " person_key = excluded.person_key, since = excluded.since,"
            " updated_at = clock_timestamp()",
            (event.unit, event.bed, event.visit_id, person_key, event.event_at),
        )
        self.conn.execute(
            "INSERT INTO census.bed_history (visit_id, unit, bed, from_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT DO NOTHING",
            (event.visit_id, event.unit, event.bed, event.event_at),
        )

    def _free(self, visit_id: str, at: datetime) -> None:
        self.conn.execute(
            "UPDATE census.bed_state SET occupied = false, visit_id = NULL, person_key = NULL,"
            " since = %s, updated_at = clock_timestamp() WHERE visit_id = %s AND occupied",
            (at, visit_id),
        )
        self.conn.execute(
            "UPDATE census.bed_history SET to_at = greatest(%s, from_at)"
            " WHERE visit_id = %s AND to_at IS NULL",
            (at, visit_id),
        )

    def _apply(self, event: Event, visit: Visit | None) -> None:
        if event.event_type in ("A01", "A04"):
            person_key = self.person_key(event.mrn)
            self._occupy(event, person_key)
            self.conn.execute(
                "INSERT INTO census.visit_state (visit_id, person_key, status, patient_class,"
                " unit, bed, since) VALUES (%s, %s, 'admitted', %s, %s, %s, %s)",
                (
                    event.visit_id,
                    person_key,
                    event.patient_class,
                    event.unit,
                    event.bed,
                    event.event_at,
                ),
            )
        elif (
            event.event_type == "A02"
            and visit
            and (visit.unit, visit.bed) != (event.unit, event.bed)
        ):
            row = self.conn.execute(
                "SELECT person_key FROM census.visit_state WHERE visit_id = %s", (event.visit_id,)
            ).fetchone()
            self._free(event.visit_id, event.event_at)
            self._occupy(event, row[0] if row else None)
            self.conn.execute(
                "UPDATE census.visit_state SET unit = %s, bed = %s, since = %s,"
                " updated_at = clock_timestamp() WHERE visit_id = %s",
                (event.unit, event.bed, event.event_at, event.visit_id),
            )
        elif event.event_type == "A03":
            self._free(event.visit_id, event.event_at)
            self.conn.execute(
                "UPDATE census.visit_state SET status = 'discharged', since = %s,"
                " updated_at = clock_timestamp() WHERE visit_id = %s",
                (event.event_at, event.visit_id),
            )
        else:
            self.conn.execute(
                "UPDATE census.visit_state SET updated_at = clock_timestamp() WHERE visit_id = %s",
                (event.visit_id,),
            )

    def _review(self, event: Event, reason: str, text: str) -> None:
        self.conn.execute(
            "INSERT INTO census.review (control_id, visit_id, event_type, event_at, reason,"
            " message) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (event.control_id, event.visit_id, event.event_type, event.event_at, reason, text),
        )

    def _record(self, event: Event, received_at: datetime, outcome: str) -> None:
        self.conn.execute(
            "INSERT INTO census.applied_message (control_id, visit_id, event_type, event_at,"
            " received_at, outcome) VALUES (%s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (control_id) DO UPDATE SET outcome = excluded.outcome,"
            " applied_at = clock_timestamp()",
            (
                event.control_id,
                event.visit_id,
                event.event_type,
                event.event_at,
                received_at,
                outcome,
            ),
        )

    def take(self, text: str, received_at: datetime) -> str:
        """Apply one message; its outcome: applied, held, review or duplicate."""
        event = event_of(parse(text))
        with self.conn.transaction():
            seen = self.conn.execute(
                "SELECT 1 FROM census.applied_message WHERE control_id = %s", (event.control_id,)
            ).fetchone()
            if seen:
                return "duplicate"
            outcome = self._decide_and_act(event, text, received_at)
            if outcome == "applied":
                self._release_held()
        return outcome

    def _decide_and_act(self, event: Event, text: str, received_at: datetime) -> str:
        visit = self._visit(event.visit_id)
        decision = decide(event, visit, self._occupant(event.unit, event.bed))
        if decision.action == "apply":
            self._apply(event, visit)
            self._record(event, received_at, "applied")
            return "applied"
        if decision.action == "hold":
            self.conn.execute(
                "INSERT INTO census.held_event (control_id, visit_id, event_type, event_at,"
                " received_at, reason, message) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    event.control_id,
                    event.visit_id,
                    event.event_type,
                    event.event_at,
                    received_at,
                    decision.reason,
                    text,
                ),
            )
            self._record(event, received_at, "held")
            return "held"
        self._review(event, decision.reason, text)
        self._record(event, received_at, "review")
        return "review"

    def _release_held(self) -> None:
        """Try the held events again, in event order, until none of them can be applied: each
        one applied may be what another waits for (its visit's admission, or a bed freed)."""
        while True:
            held = self.conn.execute(
                "SELECT control_id, message, received_at FROM census.held_event"
                " ORDER BY event_at, control_id"
            ).fetchall()
            progressed = False
            for control_id, text, received_at in held:
                event = event_of(parse(text))
                visit = self._visit(event.visit_id)
                decision = decide(event, visit, self._occupant(event.unit, event.bed))
                if decision.action == "hold":
                    continue
                self.conn.execute(
                    "DELETE FROM census.held_event WHERE control_id = %s", (control_id,)
                )
                self._decide_and_act(event, text, received_at)
                progressed = True
            if not progressed:
                return

    def sweep(self, now: datetime) -> int:
        """Events held longer than 60 s go to review (FR-ADT4); how many."""
        with self.conn.transaction():
            expired = self.conn.execute(
                "DELETE FROM census.held_event WHERE held_at < %s"
                " RETURNING message, reason, received_at",
                (now - timedelta(seconds=HOLD_SECONDS),),
            ).fetchall()
            for text, reason, received_at in expired:
                event = event_of(parse(text))
                self._review(event, f"held {HOLD_SECONDS:.0f} s: {reason}", text)
                self._record(event, received_at, "review")
        return len(expired)


def person_key_resolver(conn: Conn, keys: Keys) -> Callable[[str], str | None]:
    """MRN to person_key through the patient index, remembered once found."""
    found: dict[str, str | None] = {}

    def resolve(mrn: str) -> str | None:
        if mrn not in found:
            row = conn.execute(
                "SELECT l.golden_id FROM raw_phi.fhir_patient p"
                " JOIN mpi.person_links l ON l.source = p.source AND l.source_id = p.resource_id"
                " WHERE p.source = %s AND p.mrn = %s LIMIT 1",
                (SOURCE, mrn),
            ).fetchone()
            found[mrn] = keys.person_key(row[0]) if row else None
        return found[mrn]

    return resolve


def received_at_of(properties: pika.BasicProperties) -> datetime:
    headers = properties.headers or {}
    value = headers.get("received_at")
    return datetime.fromisoformat(value) if isinstance(value, str) else datetime.now(UTC)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    conn = psycopg.connect(warehouse_dsn(), autocommit=True)
    census = Census(conn, person_key_resolver(conn, Keys(load_key())))
    connection = pika.BlockingConnection(broker.parameters())
    channel = connection.channel()
    broker.declare(channel)
    channel.basic_qos(prefetch_count=PREFETCH)

    def on_message(
        ch: pika.adapters.blocking_connection.BlockingChannel,
        method: pika.spec.Basic.Deliver,
        properties: pika.BasicProperties,
        body: bytes,
    ) -> None:
        tag = method.delivery_tag
        if tag is None:
            return
        try:
            outcome = census.take(body.decode(), received_at_of(properties))
        except Exception:
            log.exception("could not apply message %s", properties.message_id)
            ch.basic_nack(tag, requeue=True)
            return
        if outcome != "applied":
            log.info("%s %s", properties.message_id, outcome)
        ch.basic_ack(tag)

    channel.basic_consume(broker.EVENTS_QUEUE, on_message)
    log.info("census consumer on %s", broker.EVENTS_QUEUE)
    while True:
        connection.process_data_events(time_limit=1)
        expired = census.sweep(datetime.now(UTC))
        if expired:
            log.info("%d held events sent to review", expired)


if __name__ == "__main__":
    sys.exit(main())

"""The MLLP listener's handling of one message (FR-ADT2): ACK only once published, NAK and
dead-letter what is not valid, AE when the broker cannot take it."""

from datetime import UTC, datetime

import pytest

from adt import hl7, listener

NOW = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
VALID = hl7.build_adt(
    hl7.AdtEvent("A01", NOW, "enc-1", "I", "MED", "MED-01", NOW),
    hl7.Patient("M1", "Doe", "Jo", None, "male"),
    "HA000000001",
)


class Fakes:
    def __init__(self, fail_publish: bool = False) -> None:
        self.published: list[tuple[str, str]] = []
        self.dead: list[tuple[str, str]] = []
        self.recorded: list[listener.Received] = []
        self.fail_publish = fail_publish

    def publish(self, text: str, message: hl7.Message, received_at: datetime) -> None:
        if self.fail_publish:
            raise ConnectionError("broker down")
        self.published.append((message.control_id, text))

    def dead_letter(self, text: str, reason: str) -> None:
        self.dead.append((text, reason))

    def record(self, received: listener.Received) -> None:
        self.recorded.append(received)

    def intake(self) -> listener.Intake:
        return listener.Intake(self.publish, self.dead_letter, self.record, clock=lambda: NOW)


def test_a_valid_message_is_published_recorded_and_acknowledged() -> None:
    fakes = Fakes()
    code, control_id, _ = hl7.parse_ack(fakes.intake().handle(VALID))
    assert (code, control_id) == ("AA", "HA000000001")
    assert fakes.published == [("HA000000001", VALID)]
    assert [(r.status, r.event_type, r.received_at) for r in fakes.recorded] == [
        ("accepted", "A01", NOW)
    ]
    assert fakes.dead == []


@pytest.mark.parametrize(
    "text",
    [
        "MSH|^~\\&|A|B|C|D|20261213100000||ORU^R01|X9|P|2.5.1\r",
        "MSH|^~\\&|A|B|C|D|20261213100000||ADT^A01|X9|P|2.5.1\rEVN|A01|bad\rPID|1\rPV1|1\r",
    ],
)
def test_an_invalid_message_gets_a_nak_and_is_dead_lettered(text: str) -> None:
    fakes = Fakes()
    code, control_id, reason = hl7.parse_ack(fakes.intake().handle(text))
    assert (code, control_id) == ("AR", "X9")
    assert reason
    assert fakes.published == []
    assert fakes.dead == [(text, reason)]
    assert [(r.status, r.control_id) for r in fakes.recorded] == [("rejected", "X9")]


def test_a_message_the_broker_cannot_take_gets_ae_so_it_is_sent_again() -> None:
    fakes = Fakes(fail_publish=True)
    code, control_id, _ = hl7.parse_ack(fakes.intake().handle(VALID))
    assert (code, control_id) == ("AE", "HA000000001")
    assert fakes.recorded == []


def test_garbage_is_refused_with_an_empty_control_id() -> None:
    fakes = Fakes()
    assert hl7.parse_ack(fakes.intake().handle("hello"))[:2] == ("AR", "")

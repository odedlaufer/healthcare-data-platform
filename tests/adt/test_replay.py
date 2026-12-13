"""The ADT replay (FR-ADT1): messages leave on the accelerated clock, AE is sent again."""

from datetime import UTC, datetime, timedelta

from adt import hl7, replay

START = datetime(2026, 1, 1, tzinfo=UTC)


def test_offsets_follow_the_simulated_clock() -> None:
    times = [START, START + timedelta(days=1), START + timedelta(days=1, hours=12)]
    assert replay.offsets(times, speed=8640) == [0.0, 10.0, 15.0]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _ack(code: str) -> str:
    return hl7.acknowledgement(code, "x")


def test_each_message_is_sent_at_its_time_and_ae_is_retried() -> None:
    clock = Clock()
    sent: list[tuple[float, str]] = []
    answers = iter(["AA", "AE", "AA", "AR"])

    def send(message: str) -> str:
        sent.append((clock.now, message))
        return _ack(next(answers))

    rows = [(START, "m1"), (START + timedelta(hours=1), "m2"), (START + timedelta(hours=2), "m3")]
    result = replay.replay(rows, speed=3600, send=send, clock=clock, sleep=clock.sleep)
    assert sent == [(0.0, "m1"), (1.0, "m2"), (1.0, "m2"), (2.0, "m3")]
    assert result["acknowledgements"] == {"AA": 2, "AR": 1}
    assert result["sent"] == 3

"""The census consumer's rules (FR-ADT3, FR-ADT4, DQ-13), and the census scoring (DQ-14)."""

from datetime import UTC, datetime

import pytest

from adt import census, hl7, score

AT = datetime(2026, 3, 1, 8, 0, tzinfo=UTC)


def _event(kind: str, bed: str = "MED-01", visit: str = "v1") -> census.Event:
    return census.Event(f"C-{kind}", kind, AT, visit, "I", bed.split("-")[0], bed, "M1")


ADMITTED = census.Visit("admitted", "MED", "MED-01")
DISCHARGED = census.Visit("discharged", "MED", "MED-01")


@pytest.mark.parametrize(
    ("kind", "visit", "occupant", "action"),
    [
        ("A01", None, None, "apply"),
        ("A04", None, None, "apply"),
        ("A01", None, "v2", "hold"),  # the bed is not free yet (DQ-13)
        ("A01", ADMITTED, "v1", "review"),
        ("A02", None, None, "hold"),
        ("A03", None, None, "hold"),
        ("A08", None, None, "hold"),
        ("A02", ADMITTED, None, "apply"),
        ("A02", ADMITTED, "v2", "hold"),
        ("A03", ADMITTED, "v1", "apply"),
        ("A08", ADMITTED, "v1", "apply"),
        ("A03", DISCHARGED, None, "review"),
        ("A01", DISCHARGED, None, "review"),
    ],
)
def test_what_each_event_does(
    kind: str, visit: census.Visit | None, occupant: str | None, action: str
) -> None:
    assert census.decide(_event(kind), visit, occupant).action == action


def test_held_and_reviewed_events_say_why() -> None:
    assert "before the visit's admission" in census.decide(_event("A03"), None, None).reason
    assert "still taken" in census.decide(_event("A01"), None, "v2").reason


def test_an_event_is_read_from_its_message() -> None:
    message = hl7.parse(
        hl7.build_adt(
            hl7.AdtEvent("A02", AT, "enc-9", "I", "ICU", "ICU-04", AT, None, "MED", "MED-02"),
            hl7.Patient("MRN-1", "Doe", "Jo", None, "female"),
            "HA000000042",
        )
    )
    assert census.event_of(message) == census.Event(
        "HA000000042", "A02", AT, "enc-9", "I", "ICU", "ICU-04", "MRN-1"
    )


def test_the_score_lists_every_unit_and_instant_that_differs() -> None:
    truth = [(AT, "MED", 3), (AT, "ICU", 0), (AT, "ED", 1)]
    live = {
        (
            AT,
            "MED",
        ): 3,
        (AT, "ED"): 2,
    }
    assert score.compare(truth, live) == [
        {"at": AT.isoformat(), "unit": "ED", "truth": 1, "live": 2}
    ]


def test_the_gates() -> None:
    good = {"instants": 366, "mismatches": [], "shared_beds": 0, "latency_p95_ms": 40.0}
    assert all(score.passed(good).values())
    assert not score.passed({**good, "latency_p95_ms": 5000.0})["latency_passed"]
    assert not score.passed({**good, "latency_p95_ms": None})["latency_passed"]
    assert not score.passed({**good, "shared_beds": 1})["dq13_passed"]
    assert not score.passed({**good, "instants": 0})["dq14_passed"]

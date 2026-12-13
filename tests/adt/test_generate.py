"""The ADT feed generator (FR-ADT1): stays become ordered events in beds, and the truth
census counts exactly the beds those events fill."""

from collections import Counter
from datetime import UTC, datetime, timedelta

from adt import generate, hl7

START = datetime(2026, 1, 1, tzinfo=UTC)
END = START + timedelta(days=2)
PATIENT = hl7.Patient("M1", "Doe", "Jo", None, "male")


def _stay(visit: str, kind: str, start_hours: float, end_hours: float) -> generate.Stay:
    return generate.Stay(
        visit,
        kind,
        START + timedelta(hours=start_hours),
        START + timedelta(hours=end_hours),
        PATIENT,
    )


def test_an_emergency_visit_is_registered_and_discharged_in_the_ed() -> None:
    result = generate.plan([_stay("e1", "EMER", 1, 5)], START, END, seed=1)
    assert [(e.event_type, e.unit, e.bed, e.patient_class) for e, _ in result.events] == [
        ("A04", "ED", "ED-01", "E"),
        ("A03", "ED", "ED-01", "E"),
    ]


def test_a_stay_already_in_a_bed_is_admitted_when_the_window_opens() -> None:
    result = generate.plan([_stay("i1", "IMP", -30, 10)], START, END, seed=1)
    first = result.events[0][0]
    assert (first.event_type, first.event_at, first.admit_at) == (
        "A01",
        START,
        START - timedelta(hours=30),
    )
    assert result.events[-1][0].event_type == "A03"


def test_events_after_the_window_closes_are_not_sent() -> None:
    result = generate.plan([_stay("i1", "IMP", 40, 60)], START, END, seed=1)
    assert [e.event_type for e, _ in result.events] in (["A01"], ["A01", "A08"])


def test_transfers_move_the_stay_to_another_unit_with_the_prior_bed() -> None:
    stays = [_stay(f"i{n}", "IMP", 0, 47.5) for n in range(60)]
    result = generate.plan(stays, START, END + timedelta(days=5), seed=7)
    transfers = [e for e, _ in result.events if e.event_type == "A02"]
    assert transfers == []  # under two days: never transferred
    long_stays = [_stay(f"l{n}", "IMP", 0, 100) for n in range(60)]
    result = generate.plan(long_stays, START, START + timedelta(days=6), seed=7)
    transfers = [e for e, _ in result.events if e.event_type == "A02"]
    assert 5 < len(transfers) < 35
    assert all(e.prior_unit and e.prior_unit != e.unit and e.prior_bed for e in transfers)


def test_beds_are_never_shared_and_freed_beds_are_reused() -> None:
    stays = [_stay("a", "EMER", 0, 2), _stay("b", "EMER", 1, 3), _stay("c", "EMER", 2, 4)]
    result = generate.plan(stays, START, END, seed=1)
    admitted = {e.visit_id: e.bed for e, _ in result.events if e.event_type == "A04"}
    assert admitted == {"a": "ED-01", "b": "ED-02", "c": "ED-01"}


def test_a_full_unit_opens_overflow_beds() -> None:
    stays = [_stay(f"e{n}", "EMER", 0, 3) for n in range(generate.CAPACITY["ED"] + 2)]
    result = generate.plan(stays, START, END, seed=1)
    beds = {e.bed for e, _ in result.events}
    assert len(beds) == len(stays)
    assert result.overflow_beds == 2


def test_a_discharge_frees_its_bed_before_an_admission_at_the_same_minute() -> None:
    result = generate.plan([_stay("b", "EMER", 2, 4), _stay("a", "EMER", 0, 2)], START, END, seed=1)
    at_two = [e.event_type for e, _ in result.events if e.event_at == START + timedelta(hours=2)]
    assert at_two == ["A03", "A04"]


def test_the_truth_census_counts_every_occupied_bed_each_minute() -> None:
    stays = [
        _stay("a", "EMER", 0, 1),
        _stay("b", "EMER", 0.5, 2),
        _stay("c", "IMP", -5, 47),
    ]
    result = generate.plan(stays, START, END, seed=3)
    census = generate.census_by_minute(result.beds, START, END)
    total = [sum(census[unit][minute] for unit in census) for minute in range(len(census["ED"]))]
    assert total[0] == 2  # a and c
    assert total[30] == 3  # b arrives at 00:30
    assert total[60] == 2  # a leaves at 01:00
    assert total[120] == 1
    assert total[47 * 60] == 0
    assert len(total) == 2 * 24 * 60 + 1


def test_a_seed_gives_the_same_feed() -> None:
    stays = [_stay(f"i{n}", "IMP", n, n + 80) for n in range(20)]
    first = generate.plan(stays, START, END, seed=5)
    again = generate.plan(stays, START, END, seed=5)
    other = generate.plan(stays, START, END, seed=6)
    assert first.events == again.events
    assert Counter(e.unit for e, _ in first.events) != Counter(e.unit for e, _ in other.events)


def test_a_stay_still_in_its_bed_when_the_window_closes_is_counted_at_the_end() -> None:
    result = generate.plan([_stay("i1", "IMP", 40, 60)], START, END, seed=1)
    census = generate.census_by_minute(result.beds, START, END)
    assert sum(counts[-1] for counts in census.values()) == 1

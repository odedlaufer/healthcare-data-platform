"""ADT feed generator (FR-ADT1): Hospital A's inpatient and emergency encounters as HL7v2 ADT
messages over a replay window, with the ground-truth census they imply.

Each encounter that overlaps the window becomes a stay:

- An emergency encounter (class EMER) is registered in the ED (A04) and discharged (A03).
- An inpatient encounter (class IMP) is admitted (A01) to a medical, surgical or intensive
  care unit, may be transferred once (A02) when it lasts two days or more, may have its
  patient details updated (A08), and is discharged (A03).

Choices are random but reproducible: seeded by the run's seed and the encounter id. Beds are
given lowest-number-first per unit; a unit that is full opens an overflow bed, counted in the
summary. A stay already in a bed when the window opens is admitted at the window's start in
the bed it has then, as a live feed starts from a census snapshot; events after the window
closes are not sent.

Writes the messages to raw_phi.adt_feed (they identify patients, as a real feed does) and the
census at every minute of the window by unit to truth.adt_census, which only scoring reads.

Usage (normally through `make adt-generate`):
    uv run python -m adt.generate [--days 365] [--end YYYY-MM-DD] [--seed 20261213]
"""

import argparse
import heapq
import itertools
import json
import random
import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import psycopg
from psycopg.rows import TupleRow

from adt.hl7 import AdtEvent, Patient, build_adt
from hdp_env import warehouse_dsn

SOURCE = "hospital_a"
DEFAULT_DAYS = 365
DEFAULT_SEED = 20261213
ED = "ED"
INPATIENT_UNITS = ("MED", "SURG", "ICU")
INPATIENT_WEIGHTS = (60, 25, 15)
CAPACITY = {"ED": 30, "MED": 40, "SURG": 25, "ICU": 12}
UNITS = (ED, *INPATIENT_UNITS)
TRANSFER_AFTER = timedelta(days=2)
TRANSFER_SHARE = 0.3
UPDATE_SHARE = 0.2

Conn = psycopg.Connection[TupleRow]


@dataclass(frozen=True, slots=True)
class Stay:
    visit_id: str
    encounter_class: str
    start_at: datetime
    end_at: datetime
    patient: Patient


@dataclass(frozen=True, slots=True)
class Placement:
    """A stay in one unit from ``start_at`` to ``end_at`` (exclusive)."""

    visit_id: str
    unit: str
    start_at: datetime
    end_at: datetime


@dataclass(slots=True)
class Plan:
    events: list[tuple[AdtEvent, Patient]] = field(default_factory=list)
    beds: list[tuple[str, str, datetime, datetime]] = field(default_factory=list)
    overflow_beds: int = 0


def placements(stay: Stay, seed: int) -> list[Placement]:
    """Where the stay is over time: one unit, or two after a transfer."""
    if stay.encounter_class == "EMER":
        return [Placement(stay.visit_id, ED, stay.start_at, stay.end_at)]
    rng = random.Random(f"{seed}:{stay.visit_id}:unit")  # noqa: S311 - simulation, not security
    unit = rng.choices(INPATIENT_UNITS, weights=INPATIENT_WEIGHTS)[0]
    length = stay.end_at - stay.start_at
    if length >= TRANSFER_AFTER and rng.random() < TRANSFER_SHARE:
        moved = stay.start_at + length * rng.uniform(0.3, 0.7)
        moved = moved.replace(second=0, microsecond=0)
        other = rng.choice([u for u in INPATIENT_UNITS if u != unit])
        return [
            Placement(stay.visit_id, unit, stay.start_at, moved),
            Placement(stay.visit_id, other, moved, stay.end_at),
        ]
    return [Placement(stay.visit_id, unit, stay.start_at, stay.end_at)]


def assign_beds(
    placements_: Iterable[Placement], capacity: dict[str, int] = CAPACITY
) -> tuple[dict[tuple[str, datetime], str], int]:
    """A bed for each placement, keyed by (visit, start): the lowest free bed of its unit at
    the time, freed beds first when one stay leaves as another arrives. Over capacity, a unit
    opens overflow beds after its own; the count of overflow beds opened is returned too."""
    timeline: list[tuple[datetime, int, str, Placement]] = []
    for placement in placements_:
        timeline.append((placement.start_at, 1, placement.visit_id, placement))
        timeline.append((placement.end_at, 0, placement.visit_id, placement))
    timeline.sort(key=lambda item: (item[0], item[1], item[2], item[3].unit))
    free: dict[str, list[int]] = {unit: list(range(1, n + 1)) for unit, n in capacity.items()}
    for beds in free.values():
        heapq.heapify(beds)
    opened = dict(capacity)
    held: dict[tuple[str, datetime], tuple[str, int]] = {}
    beds_of: dict[tuple[str, datetime], str] = {}
    overflow = 0
    for _, arriving, visit_id, placement in timeline:
        key = (visit_id, placement.start_at)
        unit = placement.unit
        if not arriving:
            if key in held:
                heapq.heappush(free[unit], held.pop(key)[1])
            continue
        if not free.setdefault(unit, []):
            opened[unit] = opened.get(unit, 0) + 1
            overflow += 1
            heapq.heappush(free[unit], opened[unit])
        number = heapq.heappop(free[unit])
        held[key] = (unit, number)
        beds_of[key] = f"{unit}-{number:02d}"
    return beds_of, overflow


def _event(
    stay: Stay,
    kind: str,
    at: datetime,
    where: tuple[Placement, str],
    prior: tuple[Placement, str] | None = None,
) -> tuple[AdtEvent, Patient]:
    placement, bed = where
    event = AdtEvent(
        event_type=kind,
        event_at=at,
        visit_id=stay.visit_id,
        patient_class="E" if stay.encounter_class == "EMER" else "I",
        unit=placement.unit,
        bed=bed,
        admit_at=stay.start_at,
        discharge_at=stay.end_at if kind == "A03" else None,
        prior_unit=prior[0].unit if prior else None,
        prior_bed=prior[1] if prior else None,
    )
    return event, stay.patient


# Events at the same instant: discharges free beds before transfers and admissions take them.
EVENT_ORDER = {"A03": 0, "A02": 1, "A01": 2, "A04": 2, "A08": 3}


def plan(stays: Sequence[Stay], window_start: datetime, window_end: datetime, seed: int) -> Plan:
    """The window's events in time order, and every bed interval that overlaps the window
    (from the window's start at the earliest; the census stops counting at its end)."""
    by_stay = {stay.visit_id: placements(stay, seed) for stay in stays}
    beds_of, overflow = assign_beds(p for ps in by_stay.values() for p in ps)
    result = Plan(overflow_beds=overflow)
    for stay in stays:
        located = [
            (p, beds_of[(stay.visit_id, p.start_at)])
            for p in by_stay[stay.visit_id]
            if p.start_at < window_end and p.end_at > window_start
        ]
        for placement, bed in located:
            result.beds.append(
                (
                    placement.unit,
                    bed,
                    max(placement.start_at, window_start),
                    placement.end_at,
                )
            )
        admit = "A04" if stay.encounter_class == "EMER" else "A01"
        if stay.start_at < window_start:
            # In a bed when the window opens: admitted then, where it is then (the snapshot).
            now = next(p for p in located if p[0].start_at <= window_start)
            result.events.append(_event(stay, admit, window_start, now))
        else:
            result.events.append(_event(stay, admit, stay.start_at, located[0]))
        for before, after in itertools.pairwise(located):
            if after[0].start_at > window_start:
                result.events.append(_event(stay, "A02", after[0].start_at, after, prior=before))
        rng = random.Random(f"{seed}:{stay.visit_id}:update")  # noqa: S311 - simulation, not security
        if stay.encounter_class != "EMER" and rng.random() < UPDATE_SHARE:
            middle = (stay.start_at + (stay.end_at - stay.start_at) / 2).replace(microsecond=0)
            if window_start < middle < window_end:
                where = next(p for p in located if p[0].start_at <= middle < p[0].end_at)
                result.events.append(_event(stay, "A08", middle, where))
        if stay.end_at <= window_end:
            result.events.append(_event(stay, "A03", stay.end_at, located[-1]))
    result.events.sort(
        key=lambda item: (item[0].event_at, EVENT_ORDER[item[0].event_type], item[0].visit_id)
    )
    return result


def census_by_minute(
    beds: Iterable[tuple[str, str, datetime, datetime]],
    window_start: datetime,
    window_end: datetime,
) -> dict[str, list[int]]:
    """Occupied beds per unit at every minute of the window: a bed counts from the minute its
    stay arrives until the minute it leaves (state after the events of that minute)."""
    minutes = int((window_end - window_start).total_seconds() // 60) + 1
    deltas: dict[str, list[int]] = {unit: [0] * (minutes + 1) for unit in UNITS}

    def minute_of(moment: datetime) -> int:
        return int(-(-(moment - window_start).total_seconds() // 60))  # the next whole minute

    for unit, _, start_at, end_at in beds:
        first, last = minute_of(start_at), minute_of(end_at)
        if first < last:
            deltas.setdefault(unit, [0] * (minutes + 1))
            deltas[unit][first] += 1
            deltas[unit][min(last, minutes)] -= 1
    census: dict[str, list[int]] = {}
    for unit, changes in deltas.items():
        running, counts = 0, []
        for change in changes[:minutes]:
            running += change
            counts.append(running)
        census[unit] = counts
    return census


def load_stays(conn: Conn, window_start: datetime, window_end: datetime) -> list[Stay]:
    rows = conn.execute(
        "SELECT e.resource_id, e.class_code, e.start_at, coalesce(e.end_at, e.start_at),"
        " p.mrn, p.family_name, p.given_names, p.birth_date, p.gender, p.address_line, p.city,"
        " p.state, p.postal_code, p.phone"
        " FROM raw_phi.fhir_encounter e"
        " JOIN raw_phi.fhir_patient p ON p.source = e.source AND p.resource_id = e.patient_id"
        " WHERE e.source = %s AND e.class_code IN ('IMP', 'EMER') AND e.start_at < %s"
        " AND coalesce(e.end_at, e.start_at) > %s AND coalesce(e.end_at, e.start_at) > e.start_at"
        " AND p.mrn IS NOT NULL"
        " ORDER BY e.start_at, e.resource_id",
        (SOURCE, window_end, window_start),
    ).fetchall()
    return [Stay(row[0], row[1], row[2], row[3], Patient(*row[4:14])) for row in rows]


def default_end(conn: Conn) -> date:
    """The day after the last inpatient or emergency start, so the window ends with the data."""
    row = conn.execute(
        "SELECT max(start_at) FROM raw_phi.fhir_encounter"
        " WHERE source = %s AND class_code IN ('IMP', 'EMER')",
        (SOURCE,),
    ).fetchone()
    if row is None or row[0] is None:
        raise SystemExit("no Hospital A inpatient or emergency encounters in raw_phi")
    last: datetime = row[0]
    return (last.astimezone(UTC) + timedelta(days=1)).date()


def write(conn: Conn, result: Plan, census: dict[str, list[int]], window_start: datetime) -> None:
    conn.execute("TRUNCATE raw_phi.adt_feed, truth.adt_census")
    with conn.cursor().copy(
        "COPY raw_phi.adt_feed (seq, event_at, control_id, event_type, visit_id, unit, bed,"
        " message) FROM STDIN"
    ) as copy:
        for seq, (event, patient) in enumerate(result.events, start=1):
            control_id = f"HA{seq:09d}"
            copy.write_row(
                (
                    seq,
                    event.event_at,
                    control_id,
                    event.event_type,
                    event.visit_id,
                    event.unit,
                    event.bed,
                    build_adt(event, patient, control_id),
                )
            )
    with conn.cursor().copy("COPY truth.adt_census (minute, unit, occupied) FROM STDIN") as copy:
        for unit, counts in census.items():
            for offset, occupied in enumerate(counts):
                copy.write_row((window_start + timedelta(minutes=offset), unit, occupied))


def summary(result: Plan, census: dict[str, list[int]]) -> dict[str, object]:
    by_type: dict[str, int] = defaultdict(int)
    for event, _ in result.events:
        by_type[event.event_type] += 1
    return {
        "messages": len(result.events),
        "by_event": dict(sorted(by_type.items())),
        "peak_census": {unit: max(counts, default=0) for unit, counts in census.items()},
        "census_at_end": {unit: counts[-1] if counts else 0 for unit, counts in census.items()},
        "overflow_beds": result.overflow_beds,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    parser.add_argument("--end", type=date.fromisoformat, default=None)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args(argv)
    with psycopg.connect(warehouse_dsn()) as conn:
        conn.execute("SET TimeZone = 'UTC'")
        end = args.end or default_end(conn)
        window_end = datetime(end.year, end.month, end.day, tzinfo=UTC)
        window_start = window_end - timedelta(days=args.days)
        result = plan(
            load_stays(conn, window_start, window_end), window_start, window_end, args.seed
        )
        census = census_by_minute(result.beds, window_start, window_end)
        write(conn, result, census, window_start)
    report = {
        "window": [window_start.isoformat(), window_end.isoformat()],
        **summary(result, census),
    }
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

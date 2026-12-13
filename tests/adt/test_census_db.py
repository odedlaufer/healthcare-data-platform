"""The census consumer against the warehouse (FR-ADT3, FR-ADT4, FR-ADT5, DQ-13).

Each test runs in a transaction that is rolled back, so the live census is never touched.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.rows import TupleRow

from adt import census, hl7
from hdp_env import warehouse_dsn

pytestmark = pytest.mark.integration

AT = datetime(2031, 5, 1, 8, 0, tzinfo=UTC)
RECEIVED = datetime(2031, 5, 1, 8, 0, tzinfo=UTC)
PATIENT = hl7.Patient("TEST-MRN", "Doe", "Jo", None, "female")
_seq = iter(range(1, 10_000))


def message(
    kind: str, visit: str, bed: str, hours: float = 0, control_id: str | None = None
) -> str:
    at = AT + timedelta(hours=hours)
    unit = bed.split("-")[0]
    event = hl7.AdtEvent(kind, at, visit, "I", unit, bed, AT)
    return hl7.build_adt(event, PATIENT, control_id or f"TEST{next(_seq):06d}")


@pytest.fixture
def db() -> Iterator[census.Census]:
    with psycopg.connect(warehouse_dsn()) as conn:
        conn.execute("SET TimeZone = 'UTC'")
        yield census.Census(conn, lambda mrn: None)
        conn.rollback()


def _beds(conn: psycopg.Connection[TupleRow], visit: str) -> list[tuple[str, bool]]:
    return [
        (str(row[0]), row[1] is None)
        for row in conn.execute(
            "SELECT bed, to_at FROM census.bed_history WHERE visit_id = %s ORDER BY from_at",
            (visit,),
        ).fetchall()
    ]


def _occupant(conn: psycopg.Connection[TupleRow], bed: str) -> str | None:
    row = conn.execute(
        "SELECT visit_id FROM census.bed_state WHERE bed = %s AND occupied", (bed,)
    ).fetchone()
    return str(row[0]) if row else None


def test_admit_transfer_discharge(db: census.Census) -> None:
    assert db.take(message("A01", "TV1", "TMED-01"), RECEIVED) == "applied"
    assert db.take(message("A02", "TV1", "TICU-01", 5), RECEIVED) == "applied"
    assert (_occupant(db.conn, "TMED-01"), _occupant(db.conn, "TICU-01")) == (None, "TV1")
    assert db.take(message("A03", "TV1", "TICU-01", 9), RECEIVED) == "applied"
    assert _occupant(db.conn, "TICU-01") is None
    assert _beds(db.conn, "TV1") == [("TMED-01", False), ("TICU-01", False)]


def test_a_message_sent_twice_is_applied_once(db: census.Census) -> None:
    admit = message("A01", "TV2", "TMED-02", control_id="TESTDUP")
    assert db.take(admit, RECEIVED) == "applied"
    assert db.take(admit, RECEIVED) == "duplicate"
    assert _beds(db.conn, "TV2") == [("TMED-02", True)]


def test_events_before_the_admission_are_held_then_applied_in_order(db: census.Census) -> None:
    assert db.take(message("A03", "TV3", "TSURG-01", 9), RECEIVED) == "held"
    assert db.take(message("A02", "TV3", "TSURG-01", 4), RECEIVED) == "held"
    assert db.take(message("A01", "TV3", "TMED-03"), RECEIVED) == "applied"
    assert _beds(db.conn, "TV3") == [("TMED-03", False), ("TSURG-01", False)]
    held = db.conn.execute("SELECT count(*) FROM census.held_event WHERE visit_id = 'TV3'")
    assert held.fetchone() == (0,)


def test_an_event_held_60_s_goes_to_review(db: census.Census) -> None:
    assert db.take(message("A03", "TV4", "TMED-04", 9), RECEIVED) == "held"
    assert db.sweep(datetime.now(UTC) + timedelta(seconds=61)) >= 1
    row = db.conn.execute("SELECT reason FROM census.review WHERE visit_id = 'TV4'").fetchone()
    assert row is not None and row[0].startswith("held 60 s")


def test_an_admission_to_a_bed_not_yet_free_waits_for_the_discharge(db: census.Census) -> None:
    assert db.take(message("A01", "TV5", "TMED-05"), RECEIVED) == "applied"
    assert db.take(message("A01", "TV6", "TMED-05", 2), RECEIVED) == "held"
    assert _occupant(db.conn, "TMED-05") == "TV5"
    assert db.take(message("A03", "TV5", "TMED-05", 1), RECEIVED) == "applied"
    assert _occupant(db.conn, "TMED-05") == "TV6"


def test_census_viewer_sees_counts_and_nothing_else(db: census.Census) -> None:
    db.take(message("A01", "TV7", "TMED-07"), RECEIVED)
    db.conn.execute("SET LOCAL ROLE census_viewer")
    row = db.conn.execute(
        "SELECT occupied FROM census.census_by_unit WHERE unit = 'TMED'"
    ).fetchone()
    assert row == (1,)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.conn.execute("SELECT person_key FROM census.bed_state")

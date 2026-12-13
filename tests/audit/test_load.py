"""Reading the Postgres JSON log into audit events (GOV-5)."""

import json
from datetime import UTC, datetime

from audit import load

AUDIT_READ = (
    "AUDIT: OBJECT,3,1,READ,SELECT,TABLE,raw_phi.fhir_patient,"
    "\"SELECT mrn FROM raw_phi.fhir_patient WHERE x = 'a,b'\",<not logged>"
)


def _entry(**fields: object) -> dict[str, object]:
    return {
        "timestamp": "2026-12-13 10:00:01.123 UTC",
        "user": "hdp_admin",
        "dbname": "healthcare",
        "application_name": "psql",
        "session_id": "abc.1",
        "line_num": 7,
        "error_severity": "LOG",
        **fields,
    }


def test_a_pgaudit_entry_becomes_an_audit_event() -> None:
    event = load.event_of(_entry(message=AUDIT_READ))
    assert event is not None
    assert (event.kind, event.audit_class, event.command) == ("audit", "READ", "SELECT")
    assert (event.object_type, event.object_name) == ("TABLE", "raw_phi.fhir_patient")
    assert event.statement == "SELECT mrn FROM raw_phi.fhir_patient WHERE x = 'a,b'"
    assert event.logged_at == datetime(2026, 12, 13, 10, 0, 1, 123000, tzinfo=UTC)
    assert (event.user_name, event.application_name, event.session_line) == ("hdp_admin", "psql", 7)


def test_refused_access_and_failed_logins_are_kept() -> None:
    denied = load.event_of(
        _entry(
            error_severity="ERROR",
            state_code="42501",
            message="permission denied for table fhir_patient",
            statement="SELECT * FROM raw_phi.fhir_patient",
        )
    )
    assert denied is not None
    assert (denied.kind, denied.statement) == ("denied", "SELECT * FROM raw_phi.fhir_patient")
    failed = load.event_of(
        _entry(error_severity="FATAL", state_code="28P01", message="password authentication failed")
    )
    assert failed is not None and failed.kind == "login_failed"


def test_other_log_lines_are_skipped() -> None:
    assert load.event_of(_entry(message="checkpoint complete")) is None
    assert load.event_of(_entry(error_severity="ERROR", state_code="23505", message="dup")) is None


def test_only_whole_lines_are_read() -> None:
    first = json.dumps(_entry(message=AUDIT_READ)).encode()
    data = first + b"\n" + b'{"timestamp": "2026-12-13 10:'
    lines, used = load.complete_lines(data)
    assert (lines, used) == ([(0, first)], len(first) + 1)
    assert load.complete_lines(b"partial") == ([], 0)


def test_unreadable_lines_are_skipped() -> None:
    lines = [(0, b"not json"), (9, b""), (10, json.dumps(_entry(message=AUDIT_READ)).encode())]
    assert [(p, e.object_name) for p, e in load.events_in(lines)] == [(10, "raw_phi.fhir_patient")]


def test_lines_of_different_sessions_with_the_same_line_number_are_all_kept() -> None:
    same = json.dumps(_entry(message=AUDIT_READ, line_num=1)).encode()
    lines, _ = load.complete_lines(same + b"\n" + same + b"\n")
    assert [p for p, _ in load.events_in(lines)] == [0, len(same) + 1]

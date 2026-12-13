"""Load the Postgres audit log into audit.events and raise alerts (GOV-5, GOV-6, CH-5).

Postgres writes its log as JSON lines (log_destination jsonlog, docker-compose.yml). This
reads the lines each file has gained since the last load, through Postgres itself
(pg_ls_logdir, pg_read_binary_file, as the admin), and keeps:

- pgaudit's entries (``AUDIT: ...``): object audit of every read and write on raw_phi and mpi,
  session audit of role and DDL changes (GOV-4);
- refused access, SQLSTATE 42501, such as an analyst querying raw_phi (CH-5);
- failed logins, SQLSTATE class 28.

Then it raises an alert (audit.alerts) for each new event that breaks a rule (GOV-6):

- ``identified_access_outside_pipeline``: a read or write of raw_phi or mpi by a login that is
  not a member of steward, from a client that is neither an Airflow task (application name
  ``airflow/...``) nor a platform tool (``hdp/...``, set by hdp_env);
- ``access_denied`` and ``login_failed``: every such event.

Usage (daily from the audit_load DAG, or `make audit-load`):
    uv run python -m audit.load
"""

import csv
import json
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn

Conn = psycopg.Connection[TupleRow]
READ_CHUNK = 16 * 1024 * 1024
STATEMENT_LIMIT = 2000
IDENTIFIED_SCHEMAS = ("raw_phi.", "mpi.")


@dataclass(frozen=True, slots=True)
class Event:
    logged_at: datetime
    user_name: str | None
    database_name: str | None
    application_name: str | None
    session_id: str | None
    severity: str
    sql_state: str | None
    kind: str
    audit_class: str | None
    command: str | None
    object_type: str | None
    object_name: str | None
    message: str
    statement: str | None
    session_line: int | None


def log_time(text: str) -> datetime:
    """A jsonlog timestamp, ``2026-12-13 10:00:01.123 UTC`` (log_timezone is UTC)."""
    stamp, _, zone = text.rpartition(" ")
    if zone == "UTC":
        return datetime.fromisoformat(stamp).replace(tzinfo=UTC)
    return datetime.fromisoformat(text)


def parse_audit(message: str) -> tuple[str, str, str, str, str] | None:
    """pgaudit's ``AUDIT: type,statement,substatement,class,command,object type,object name,
    statement,parameter`` as (class, command, object type, object name, statement)."""
    if not message.startswith("AUDIT: "):
        return None
    fields = next(csv.reader([message[len("AUDIT: ") :]]), [])
    if len(fields) < 8:
        return None
    return fields[3], fields[4], fields[5], fields[6], fields[7]


def event_of(entry: dict[str, Any]) -> Event | None:
    """The audit event in one JSON log entry, or None when it is not one we keep."""
    message = str(entry.get("message", ""))
    state = entry.get("state_code")
    audit = parse_audit(message)
    if audit is not None:
        kind = "audit"
    elif state == "42501":
        kind = "denied"
    elif isinstance(state, str) and state.startswith("28"):
        kind = "login_failed"
    else:
        return None
    audit_class, command, object_type, object_name, statement = audit or (
        None,
        None,
        None,
        None,
        entry.get("statement"),
    )
    return Event(
        logged_at=log_time(str(entry["timestamp"])),
        user_name=entry.get("user"),
        database_name=entry.get("dbname"),
        application_name=entry.get("application_name"),
        session_id=entry.get("session_id"),
        severity=str(entry.get("error_severity", "")),
        sql_state=state,
        kind=kind,
        audit_class=audit_class or None,
        command=command or None,
        object_type=object_type or None,
        object_name=object_name or None,
        message=message[:STATEMENT_LIMIT],
        statement=statement[:STATEMENT_LIMIT] if statement else None,
        session_line=entry.get("line_num") if isinstance(entry.get("line_num"), int) else None,
    )


def complete_lines(data: bytes) -> tuple[list[tuple[int, bytes]], int]:
    """The whole lines in ``data``, each with its byte position in it, and how many bytes
    they take; a last line still being written is left for the next load."""
    end = data.rfind(b"\n")
    if end < 0:
        return [], 0
    lines, position = [], 0
    for line in data[:end].split(b"\n"):
        lines.append((position, line))
        position += len(line) + 1
    return lines, end + 1


def events_in(lines: Iterable[tuple[int, bytes]]) -> Iterator[tuple[int, Event]]:
    """Each kept event with its line's position (a line's position in the file is unique;
    Postgres's line_num counts per session)."""
    for position, line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        event = event_of(entry)
        if event is not None:
            yield position, event


def load(conn: Conn) -> dict[str, int]:
    files = conn.execute(
        "SELECT f.name, f.size, coalesce(o.bytes_read, 0) FROM pg_ls_logdir() f"
        " LEFT JOIN audit.log_offset o ON o.log_file = f.name"
        " WHERE f.name LIKE '%.json' ORDER BY f.name"
    ).fetchall()
    loaded = 0
    for name, size, offset in files:
        while offset < size:
            row = conn.execute(
                "SELECT pg_read_binary_file(current_setting('log_directory') || '/' || %s, %s, %s)",
                (name, offset, min(READ_CHUNK, size - offset)),
            ).fetchone()
            lines, used = complete_lines(bytes(row[0]) if row else b"")
            if used == 0:
                break
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO audit.events (logged_at, user_name, database_name,"
                    " application_name, session_id, severity, sql_state, kind, audit_class,"
                    " command, object_type, object_name, message, statement, session_line,"
                    " log_file, log_offset) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                    " %s, %s, %s, %s, %s, %s) ON CONFLICT (log_file, log_offset) DO NOTHING",
                    [
                        (
                            e.logged_at,
                            e.user_name,
                            e.database_name,
                            e.application_name,
                            e.session_id,
                            e.severity,
                            e.sql_state,
                            e.kind,
                            e.audit_class,
                            e.command,
                            e.object_type,
                            e.object_name,
                            e.message,
                            e.statement,
                            e.session_line,
                            name,
                            offset + position,
                        )
                        for position, e in events_in(lines)
                    ],
                )
                loaded += max(cur.rowcount, 0)
            offset += used
            conn.execute(
                "INSERT INTO audit.log_offset (log_file, bytes_read) VALUES (%s, %s)"
                " ON CONFLICT (log_file) DO UPDATE SET bytes_read = excluded.bytes_read,"
                " loaded_at = now()",
                (name, offset),
            )
    return {"files": len(files), "events": loaded, "alerts": raise_alerts(conn)}


def raise_alerts(conn: Conn) -> int:
    """GOV-6: an alert for every event not yet judged that breaks a rule."""
    cur = conn.execute(
        "WITH RECURSIVE stewards AS ("
        "  SELECT member FROM pg_auth_members WHERE roleid = 'steward'::regrole"
        "  UNION SELECT m.member FROM pg_auth_members m JOIN stewards s ON m.roleid = s.member"
        "), steward_names AS (SELECT rolname FROM pg_roles JOIN stewards ON oid = member)"
        " INSERT INTO audit.alerts (event_id, rule)"
        " SELECT e.event_id, CASE e.kind WHEN 'denied' THEN 'access_denied'"
        "   WHEN 'login_failed' THEN 'login_failed'"
        "   ELSE 'identified_access_outside_pipeline' END"
        " FROM audit.events e"
        " WHERE NOT EXISTS (SELECT 1 FROM audit.alerts a WHERE a.event_id = e.event_id)"
        " AND (e.kind IN ('denied', 'login_failed') OR ("
        "   e.audit_class IN ('READ', 'WRITE')"
        "   AND (e.object_name LIKE 'raw_phi.%%' OR e.object_name LIKE 'mpi.%%')"
        "   AND e.user_name NOT IN (SELECT rolname FROM steward_names)"
        "   AND coalesce(e.application_name, '') NOT LIKE 'airflow/%%'"
        "   AND coalesce(e.application_name, '') NOT LIKE 'hdp/%%'))"
    )
    return max(cur.rowcount, 0)


def main() -> int:
    with psycopg.connect(warehouse_dsn()) as conn:
        result = load(conn)
        recent = conn.execute(
            "SELECT a.rule, e.user_name, e.application_name, coalesce(e.object_name, e.message),"
            " e.logged_at FROM audit.alerts a JOIN audit.events e USING (event_id)"
            " WHERE a.raised_at > now() - interval '1 minute' ORDER BY e.logged_at DESC LIMIT 20"
        ).fetchall()
    report = {
        **result,
        "new_alerts": [
            {"rule": r[0], "user": r[1], "via": r[2], "what": r[3], "at": r[4].isoformat()}
            for r in recent
        ],
    }
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

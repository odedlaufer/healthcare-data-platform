"""CH-5 and GOV-6 against the live warehouse: an analyst's query of raw_phi is refused, logged,
loaded into audit.events and alerted; so is a read of raw_phi from an unknown client."""

import secrets
import time
from collections.abc import Iterator
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest

from audit import load
from hdp_env import warehouse_dsn

pytestmark = pytest.mark.integration


@pytest.fixture
def analyst_login() -> Iterator[str]:
    """A throwaway login in the analyst role; its DSN."""
    name = f"ch5_analyst_{secrets.token_hex(4)}"
    password = secrets.token_hex(16)
    admin = warehouse_dsn()
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(
            psycopg.sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE analyst").format(
                psycopg.sql.Identifier(name), psycopg.sql.Literal(password)
            )
        )
    url = urlsplit(admin)
    netloc = f"{name}:{password}@{url.hostname}:{url.port or 5432}"
    try:
        yield urlunsplit((url.scheme, netloc, url.path, "", ""))
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(psycopg.sql.SQL("DROP ROLE {}").format(psycopg.sql.Identifier(name)))


def _acknowledge(conn: psycopg.Connection[tuple[object, ...]], column: str, value: str) -> None:
    """Acknowledge the alerts a test raised on purpose, so the open count stays meaningful."""
    query = (
        "UPDATE audit.alerts a SET acknowledged_at = now() FROM audit.events e"
        " WHERE e.event_id = a.event_id AND a.acknowledged_at IS NULL AND e.{} = %s"
    )
    conn.execute(psycopg.sql.SQL(query).format(psycopg.sql.Identifier(column)), (value,))


def _alerts_for(user: str, attempts: int = 10) -> list[tuple[str, str]]:
    """Load the log until the user's alerts appear (the log is written asynchronously)."""
    with psycopg.connect(warehouse_dsn(), autocommit=True) as conn:
        for _ in range(attempts):
            load.load(conn)
            rows = conn.execute(
                "SELECT a.rule, coalesce(e.statement, e.message) FROM audit.alerts a"
                " JOIN audit.events e USING (event_id) WHERE e.user_name = %s",
                (user,),
            ).fetchall()
            if rows:
                _acknowledge(conn, "user_name", user)
                return [(str(r[0]), str(r[1])) for r in rows]
            time.sleep(1)
    return []


def test_an_analyst_querying_raw_phi_is_refused_logged_and_alerted(analyst_login: str) -> None:
    user = urlsplit(analyst_login).username
    assert user is not None
    with (
        psycopg.connect(analyst_login, autocommit=True) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute("SELECT mrn FROM raw_phi.fhir_patient LIMIT 1")
    alerts = _alerts_for(user)
    assert ("access_denied", "SELECT mrn FROM raw_phi.fhir_patient LIMIT 1") in alerts


def test_a_read_of_raw_phi_from_an_unknown_client_is_alerted() -> None:
    marker = f"gov6_{secrets.token_hex(4)}"
    with psycopg.connect(warehouse_dsn(), autocommit=True, application_name=marker) as conn:
        conn.execute("SELECT count(*) FROM raw_phi.fhir_patient")
    with psycopg.connect(warehouse_dsn(), autocommit=True) as conn:
        for _ in range(10):
            load.load(conn)
            row = conn.execute(
                "SELECT a.rule FROM audit.alerts a JOIN audit.events e USING (event_id)"
                " WHERE e.application_name = %s",
                (marker,),
            ).fetchone()
            if row:
                _acknowledge(conn, "application_name", marker)
                break
            time.sleep(1)
    assert row == ("identified_access_outside_pipeline",)


def test_the_platform_own_reads_are_not_alerted() -> None:
    with psycopg.connect(warehouse_dsn(), autocommit=True, application_name="hdp/test") as conn:
        conn.execute("SELECT count(*) FROM raw_phi.fhir_patient")
        time.sleep(2)
        load.load(conn)
        row = conn.execute(
            "SELECT count(*) FROM audit.alerts a JOIN audit.events e USING (event_id)"
            " WHERE e.application_name = 'hdp/test'"
        ).fetchone()
    assert row == (0,)

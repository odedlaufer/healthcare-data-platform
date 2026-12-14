"""GOV-1: the live role and grant model matches the permission matrix in PRD section 7.1."""

import os
from collections.abc import Iterator
from typing import Any, LiteralString

import psycopg
import pytest
from psycopg import errors, sql
from psycopg.rows import TupleRow

from hdp_env import secret

pytestmark = pytest.mark.integration

Conn = psycopg.Connection[TupleRow]

ZONE_SCHEMAS = (
    "raw_phi",
    "mpi",
    "deid",
    "cdm",
    "vocab",
    "results",
    "marts",
    "census",
    "ops",
    "audit",
    "truth",
    "omop_stage",
)
PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
READ = frozenset({"SELECT"})
READ_WRITE = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})

# Which schemas each role can enter (section 7.1).
SCHEMA_USAGE: dict[str, set[str]] = {
    # The steward also reads the audit trail (GOV-5). The steward and the analyst enter ops
    # only to call ops.visible_sources, which the row policies use (GOV-2); no ops table.
    "steward": {"raw_phi", "mpi", "deid", "census", "audit", "ops"},
    "analyst": {"deid", "cdm", "vocab", "results", "marts", "ops"},
    # The researcher enters marts for its small-cell-suppressed views only (FR-AN5).
    "researcher": {"vocab", "marts"},
    "census_viewer": {"census"},
    # The data-quality and governance dashboards' roles (FR-AN6, migration 029).
    "quality_viewer": {"ops"},
    "audit_viewer": {"audit"},
    # The catalog's ingestion reads the system catalogs only (GOV-7, migration 031).
    "catalog_reader": set(),
}

# Privileges each role gets on new engineer-owned tables (section 7.1, GOV-4).
TABLE_PRIVILEGES: dict[str, dict[str, frozenset[str]]] = {
    "steward": {
        "raw_phi": READ,
        "mpi": frozenset({"SELECT", "INSERT", "UPDATE"}),
        "deid": READ,
        "census": READ,
    },
    "analyst": dict.fromkeys(("deid", "cdm", "vocab", "results", "marts"), READ),
    "researcher": {"vocab": READ},
    "census_viewer": {},
    "quality_viewer": {},
    "audit_viewer": {},
    "catalog_reader": {},
    "pgaudit_auditor": dict.fromkeys(("raw_phi", "mpi"), READ_WRITE),
}


def _dsn() -> str:
    url = os.environ.get("HDP_DATABASE_URL")
    if url:
        return url
    password = secret("POSTGRES_PASSWORD")
    return f"postgresql://hdp_admin:{password}@127.0.0.1:45432/healthcare"


def _scalar(conn: Conn, query: LiteralString, params: tuple[Any, ...] = ()) -> Any:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return row[0]


@pytest.fixture(scope="module")
def conn() -> Iterator[Conn]:
    with psycopg.connect(_dsn(), autocommit=True) as connection:
        yield connection


@pytest.fixture
def probe_tables(conn: Conn) -> Iterator[None]:
    """Create one table per zone schema as engineer; everything is rolled back afterwards."""
    with conn.transaction(force_rollback=True):
        conn.execute("SET LOCAL ROLE engineer")
        for schema in ZONE_SCHEMAS:
            conn.execute(
                sql.SQL("CREATE TABLE {}.gov_probe (id int)").format(sql.Identifier(schema))
            )
        conn.execute("RESET ROLE")
        yield


def test_engineer_owns_every_zone_schema(conn: Conn) -> None:
    rows = conn.execute(
        "SELECT nspname, pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = ANY(%s)",
        (list(ZONE_SCHEMAS),),
    ).fetchall()
    assert dict(rows) == dict.fromkeys(ZONE_SCHEMAS, "engineer")


@pytest.mark.parametrize("role", sorted(SCHEMA_USAGE))
def test_schema_usage(conn: Conn, role: str) -> None:
    granted = {
        schema
        for schema in (*ZONE_SCHEMAS, "public")
        if _scalar(conn, "SELECT has_schema_privilege(%s, %s, 'USAGE')", (role, schema))
    }
    assert granted == SCHEMA_USAGE[role]


@pytest.mark.parametrize("role", sorted(TABLE_PRIVILEGES))
@pytest.mark.usefixtures("probe_tables")
def test_default_table_privileges(conn: Conn, role: str) -> None:
    granted: dict[str, frozenset[str]] = {}
    for schema in ZONE_SCHEMAS:
        privileges = frozenset(
            privilege
            for privilege in PRIVILEGES
            if _scalar(
                conn,
                "SELECT has_table_privilege(%s, %s, %s)",
                (role, f"{schema}.gov_probe", privilege),
            )
        )
        if privileges:
            granted[schema] = privileges
    assert granted == TABLE_PRIVILEGES[role]


@pytest.mark.usefixtures("probe_tables")
def test_analyst_is_denied_raw_phi(conn: Conn) -> None:
    with pytest.raises(errors.InsufficientPrivilege), conn.transaction():
        conn.execute("SET LOCAL ROLE analyst")
        conn.execute("SELECT * FROM raw_phi.gov_probe")


@pytest.mark.usefixtures("probe_tables")
def test_steward_can_read_raw_phi(conn: Conn) -> None:
    with conn.transaction():
        conn.execute("SET LOCAL ROLE steward")
        assert conn.execute("SELECT count(*) FROM raw_phi.gov_probe").fetchall() == [(0,)]


def test_public_has_no_database_access(conn: Conn) -> None:
    locked = _scalar(
        conn,
        """
        SELECT d.datacl IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM aclexplode(d.datacl) a WHERE a.grantee = 0)
        FROM pg_database d
        WHERE d.datname = current_database()
        """,
    )
    assert locked is True


def test_pgaudit_object_audit_role(conn: Conn) -> None:
    assert _scalar(conn, "SELECT current_setting('pgaudit.role')") == "pgaudit_auditor"


def test_omop_cdm_tables_owned_by_engineer(conn: Conn) -> None:
    rows = conn.execute(
        """
        SELECT schemaname, count(*), array_agg(DISTINCT tableowner)
        FROM pg_tables
        WHERE schemaname IN ('cdm', 'vocab')
        GROUP BY schemaname
        """
    ).fetchall()
    assert {schema: (count, owners) for schema, count, owners in rows} == {
        "cdm": (29, ["engineer"]),
        "vocab": (10, ["engineer"]),
    }


@pytest.mark.parametrize(
    ("role", "table", "allowed"),
    [
        ("analyst", "cdm.person", True),
        ("analyst", "vocab.concept", True),
        ("researcher", "vocab.concept", True),
        ("researcher", "cdm.person", False),
        ("steward", "cdm.person", False),
        ("census_viewer", "vocab.concept", False),
    ],
)
def test_omop_cdm_read_access(conn: Conn, role: str, table: str, allowed: bool) -> None:
    assert _scalar(conn, "SELECT has_table_privilege(%s, %s, 'SELECT')", (role, table)) is allowed


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        ("engineer", True),
        ("steward", False),
        ("analyst", False),
        ("researcher", False),
        ("census_viewer", False),
        ("catalog_reader", False),
    ],
)
def test_only_engineer_can_create_temporary_tables(conn: Conn, role: str, allowed: bool) -> None:
    query = "SELECT has_database_privilege(%s, current_database(), 'TEMPORARY')"
    assert _scalar(conn, query, (role,)) is allowed


@pytest.mark.parametrize("role", ["analyst", "steward"])
def test_ops_tables_stay_closed_to_readers(conn: Conn, role: str) -> None:
    readable = conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'ops' AND c.relkind IN ('r', 'v', 'm', 'p')"
        " AND has_table_privilege(%s, c.oid, 'SELECT')",
        (role,),
    ).fetchall()
    assert readable == []


def test_analysts_read_the_de_identified_person_and_notes_only_masked(conn: Conn) -> None:
    for table in ("deid.person", "deid.document_reference"):
        assert not _scalar(conn, "SELECT has_table_privilege('analyst', %s, 'SELECT')", (table,))
    for view in ("deid.person_masked", "deid.document_reference_masked"):
        assert _scalar(conn, "SELECT has_table_privilege('analyst', %s, 'SELECT')", (view,))


REFRESH_SCHEMAS = (
    "vocab_next",
    "vocab_prev",
    "omop_stage_next",
    "cdm_next",
    "ops_next",
    "marts_next",
)


def test_vocab_refresh_schemas_are_the_engineers_alone(conn: Conn) -> None:
    """FR-AF3, migration 032: the test build is not a second door to the data."""
    rows = conn.execute(
        "SELECT nspname, pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = ANY(%s)",
        (list(REFRESH_SCHEMAS),),
    ).fetchall()
    assert dict(rows) == dict.fromkeys(REFRESH_SCHEMAS, "engineer")
    for role in sorted(SCHEMA_USAGE):
        for schema in REFRESH_SCHEMAS:
            usage = "SELECT has_schema_privilege(%s, %s, 'USAGE')"
            assert not _scalar(conn, usage, (role, schema)), (role, schema)


@pytest.mark.parametrize(
    ("role", "privilege", "allowed"),
    [
        ("steward", "INSERT", True),
        ("steward", "SELECT", True),
        ("steward", "UPDATE", False),
        ("steward", "DELETE", False),
        ("audit_viewer", "SELECT", True),
        ("analyst", "SELECT", False),
        ("researcher", "SELECT", False),
    ],
)
def test_reidentifications_are_recorded_by_the_steward_and_never_changed(
    conn: Conn, role: str, privilege: str, allowed: bool
) -> None:
    """Runbook, migration 034: the record of re-identifications is append-only."""
    query = "SELECT has_table_privilege(%s, 'audit.reidentification', %s)"
    assert _scalar(conn, query, (role, privilege)) is allowed

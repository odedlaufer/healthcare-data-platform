"""vocab_refresh: test a new Athena release beside the live one, then switch (FR-AF3, CH-4).

The steps, in order (the vocab_refresh DAG runs them; so does `make vocab-refresh`):

1. ``ohdsi.vocab.load_vocab --schema vocab_next``: the new release beside vocab.
2. ``validate``: every table has rows and none shrank below 90% of the live release; no
   'Maps to' or ancestor row points at a concept the release lacks. Lists the vocabulary
   versions that change.
3. ``prepare``: empties the test-build schemas and makes cdm_next's tables like cdm's.
4. ``test-build``: dbt builds the CDM, its tests and the marts from vocab_next into
   omop_stage_next, cdm_next, ops_next and marts_next (vars vocab_schema and schema_suffix).
5. ``ohdsi.jobs dqd_next``: DQD on cdm_next, into data/ohdsi/dqd_next.
6. ``compare``: the mapping rate of every source and CDM table, and DQD, old against new.
   It fails when a mapping rate drops by more than half a point or the new DQD misses DQ-12,
   and then nothing is switched.
7. ``switch``: in one transaction, the live tables move to vocab_prev and the new ones into
   vocab, with the live tables' grants. Readers see the old release or the new one.
8. The CDM is rebuilt on the new vocab (``hdp_env.dbt_runner build``), then ``cleanup``
   empties the test-build schemas.

``rollback`` swaps vocab and vocab_prev back. Every step that decides records its result in
ops.vocab_refresh, under the run id.

Usage:
    uv run python -m ohdsi.vocab.refresh validate|compare|switch|rollback --run-id ID --release R
    uv run python -m ohdsi.vocab.refresh prepare|test-build|cleanup
"""

import argparse
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, LiteralString

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from hdp_env import dbt_runner, warehouse_dsn
from ohdsi.dqd_gate import read_results, summarise
from ohdsi.vocab.load_vocab import NEXT_SCHEMA, SCHEMA, TABLES

Conn = psycopg.Connection[TupleRow]

PREV_SCHEMA = "vocab_prev"
SUFFIX = "_next"
BUILD_SCHEMAS = ("omop_stage_next", "cdm_next", "ops_next", "marts_next")
MIN_SHARE_OF_LIVE = 0.9
MAX_MAPPING_DROP = 0.005
DQD_OLD = Path("data/ohdsi/dqd/dqd_results.json")
DQD_NEW = Path("data/ohdsi/dqd_next/dqd_results.json")

ORPHAN_CHECKS: dict[str, LiteralString] = {
    "maps_to_missing_concept": (
        "SELECT count(*) FROM vocab_next.concept_relationship r"
        " WHERE r.relationship_id = 'Maps to' AND r.invalid_reason IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM vocab_next.concept c WHERE c.concept_id = r.concept_id_2)"
    ),
    "ancestor_missing_concept": (
        "SELECT count(*) FROM vocab_next.concept_ancestor a"
        " WHERE NOT EXISTS (SELECT 1 FROM vocab_next.concept c"
        " WHERE c.concept_id = a.descendant_concept_id)"
    ),
}


def _scalar(conn: Conn, query: Any, params: Any = None) -> Any:
    row = conn.execute(query, params).fetchone()
    return row[0] if row else None


def _count(conn: Conn, schema: str, table: str) -> int:
    return int(
        _scalar(conn, sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table)))
    )


def _versions(conn: Conn, schema: str) -> dict[str, str]:
    rows = conn.execute(
        sql.SQL("SELECT vocabulary_id, coalesce(vocabulary_version, '') FROM {}").format(
            sql.Identifier(schema, "vocabulary")
        )
    ).fetchall()
    return {str(v): str(version) for v, version in rows}


def judge_validation(
    live: Mapping[str, int], new: Mapping[str, int], orphans: Mapping[str, int]
) -> list[str]:
    """What is wrong with the new release; empty when it may be tested."""
    problems = [f"{table} is empty" for table in TABLES if not new.get(table)]
    problems += [
        f"{table} shrank to {new[table]:,} rows from {live[table]:,}"
        for table in TABLES
        if new.get(table) and live.get(table) and new[table] < MIN_SHARE_OF_LIVE * live[table]
    ]
    problems += [f"{name}: {count:,} rows" for name, count in orphans.items() if count]
    return problems


def validate(conn: Conn) -> dict[str, Any]:
    live = {t: _count(conn, SCHEMA, t) for t in TABLES}
    new = {t: _count(conn, NEXT_SCHEMA, t) for t in TABLES}
    orphans = {name: int(_scalar(conn, query)) for name, query in ORPHAN_CHECKS.items()}
    old_versions, new_versions = _versions(conn, SCHEMA), _versions(conn, NEXT_SCHEMA)
    changed = {
        v: {"old": old_versions.get(v), "new": new_versions.get(v)}
        for v in sorted(set(old_versions) | set(new_versions))
        if old_versions.get(v) != new_versions.get(v)
    }
    problems = judge_validation(live, new, orphans)
    return {
        "passed": not problems,
        "problems": problems,
        "rows": {"live": live, "new": new},
        "orphans": orphans,
        "versions_changed": changed,
    }


def _relations(conn: Conn, schema: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = %s AND c.relkind IN ('r', 'v', 'm', 'p')",
        (schema,),
    ).fetchall()
    return [(str(name), str(kind)) for name, kind in rows]


def _empty(conn: Conn, schema: str) -> int:
    dropped = 0
    for name, kind in _relations(conn, schema):
        keyword = {"v": "VIEW", "m": "MATERIALIZED VIEW"}.get(kind, "TABLE")
        statement = sql.SQL("DROP {} IF EXISTS {} CASCADE").format(
            sql.SQL(keyword), sql.Identifier(schema, name)
        )
        conn.execute(statement)
        dropped += 1
    return dropped


def prepare(conn: Conn) -> dict[str, int]:
    """Empty the test-build schemas; make cdm_next's tables like cdm's, so DQD finds every
    CDM table, the ones dbt does not build included."""
    dropped = sum(_empty(conn, schema) for schema in BUILD_SCHEMAS)
    tables = [name for name, kind in _relations(conn, "cdm") if kind in ("r", "p")]
    for table in tables:
        conn.execute(
            sql.SQL("CREATE TABLE {} (LIKE {} INCLUDING ALL)").format(
                sql.Identifier("cdm_next", table), sql.Identifier("cdm", table)
            )
        )
    return {"dropped": dropped, "cdm_tables": len(tables)}


def cleanup(conn: Conn) -> dict[str, int]:
    return {"dropped": sum(_empty(conn, s) for s in (*BUILD_SCHEMAS, NEXT_SCHEMA))}


def test_build_args() -> list[str]:
    target = Path(os.environ.get("DBT_TARGET_PATH", "target")) / "next"
    variables = json.dumps({"vocab_schema": NEXT_SCHEMA, "schema_suffix": SUFFIX})
    return [
        "build",
        "--full-refresh",
        "--exclude",
        "tag:dq11",
        "--vars",
        variables,
        "--target-path",
        str(target),
    ]


def _rates(conn: Conn, schema: str) -> dict[str, float]:
    rows = conn.execute(
        sql.SQL("SELECT source, cdm_table, rate FROM {} WHERE rate IS NOT NULL").format(
            sql.Identifier(schema, "mapping_rate")
        )
    ).fetchall()
    return {f"{source}.{table}": float(rate) for source, table, rate in rows}


def _dqd(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    summary = summarise(read_results(path))
    return {
        "pass_rate": None if summary.pass_rate is None else round(summary.pass_rate, 4),
        "required_failed": summary.required_failed,
        "dq12_passed": summary.gate_passed,
    }


def judge_comparison(
    old_rates: Mapping[str, float],
    new_rates: Mapping[str, float],
    new_dqd: Mapping[str, Any] | None,
) -> list[str]:
    problems = [
        f"mapping rate of {key} fell from {old:.4f} to {new_rates.get(key, 0.0):.4f}"
        for key, old in sorted(old_rates.items())
        if new_rates.get(key, 0.0) < old - MAX_MAPPING_DROP
    ]
    if new_dqd is None:
        problems.append("no DQD results for the test build: run ohdsi.jobs dqd_next")
    elif not new_dqd["dq12_passed"]:
        problems.append(f"the test build misses DQ-12: pass rate {new_dqd['pass_rate']}")
    return problems


def compare(conn: Conn, dqd_old: Path = DQD_OLD, dqd_new: Path = DQD_NEW) -> dict[str, Any]:
    old_rates, new_rates = _rates(conn, "ops"), _rates(conn, "ops_next")
    old_dqd, new_dqd = _dqd(dqd_old), _dqd(dqd_new)
    problems = judge_comparison(old_rates, new_rates, new_dqd)
    return {
        "passed": not problems,
        "problems": problems,
        "mapping_rate": {
            key: {"old": old_rates.get(key), "new": new_rates.get(key)}
            for key in sorted(set(old_rates) | set(new_rates))
        },
        "dqd": {"old": old_dqd, "new": new_dqd},
    }


def _grants(conn: Conn, schema: str, table: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT pg_get_userbyid(a.grantee), a.privilege_type"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,"
        " aclexplode(c.relacl) a"
        " WHERE n.nspname = %s AND c.relname = %s AND a.grantee <> c.relowner AND a.grantee <> 0",
        (schema, table),
    ).fetchall()
    return [(str(role), str(privilege)) for role, privilege in rows]


def _move(conn: Conn, table: str, source: str, target: str) -> None:
    conn.execute(
        sql.SQL("ALTER TABLE {} SET SCHEMA {}").format(
            sql.Identifier(source, table), sql.Identifier(target)
        )
    )


def _grant_like(conn: Conn, table: str, model_schema: str, schema: str) -> None:
    for role, privilege in _grants(conn, model_schema, table):
        conn.execute(
            sql.SQL("GRANT {} ON {} TO {}").format(
                sql.SQL(privilege), sql.Identifier(schema, table), sql.Identifier(role)
            )
        )


def switch(conn: Conn) -> dict[str, Any]:
    """vocab -> vocab_prev and vocab_next -> vocab, table by table, in the caller's transaction."""
    missing = [t for t in TABLES if not _count_or_none(conn, NEXT_SCHEMA, t)]
    if missing:
        raise RuntimeError(f"vocab_next has no {', '.join(missing)}: load and test a release first")
    for table in TABLES:
        conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(PREV_SCHEMA, table)))
        _move(conn, table, SCHEMA, PREV_SCHEMA)
        _move(conn, table, NEXT_SCHEMA, SCHEMA)
        _grant_like(conn, table, PREV_SCHEMA, SCHEMA)
    return {"switched": list(TABLES), "versions": _versions(conn, SCHEMA)}


def rollback(conn: Conn) -> dict[str, Any]:
    """vocab <-> vocab_prev, through vocab_next; grants travel with the tables."""
    missing = [t for t in TABLES if _count_or_none(conn, PREV_SCHEMA, t) is None]
    if missing:
        raise RuntimeError(f"vocab_prev has no {', '.join(missing)}: nothing to roll back to")
    for table in TABLES:
        conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(NEXT_SCHEMA, table)))
        _move(conn, table, SCHEMA, NEXT_SCHEMA)
        _move(conn, table, PREV_SCHEMA, SCHEMA)
        _move(conn, table, NEXT_SCHEMA, PREV_SCHEMA)
    return {"rolled_back": list(TABLES), "versions": _versions(conn, SCHEMA)}


def _count_or_none(conn: Conn, schema: str, table: str) -> int | None:
    exists = _scalar(conn, "SELECT to_regclass(%s) IS NOT NULL", (f"{schema}.{table}",))
    return _count(conn, schema, table) if exists else None


def record(conn: Conn, run_id: str, release: str, step: str, result: Mapping[str, Any]) -> None:
    conn.execute(
        "INSERT INTO ops.vocab_refresh (run_id, release, step, passed, details)"
        " VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (run_id, step) DO UPDATE SET passed = EXCLUDED.passed,"
        " details = EXCLUDED.details, recorded_at = now()",
        (run_id, release, step, bool(result.get("passed", True)), Jsonb(dict(result))),
    )


def compared_ok(conn: Conn, run_id: str) -> bool:
    return bool(
        _scalar(
            conn,
            "SELECT passed FROM ops.vocab_refresh WHERE run_id = %s AND step = 'compared'",
            (run_id,),
        )
    )


STEPS = ("validate", "prepare", "test-build", "compare", "switch", "rollback", "cleanup")
RECORDED = {
    "validate": "validated",
    "compare": "compared",
    "switch": "switched",
    "rollback": "rolled_back",
}


def run_step(conn: Conn, step: str, run_id: str, release: str) -> dict[str, Any]:
    if step == "switch" and not compared_ok(conn, run_id):
        raise RuntimeError(f"run {run_id} has no passed comparison: nothing switched")
    actions = {
        "validate": validate,
        "prepare": prepare,
        "compare": compare,
        "switch": switch,
        "rollback": rollback,
        "cleanup": cleanup,
    }
    result: dict[str, Any] = actions[step](conn)
    if step in RECORDED:
        record(conn, run_id, release, RECORDED[step], result)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=STEPS)
    parser.add_argument("--run-id", default="manual")
    parser.add_argument("--release", default="")
    args = parser.parse_args(argv)
    if args.step == "test-build":
        return dbt_runner.main(test_build_args())
    with psycopg.connect(warehouse_dsn()) as conn:
        conn.execute("SET LOCAL ROLE engineer")
        result = run_step(conn, args.step, args.run_id, args.release)
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("passed", True) else 1


if __name__ == "__main__":
    sys.exit(main())

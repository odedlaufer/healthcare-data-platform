"""vocab_refresh (FR-AF3, CH-4): a release that fails validation or makes mapping or DQD worse
is never switched in; a switch moves the live release aside with its grants, and a rollback
puts it back."""

import json
import re
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql

from hdp_env import dbt_runner
from ohdsi.vocab import refresh
from ohdsi.vocab.load_vocab import TABLES


class Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


class FakeWarehouse:
    """Just enough of the warehouse, by schema and table: row counts, versions, grants."""

    def __init__(self) -> None:
        self.tables: dict[tuple[str, str], dict[str, Any]] = {}
        for schema, version in (("vocab", "v1"), ("vocab_next", "v2")):
            for table in TABLES:
                self.tables[(schema, table)] = {"rows": 100, "grants": [], "version": version}
        for table in TABLES:
            self.tables[("vocab", table)]["grants"] = [("analyst", "SELECT")]
        self.tables[("cdm", "person")] = {"rows": 1}
        self.tables[("cdm", "note")] = {"rows": 0}
        self.tables[("ops_next", "mapping_rate")] = {"rows": 1}
        self.orphans = {name: 0 for name in refresh.ORPHAN_CHECKS}
        self.rates: dict[str, list[tuple[str, str, float]]] = {
            "ops": [("hospital_a", "measurement", 0.99)],
            "ops_next": [("hospital_a", "measurement", 0.995)],
        }
        self.records: dict[tuple[str, str], tuple[bool, dict[str, Any]]] = {}
        self.statements: list[str] = []

    def execute(self, query: Any, params: Any = None) -> Result:
        text = query if isinstance(query, str) else query.as_string(None)
        self.statements.append(text)
        for name, check in refresh.ORPHAN_CHECKS.items():
            if text == check:
                return Result([(self.orphans[name],)])
        if match := re.fullmatch(r'SELECT count\(\*\) FROM "(\w+)"\."(\w+)"', text):
            return Result([(self.tables[(match[1], match[2])]["rows"],)])
        if match := re.search(r'FROM "(\w+)"\."vocabulary"', text):
            return Result([("LOINC", self.tables[(match[1], "vocabulary")]["version"])])
        if "relkind IN" in text:
            schema = params[0]
            return Result([(t, "r") for s, t in self.tables if s == schema])
        if match := re.match(
            r'DROP (?:TABLE|VIEW|MATERIALIZED VIEW) IF EXISTS "(\w+)"\."(\w+)"', text
        ):
            self.tables.pop((match[1], match[2]), None)
            return Result([])
        if match := re.match(r'CREATE TABLE "(\w+)"\."(\w+)" \(LIKE', text):
            self.tables[(match[1], match[2])] = {"rows": 0}
            return Result([])
        if match := re.search(r'FROM "(\w+)"\."mapping_rate"', text):
            return Result(list(self.rates[match[1]]))
        if "aclexplode" in text:
            return Result(list(self.tables[tuple(params)].get("grants", [])))
        if match := re.match(r'ALTER TABLE "(\w+)"\."(\w+)" SET SCHEMA "(\w+)"', text):
            self.tables[(match[3], match[2])] = self.tables.pop((match[1], match[2]))
            return Result([])
        if match := re.match(r'GRANT (\w+) ON "(\w+)"\."(\w+)" TO "(\w+)"', text):
            self.tables[(match[2], match[3])].setdefault("grants", []).append((match[4], match[1]))
            return Result([])
        if "to_regclass" in text:
            schema, table = params[0].split(".")
            return Result([((schema, table) in self.tables,)])
        if text.startswith("INSERT INTO ops.vocab_refresh"):
            run_id, _release, step, passed, details = params
            self.records[(run_id, step)] = (passed, details.obj)
            return Result([])
        if text.startswith("SELECT passed FROM ops.vocab_refresh"):
            record = self.records.get((params[0], "compared"))
            return Result([(record[0],)] if record else [])
        raise AssertionError(f"unexpected statement: {text}")


@pytest.fixture
def warehouse() -> FakeWarehouse:
    return FakeWarehouse()


@pytest.fixture
def dqd(tmp_path: Path) -> tuple[Path, Path]:
    def write(name: str, failed: int) -> Path:
        checks = [{"cdmTableName": "PERSON", "checkName": "x", "failed": 0}] * (100 - failed)
        checks += [{"cdmTableName": "PERSON", "checkName": "y", "failed": 1}] * failed
        path = tmp_path / name
        path.write_text(json.dumps({"CheckResults": checks}))
        return path

    return write("old.json", 3), write("new.json", 2)


def _run(conn: FakeWarehouse, step: str, run_id: str = "r1") -> dict[str, Any]:
    return refresh.run_step(conn, step, run_id, "v2")  # type: ignore[arg-type]


def test_a_complete_release_validates_and_lists_changed_versions(warehouse: FakeWarehouse) -> None:
    result = _run(warehouse, "validate")
    assert result["passed"] is True
    assert result["versions_changed"] == {"LOINC": {"old": "v1", "new": "v2"}}
    assert warehouse.records[("r1", "validated")][0] is True


def test_an_empty_shrunken_or_dangling_release_fails() -> None:
    live = dict.fromkeys(TABLES, 100)
    new = {**live, "concept": 0, "concept_relationship": 50}
    problems = refresh.judge_validation(live, new, {"maps_to_missing_concept": 3})
    assert problems == [
        "concept is empty",
        "concept_relationship shrank to 50 rows from 100",
        "maps_to_missing_concept: 3 rows",
    ]


def test_prepare_empties_the_build_schemas_and_copies_every_cdm_table(
    warehouse: FakeWarehouse,
) -> None:
    result = _run(warehouse, "prepare")
    assert result == {"dropped": 1, "cdm_tables": 2}
    assert ("cdm_next", "note") in warehouse.tables
    assert ("ops_next", "mapping_rate") not in warehouse.tables


def test_the_test_build_goes_beside_the_live_cdm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DBT_TARGET_PATH", "/opt/dbt/target")
    args = refresh.test_build_args()
    variables = json.loads(args[args.index("--vars") + 1])
    assert variables == {"vocab_schema": "vocab_next", "schema_suffix": "_next"}
    assert args[args.index("--target-path") + 1] == "/opt/dbt/target/next"
    assert args[:4] == ["build", "--full-refresh", "--exclude", "tag:dq11"]


def test_compare_passes_when_nothing_gets_worse(
    warehouse: FakeWarehouse, dqd: tuple[Path, Path]
) -> None:
    result = refresh.compare(warehouse, *dqd)  # type: ignore[arg-type]
    assert result["passed"] is True
    assert result["dqd"]["old"]["pass_rate"] == 0.97
    assert result["dqd"]["new"]["pass_rate"] == 0.98
    assert result["mapping_rate"] == {"hospital_a.measurement": {"old": 0.99, "new": 0.995}}


def test_a_mapping_drop_or_a_missed_dq12_blocks_the_switch() -> None:
    problems = refresh.judge_comparison(
        {"mimic.drug_exposure": 0.98, "mimic.measurement": 0.99},
        {"mimic.drug_exposure": 0.97, "mimic.measurement": 0.987},
        {"pass_rate": 0.9, "dq12_passed": False},
    )
    assert problems == [
        "mapping rate of mimic.drug_exposure fell from 0.9800 to 0.9700",
        "the test build misses DQ-12: pass rate 0.9",
    ]
    assert refresh.judge_comparison({}, {}, None) == [
        "no DQD results for the test build: run ohdsi.jobs dqd_next"
    ]


def test_switch_needs_a_passed_comparison(warehouse: FakeWarehouse) -> None:
    with pytest.raises(RuntimeError, match="no passed comparison"):
        _run(warehouse, "switch")
    warehouse.records[("r1", "compared")] = (False, {})
    with pytest.raises(RuntimeError, match="no passed comparison"):
        _run(warehouse, "switch")
    assert ("vocab", "concept") in warehouse.tables


def test_switch_moves_the_live_release_aside_with_its_grants(warehouse: FakeWarehouse) -> None:
    warehouse.records[("r1", "compared")] = (True, {})
    result = _run(warehouse, "switch")
    assert result["versions"] == {"LOINC": "v2"}
    for table in TABLES:
        assert warehouse.tables[("vocab", table)]["version"] == "v2"
        assert warehouse.tables[("vocab_prev", table)]["version"] == "v1"
        assert ("analyst", "SELECT") in warehouse.tables[("vocab", table)]["grants"]
        assert ("vocab_next", table) not in warehouse.tables
    assert warehouse.records[("r1", "switched")][0] is True


def test_switch_needs_a_loaded_release(warehouse: FakeWarehouse) -> None:
    warehouse.records[("r1", "compared")] = (True, {})
    warehouse.tables[("vocab_next", "concept")]["rows"] = 0
    with pytest.raises(RuntimeError, match="vocab_next has no concept"):
        _run(warehouse, "switch")


def test_rollback_puts_the_previous_release_back(warehouse: FakeWarehouse) -> None:
    warehouse.records[("r1", "compared")] = (True, {})
    _run(warehouse, "switch")
    result = _run(warehouse, "rollback", "r2")
    assert result["versions"] == {"LOINC": "v1"}
    for table in TABLES:
        assert warehouse.tables[("vocab_prev", table)]["version"] == "v2"
        assert ("analyst", "SELECT") in warehouse.tables[("vocab", table)]["grants"]


def test_rollback_needs_a_previous_release(warehouse: FakeWarehouse) -> None:
    with pytest.raises(RuntimeError, match="nothing to roll back"):
        _run(warehouse, "rollback")


def test_cleanup_empties_the_test_schemas(warehouse: FakeWarehouse) -> None:
    result = _run(warehouse, "cleanup")
    assert result["dropped"] == len(TABLES) + 1
    assert not [key for key in warehouse.tables if key[0].endswith("_next")]


def test_main_runs_the_test_build_through_dbt(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_dbt(args: list[str]) -> int:
        seen.append(args)
        return 0

    monkeypatch.setattr(dbt_runner, "main", fake_dbt)
    assert refresh.main(["test-build"]) == 0
    assert seen[0][0] == "build"


class _Connect:
    def __init__(self, warehouse: FakeWarehouse) -> None:
        self.warehouse = warehouse

    def __enter__(self) -> FakeWarehouse:
        return self.warehouse

    def __exit__(self, *exc: object) -> None:
        pass


def _execute_set_role(warehouse: FakeWarehouse) -> FakeWarehouse:
    original = warehouse.execute

    def execute(query: Any, params: Any = None) -> Result:
        if query == "SET LOCAL ROLE engineer":
            return Result([])
        return original(query, params)

    warehouse.execute = execute  # type: ignore[method-assign]
    return warehouse


def test_main_exits_non_zero_when_the_step_fails(
    warehouse: FakeWarehouse, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    warehouse.orphans["maps_to_missing_concept"] = 2
    monkeypatch.setattr(refresh, "warehouse_dsn", lambda: "postgresql://x")
    monkeypatch.setattr(psycopg, "connect", lambda dsn: _Connect(_execute_set_role(warehouse)))
    assert refresh.main(["validate", "--run-id", "r9", "--release", "v2"]) == 1
    assert json.loads(capsys.readouterr().out)["problems"] == ["maps_to_missing_concept: 2 rows"]
    assert warehouse.records[("r9", "validated")][0] is False


def test_statements_are_composed_safely() -> None:
    statement = sql.SQL("ALTER TABLE {} SET SCHEMA {}").format(
        sql.Identifier("vocab", "concept"), sql.Identifier("vocab_prev")
    )
    assert statement.as_string(None) == 'ALTER TABLE "vocab"."concept" SET SCHEMA "vocab_prev"'

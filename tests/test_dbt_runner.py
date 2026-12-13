"""FR-CDM2: dbt runs on the warehouse with the platform's credentials, and the dbt project
parses (no database needed)."""

import json
import os

import psycopg
import pytest
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from hdp_env.dbt_runner import DBT_DIR, dbt_args, dbt_env, main


def test_dbt_env_reads_a_connection_string() -> None:
    env = dbt_env("postgresql://hdp_admin:p%40ss@127.0.0.1:45432/healthcare")
    assert env == {
        "HDP_DBT_HOST": "127.0.0.1",
        "HDP_DBT_PORT": "45432",
        "HDP_DBT_USER": "hdp_admin",
        "HDP_DBT_PASSWORD": "p@ss",
        "HDP_DBT_DBNAME": "healthcare",
    }


def test_dbt_env_defaults_the_port() -> None:
    assert dbt_env("postgresql://u:p@postgres/healthcare")["HDP_DBT_PORT"] == "5432"


@pytest.mark.parametrize("dsn", ["mysql://u:p@h/db", "postgresql:///healthcare"])
def test_dbt_env_refuses_other_strings(dsn: str) -> None:
    with pytest.raises(ValueError, match="postgresql://"):
        dbt_env(dsn)


def test_dbt_args_point_at_the_project() -> None:
    assert dbt_args(["build", "-s", "person"]) == [
        "build",
        "-s",
        "person",
        "--project-dir",
        str(DBT_DIR),
        "--profiles-dir",
        str(DBT_DIR),
    ]
    with pytest.raises(SystemExit):
        dbt_args([])


def test_the_project_parses(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("HDP_DBT_"):
            monkeypatch.delenv(name)
    assert main(["parse", "--quiet"], dsn="postgresql://u:p@localhost:5432/healthcare") == 0
    manifest = json.loads((DBT_DIR / "target" / "manifest.json").read_text())
    models = {node["name"]: node for node in manifest["nodes"].values()}
    assert models["person"]["schema"] == "cdm"
    assert models["person"]["config"]["full_refresh"] is False
    assert models["person_id_map"]["schema"] == "omop_stage"
    assert models["clinical_events"]["schema"] == "omop_stage"
    assert models["unmapped_codes"]["schema"] == "ops"
    assert models["mapping_rate"]["schema"] == "ops"
    tests = {
        node["name"]: node for node in manifest["nodes"].values() if node["resource_type"] == "test"
    }
    assert "dq11" in tests["dq11_mapping_rate"]["tags"]
    for name in (
        "location",
        "care_site",
        "visit_occurrence",
        "observation_period",
        "condition_occurrence",
        "procedure_occurrence",
        "drug_exposure",
        "measurement",
        "observation",
        "death",
        "cdm_source",
        "visit_detail",
        "provider",
        "drug_era",
        "condition_era",
    ):
        assert models[name]["schema"] == "cdm"
        assert models[name]["config"]["materialized"] == "incremental"
    assert models["condition_group_events"]["schema"] == "omop_stage"
    for name in (
        "readmissions_30d",
        "length_of_stay",
        "diabetes_hba1c",
        "ed_trends",
        "ed_top_conditions",
    ):
        assert models[name]["schema"] == "marts"
        assert models[name]["config"]["materialized"] == "table"
        assert not models[name]["config"]["grants"]
    for name in (
        "researcher_readmissions_by_month",
        "researcher_length_of_stay",
        "researcher_diabetes_hba1c",
        "researcher_ed_visits_by_month",
    ):
        assert models[name]["schema"] == "marts"
        assert models[name]["config"]["materialized"] == "view"
        assert models[name]["config"]["grants"] == {"select": ["researcher"]}
    assert {"dq15"} <= set(tests["dq15_researcher_views_suppress_small_cells"]["tags"])


# Integration: needs make cdm-build -----------------------------------------------------------


@pytest.mark.integration
def test_cdm_person_holds_every_dated_person() -> None:
    with psycopg.connect(warehouse_dsn()) as conn:
        row: TupleRow | None = conn.execute(
            "SELECT (SELECT count(*) FROM deid.person"
            " WHERE birth_date IS NOT NULL OR aged_90_plus),"
            " (SELECT count(*) FROM cdm.person),"
            " (SELECT count(*) FROM cdm.person WHERE gender_concept_id = 0),"
            " (SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = 'cdm.person'::regclass)"
        ).fetchone()
    assert row is not None
    persons, cdm_persons, unknown_gender, owner = row
    assert cdm_persons == persons > 0
    assert unknown_gender == 0
    assert owner == "engineer"  # still the DDL's table: dbt filled it, never recreated it


@pytest.mark.integration
def test_cdm_visits_care_sites_and_observation_periods() -> None:
    with psycopg.connect(warehouse_dsn()) as conn:
        row: TupleRow | None = conn.execute(
            "SELECT (SELECT count(*) FROM deid.encounter e JOIN omop_stage.person_id_map m"
            " USING (person_key) JOIN cdm.person p ON p.person_id = m.person_id"
            " WHERE e.start_at IS NOT NULL),"
            " (SELECT count(*) FROM cdm.visit_occurrence)"
            " + (SELECT count(*) FROM cdm.visit_detail),"
            " (SELECT count(DISTINCT person_id) FROM cdm.visit_occurrence),"
            " (SELECT count(*) FROM cdm.observation_period),"
            " (SELECT array_agg(DISTINCT care_site_source_value ORDER BY care_site_source_value)"
            " FROM cdm.care_site)"
        ).fetchone()
    assert row is not None
    encounters, visits, persons_with_visits, periods, sources = row
    assert visits == encounters > 0
    assert periods == persons_with_visits > 0
    assert sources == ["hospital_a", "mimic"]


@pytest.mark.integration
def test_every_routed_record_lands_once_and_mapping_is_reported() -> None:
    with psycopg.connect(warehouse_dsn()) as conn:
        row: TupleRow | None = conn.execute(
            "SELECT (SELECT count(*) FROM omop_stage.clinical_events),"
            " (SELECT count(*) FROM cdm.condition_occurrence) + (SELECT count(*)"
            " FROM cdm.procedure_occurrence) + (SELECT count(*) FROM cdm.drug_exposure)"
            " + (SELECT count(*) FROM cdm.measurement) + (SELECT count(*) FROM cdm.observation),"
            " (SELECT sum(records) FROM ops.mapping_rate),"
            " (SELECT coalesce(sum(records), 0) FROM ops.unmapped_codes),"
            " (SELECT sum(records - mapped) FROM ops.mapping_rate)"
        ).fetchone()
    assert row is not None
    routed, landed, rated, unmapped, not_mapped = row
    assert landed == routed == rated > 0
    assert unmapped == not_mapped

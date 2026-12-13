"""Golden tests (PRD 8.4): hand-written FHIR resources through the real pipeline to known OMOP
rows.

The resources in fhir.json are flattened by the ingest flattener, loaded into the raw zone,
linked to golden persons, de-identified by deid.build with a fixed test key and turned into
the CDM by the dbt project, all in the scratch database healthcare_golden, with the
hand-written vocabulary in vocabulary.json. Each test states one rule of the ETL as the rows it
must produce. Dates are compared after the person's date shift, computed from the same key.

Run through `make test-golden`, which recreates the database and applies the migrations.
"""

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, LiteralString

import psycopg
import pytest
from psycopg.rows import TupleRow

from deid.build import rebuild
from deid.keys import Keys
from hdp_env import dbt_runner, warehouse_dsn
from ingest.flatten import SPECS, flatten_lines
from ingest.raw_load import copy_frame

pytestmark = pytest.mark.golden

HERE = Path(__file__).parent
GOLDEN_DATABASE = "healthcare_golden"
KEY = bytes(range(32))  # a fixed test key, never the platform's
TODAY = date(2026, 12, 1)
RUN = "golden"
HOSPITAL_A = "hospital_a/p1"
MIMIC = "mimic/p2"

Conn = psycopg.Connection[TupleRow]


def golden_dsn() -> str:
    base, _, _ = warehouse_dsn().partition("?")[0].rpartition("/")
    return f"{base}/{GOLDEN_DATABASE}"


@dataclass(frozen=True, slots=True)
class Golden:
    conn: Conn
    keys: Keys

    def shifted(self, golden_id: str, instant: str) -> datetime:
        """A source instant as the CDM holds it: shifted by the person's days, naive UTC."""
        moment = datetime.fromisoformat(instant).astimezone(UTC).replace(tzinfo=None)
        return moment + timedelta(days=self.keys.date_shift(golden_id))

    def person_id(self, golden_id: str) -> int:
        row = self.conn.execute(
            "SELECT person_id FROM cdm.person WHERE person_source_value = %s",
            (self.keys.person_key(golden_id)[:32],),
        ).fetchone()
        assert row is not None, golden_id
        return int(row[0])

    def rows(self, query: LiteralString, *params: Any) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in self.conn.execute(query, params).fetchall()]


def load_vocabulary(conn: Conn) -> None:
    vocabulary = json.loads((HERE / "vocabulary.json").read_text())
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO vocab.vocabulary (vocabulary_id, vocabulary_name, vocabulary_reference,"
            " vocabulary_version, vocabulary_concept_id) VALUES (%s, %s, %s, %s, %s)",
            vocabulary["vocabulary"],
        )
        cur.executemany(
            "INSERT INTO vocab.concept (concept_id, concept_name, domain_id, vocabulary_id,"
            " concept_class_id, standard_concept, concept_code, valid_start_date,"
            " valid_end_date) VALUES (%s, %s, %s, %s, %s, %s, %s, '1970-01-01', '2099-12-31')",
            vocabulary["concept"],
        )
        cur.executemany(
            "INSERT INTO vocab.concept_relationship (concept_id_1, concept_id_2, relationship_id,"
            " valid_start_date, valid_end_date) VALUES (%s, %s, %s, '1970-01-01', '2099-12-31')",
            vocabulary["concept_relationship"],
        )
        cur.executemany(
            "INSERT INTO vocab.concept_ancestor (ancestor_concept_id, descendant_concept_id,"
            " min_levels_of_separation, max_levels_of_separation) VALUES (%s, %s, %s, %s)",
            vocabulary["concept_ancestor"],
        )


def load_fhir(conn: Conn) -> list[str]:
    """Flatten and load every resource; returns the golden ids, one per patient."""
    golden_ids = []
    for source, resources in json.loads((HERE / "fhir.json").read_text()).items():
        for resource_type, items in resources.items():
            spec = SPECS[resource_type]
            frame = flatten_lines(spec, [json.dumps(item) for item in items], source, RUN)
            copy_frame(conn, spec, frame)
            if resource_type == "Patient":
                golden_ids += [f"{source}/{item['id']}" for item in items]
    return golden_ids


def link_persons(conn: Conn, golden_ids: list[str]) -> None:
    """Each patient is its own golden person (matching is tested in tests/mpi)."""
    conn.execute(
        "INSERT INTO mpi.match_run (run_id, auto_threshold, review_threshold, counts, model)"
        " VALUES (%s, 0.9, 0.5, '{}', '{}')",
        (RUN,),
    )
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO mpi.golden_person (golden_id, run_id) VALUES (%s, %s)",
            [(golden_id, RUN) for golden_id in golden_ids],
        )
        cur.executemany(
            "INSERT INTO mpi.person_links (source, source_id, golden_id, decided_by, run_id)"
            " VALUES (%s, %s, %s, 'anchor', %s)",
            [(*golden_id.split("/", 1), golden_id, RUN) for golden_id in golden_ids],
        )


@pytest.fixture(scope="module")
def golden() -> Iterator[Golden]:
    dsn = golden_dsn()
    keys = Keys(KEY)
    with psycopg.connect(dsn) as conn:
        conn.execute("SET TimeZone = 'UTC'")
        load_vocabulary(conn)
        link_persons(conn, load_fhir(conn))
        result = rebuild(conn, keys, TODAY)
        assert result["balanced"], result
        conn.commit()
    saved = dict(os.environ)
    try:
        assert dbt_runner.main(["build", "--full-refresh", "--exclude", "tag:dq11"], dsn=dsn) == 0
    finally:
        os.environ.clear()
        os.environ.update(saved)
    with psycopg.connect(dsn) as conn:
        conn.execute("SET TimeZone = 'UTC'")
        yield Golden(conn, keys)


def test_persons_are_generalised_and_coded(golden: Golden) -> None:
    rows = golden.rows(
        "SELECT person_source_value, gender_concept_id, race_concept_id, ethnicity_concept_id,"
        " year_of_birth FROM cdm.person ORDER BY person_id"
    )
    expected = {
        golden.keys.person_key(HOSPITAL_A)[:32]: (
            8532,
            8527,
            38003564,
            (date(1960, 3, 15) + timedelta(days=golden.keys.date_shift(HOSPITAL_A))).year,
        ),
        golden.keys.person_key(MIMIC)[:32]: (
            8507,
            0,
            0,
            (date(2100, 5, 1) + timedelta(days=golden.keys.date_shift(MIMIC))).year,
        ),
    }
    assert {row[0]: row[1:] for row in rows} == expected


def test_an_observation_coded_to_a_condition_lands_in_condition_occurrence(
    golden: Golden,
) -> None:
    person = golden.person_id(HOSPITAL_A)
    assert golden.rows(
        "SELECT condition_concept_id, condition_source_concept_id, condition_start_datetime"
        " FROM cdm.condition_occurrence WHERE person_id = %s AND condition_source_value = %s",
        person,
        "38341003",
    ) == [(316866, 316866, golden.shifted(HOSPITAL_A, "2020-01-10T09:40:00Z"))]
    assert (
        golden.rows("SELECT 1 FROM cdm.observation WHERE observation_source_value = %s", "38341003")
        == []
    )


def test_source_codes_map_to_every_standard_concept(golden: Golden) -> None:
    rows = golden.rows(
        "SELECT person_id, condition_source_value, condition_source_concept_id,"
        " condition_concept_id FROM cdm.condition_occurrence"
        " WHERE condition_source_value <> '38341003'"
    )
    hospital_a, mimic = golden.person_id(HOSPITAL_A), golden.person_id(MIMIC)
    assert sorted(rows) == sorted(
        [
            (hospital_a, "44054006", 201826, 201826),
            (hospital_a, "E11.65", 2000000002, 201826),
            (hospital_a, "E11.65", 2000000002, 2000000102),
            (mimic, "E119", 2000000001, 201826),
        ]
    )


def test_measurements_keep_values_and_units(golden: Golden) -> None:
    rows = golden.rows(
        "SELECT person_id, measurement_source_value, measurement_concept_id, value_as_number,"
        " unit_concept_id, unit_source_value, measurement_datetime FROM cdm.measurement"
    )
    hospital_a, mimic = golden.person_id(HOSPITAL_A), golden.person_id(MIMIC)
    assert sorted(rows) == sorted(
        [
            (
                hospital_a,
                "4548-4",
                3004410,
                Decimal("6.1"),
                8554,
                "%",
                golden.shifted(HOSPITAL_A, "2020-01-10T09:45:00Z"),
            ),
            (
                hospital_a,
                "99999-9",
                0,
                Decimal(5),
                None,
                None,
                golden.shifted(HOSPITAL_A, "2020-01-10T09:50:00Z"),
            ),
            (
                mimic,
                "220045",
                3027018,
                Decimal(88),
                8541,
                "bpm",
                golden.shifted(MIMIC, "2150-02-02T06:00:00Z"),
            ),
        ]
    )


def test_unmapped_records_stay_in_their_table_and_are_reported(golden: Golden) -> None:
    assert golden.rows(
        "SELECT observation_concept_id, value_as_string FROM cdm.observation"
        " WHERE observation_source_value = 'SMOKE'"
    ) == [(0, "Never smoker")]
    assert golden.rows(
        "SELECT procedure_concept_id, procedure_datetime FROM cdm.procedure_occurrence"
        " WHERE procedure_source_value = 'D1110'"
    ) == [(0, golden.shifted(HOSPITAL_A, "2020-01-10T09:20:00Z"))]
    assert sorted(golden.rows("SELECT code, reason FROM ops.unmapped_codes")) == [
        ("99999-9", "code not in the vocabulary"),
        ("D1110", "licence-restricted vocabulary (ADR-009)"),
        ("SMOKE", "no vocabulary for the code system"),
    ]


def test_drugs_and_their_eras(golden: Golden) -> None:
    person = golden.person_id(HOSPITAL_A)
    assert sorted(
        golden.rows(
            "SELECT drug_source_value, drug_concept_id, drug_exposure_start_date"
            " FROM cdm.drug_exposure WHERE person_id = %s",
            person,
        )
    ) == sorted(
        [
            ("860975", 2000000201, golden.shifted(HOSPITAL_A, "2020-01-10T09:58:00Z").date()),
            ("860975", 2000000201, golden.shifted(HOSPITAL_A, "2020-01-25T12:00:00Z").date()),
            ("860975", 2000000201, golden.shifted(HOSPITAL_A, "2020-04-01T12:00:00Z").date()),
            ("140", 2000000301, golden.shifted(HOSPITAL_A, "2020-01-10T09:59:00Z").date()),
        ]
    )
    january = golden.shifted(HOSPITAL_A, "2020-01-10T09:58:00Z").date()
    april = golden.shifted(HOSPITAL_A, "2020-04-01T12:00:00Z").date()
    assert golden.rows(
        "SELECT drug_concept_id, drug_era_start_date, drug_era_end_date, drug_exposure_count,"
        " gap_days FROM cdm.drug_era WHERE person_id = %s ORDER BY drug_era_start_date",
        person,
    ) == [
        (1503297, january, january + timedelta(days=15), 2, 14),
        (1503297, april, april, 1, 0),
    ]


def test_a_synthea_encounter_is_a_visit_with_its_provider(golden: Golden) -> None:
    assert golden.rows(
        "SELECT v.visit_concept_id, v.visit_start_datetime, v.visit_end_datetime,"
        " c.care_site_source_value, v.provider_id IS NOT NULL"
        " FROM cdm.visit_occurrence v JOIN cdm.care_site c USING (care_site_id)"
        " WHERE v.person_id = %s",
        golden.person_id(HOSPITAL_A),
    ) == [
        (
            9202,
            golden.shifted(HOSPITAL_A, "2020-01-10T09:00:00Z"),
            golden.shifted(HOSPITAL_A, "2020-01-10T10:00:00Z"),
            "hospital_a",
            True,
        )
    ]
    assert golden.rows("SELECT count(*) FROM cdm.provider") == [(1,)]


def test_ed_and_icu_stays_are_details_of_their_admission(golden: Golden) -> None:
    person = golden.person_id(MIMIC)
    visits = golden.rows(
        "SELECT visit_occurrence_id, visit_concept_id, visit_start_datetime, visit_end_datetime"
        " FROM cdm.visit_occurrence WHERE person_id = %s",
        person,
    )
    assert [visit[1:] for visit in visits] == [
        (
            262,
            golden.shifted(MIMIC, "2150-02-01T08:00:00Z"),
            golden.shifted(MIMIC, "2150-02-06T10:00:00Z"),
        )
    ]
    visit = visits[0][0]
    details = golden.rows(
        "SELECT visit_detail_id, visit_detail_concept_id, visit_detail_start_datetime,"
        " visit_occurrence_id FROM cdm.visit_detail WHERE person_id = %s"
        " ORDER BY visit_detail_start_datetime",
        person,
    )
    assert [detail[1:] for detail in details] == [
        (9203, golden.shifted(MIMIC, "2150-02-01T08:00:00Z"), visit),
        (32037, golden.shifted(MIMIC, "2150-02-02T00:00:00Z"), visit),
    ]
    icu = details[1][0]
    assert golden.rows(
        "SELECT visit_occurrence_id, visit_detail_id FROM cdm.measurement"
        " WHERE measurement_source_value = '220045'"
    ) == [(visit, icu)]


def test_the_marts_and_their_suppressed_researcher_views(golden: Golden) -> None:
    hospital_a, mimic = golden.person_id(HOSPITAL_A), golden.person_id(MIMIC)
    # Both have type 2 diabetes, a descendant of the cohort's concept; only Hospital A's
    # patient has an HbA1c (6.1 %, in control).
    assert sorted(
        golden.rows("SELECT person_id, last_hba1c_percent, in_control FROM marts.diabetes_hba1c")
    ) == sorted([(hospital_a, Decimal("6.1"), True), (mimic, None, None)])
    # MIMIC's admission is the only inpatient stay: an index stay with no readmission, and
    # its ICU stay is counted apart; both fall in the diabetes group.
    assert golden.rows("SELECT person_id, readmitted_30d FROM marts.readmissions_30d") == [
        (mimic, False)
    ]
    assert sorted(golden.rows("SELECT unit, condition_group, stays FROM marts.length_of_stay")) == [
        ("icu", "diabetes", 1),
        ("inpatient", "diabetes", 1),
    ]
    # Two people: every count is under 11, so the researcher sees rows but no figure.
    assert golden.rows(
        "SELECT count(*) > 0, count(cohort), count(tested), count(share_in_control)"
        " FROM marts.researcher_diabetes_hba1c"
    ) == [(True, 0, 0, 0)]

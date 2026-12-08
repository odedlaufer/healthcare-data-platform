"""FR-ING3, FR-ING4: a landed run is read only when complete and every file matches its manifest;
every exported line lands in its raw table or in quarantine, and accounting balances."""

import gzip
import hashlib
import io
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from ingest import raw_load
from ingest.flatten import SPECS, other_spec
from ingest.raw_load import (
    LoadSummary,
    flatten_file,
    iter_lines,
    latest_run,
    load_manifest,
    load_run,
    read_lines,
    read_manifest,
    release_manifest,
    release_type,
)

SOURCE = "hospital_a"
RUN = "20261201T074301Z"
PATIENTS = [
    {"resourceType": "Patient", "id": "p-1", "gender": "female", "birthDate": "1970-03-04"},
    {"resourceType": "Patient", "id": "p-2", "gender": "male", "birthDate": "1980-01-02"},
]
ENCOUNTERS = [
    {
        "resourceType": "Encounter",
        "id": "e-1",
        "subject": {"reference": "Patient/p-1"},
        "period": {"start": "2019-05-02T10:00:00+00:00"},
    }
]


class FakeS3:
    """The landing bucket: put, get and list (with a delimiter and paging)."""

    def __init__(self, page_size: int = 1000) -> None:
        self.objects: dict[str, bytes] = {}
        self.metadata: dict[str, dict[str, str]] = {}
        self.page_size = page_size

    def put(self, key: str, body: bytes, metadata: dict[str, str] | None = None) -> None:
        self.objects[key] = body
        self.metadata[key] = metadata or {}

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803 - boto3 names
        return {"Metadata": self.metadata[Key]}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803 - boto3 names
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
        prefix = kwargs["Prefix"]
        keys = sorted(key for key in self.objects if key.startswith(prefix))
        delimiter = kwargs.get("Delimiter")
        if delimiter:
            rests = (key[len(prefix) :] for key in keys)
            entries = sorted(
                {
                    prefix + rest.split(delimiter, 1)[0] + delimiter
                    for rest in rests
                    if delimiter in rest
                }
            )
        else:
            entries = keys
        start = int(kwargs.get("ContinuationToken", 0))
        page = entries[start : start + self.page_size]
        result: dict[str, Any] = {"IsTruncated": start + self.page_size < len(entries)}
        if result["IsTruncated"]:
            result["NextContinuationToken"] = str(start + self.page_size)
        if delimiter:
            result["CommonPrefixes"] = [{"Prefix": entry} for entry in page]
        else:
            result["Contents"] = [{"Key": entry} for entry in page]
        return result


def _bucket(page_size: int = 1000) -> Any:
    """A fake landing bucket, typed loosely so it stands in for the boto3 client."""
    return FakeS3(page_size)


def _ndjson(resources: list[dict[str, Any]]) -> bytes:
    return "".join(json.dumps(r) + "\n" for r in resources).encode()


def land_run(
    s3: Any,
    run: str = RUN,
    files: dict[str, list[dict[str, Any]]] | None = None,
    complete: bool = True,
    since: str | None = None,
    source: str = SOURCE,
) -> dict[str, Any]:
    """Land a run the way ingest.bulk_export does; returns its manifest."""
    files = files if files is not None else {"Patient": PATIENTS, "Encounter": ENCOUNTERS}
    prefix = f"{source}/bulk/{run}/"
    outputs = []
    for resource_type, resources in files.items():
        data = gzip.compress(_ndjson(resources), mtime=0)
        key = f"{prefix}{resource_type}/00001.ndjson.gz"
        s3.put(key, data)
        outputs.append(
            {
                "type": resource_type,
                "key": key,
                "lines": len(resources),
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
            }
        )
    manifest = {"source": source, "since": since, "outputs": outputs}
    s3.put(f"{prefix}manifest.json", json.dumps(manifest).encode())
    if complete:
        s3.put(f"{prefix}_SUCCESS", b"")
    return manifest


def test_latest_run_skips_incomplete_runs() -> None:
    s3 = _bucket(page_size=1)
    land_run(s3, "20261130T000000Z")
    land_run(s3, "20261201T000000Z")
    land_run(s3, "20261202T000000Z", complete=False)
    assert latest_run(s3, SOURCE) == "20261201T000000Z"


def test_latest_run_skips_incremental_runs() -> None:
    s3 = _bucket()
    land_run(s3, "20261201T000000Z")
    land_run(s3, "20261201T080000Z", files={}, since="2026-12-01T00:00:00Z")
    assert latest_run(s3, SOURCE) == "20261201T000000Z"


def test_latest_run_without_a_complete_run_fails() -> None:
    s3 = _bucket()
    land_run(s3, complete=False)
    with pytest.raises(FileNotFoundError):
        latest_run(s3, SOURCE)


def test_read_manifest_refuses_incomplete_runs() -> None:
    s3 = _bucket()
    land_run(s3, complete=False)
    with pytest.raises(FileNotFoundError, match="_SUCCESS"):
        read_manifest(s3, SOURCE, RUN)


def test_read_manifest_refuses_incremental_runs() -> None:
    s3 = _bucket()
    land_run(s3, since="2026-11-30T00:00:00Z")
    with pytest.raises(ValueError, match="FR-ING5"):
        read_manifest(s3, SOURCE, RUN)


def test_read_manifest_accepts_types_without_a_flattener() -> None:
    s3 = _bucket()
    land_run(s3, files={"Specimen": [{"resourceType": "Specimen", "id": "s-1"}]})
    assert [o["type"] for o in read_manifest(s3, SOURCE, RUN)["outputs"]] == ["Specimen"]


@pytest.mark.parametrize(
    ("name", "resource_type"),
    [
        ("MimicPatient.ndjson.gz", "Patient"),
        ("MimicEncounterICU.ndjson.gz", "Encounter"),
        ("MimicObservationLabevents.ndjson.gz", "Observation"),
        ("MimicMedication.ndjson.gz", "Medication"),
        ("MimicMedicationMix.ndjson.gz", "Medication"),
        ("MimicMedicationRequest.ndjson.gz", "MedicationRequest"),
        ("MimicMedicationAdministrationICU.ndjson.gz", "MedicationAdministration"),
        ("MimicMedicationStatementED.ndjson.gz", "MedicationStatement"),
        ("MimicProcedureED.ndjson.gz", "Procedure"),
        ("MimicSpecimen.ndjson.gz", "Specimen"),
    ],
)
def test_release_type(name: str, resource_type: str) -> None:
    assert release_type(name) == resource_type


@pytest.mark.parametrize("name", ["Patient.ndjson.gz", "MimicFoo.ndjson.gz", "MimicPatient.csv"])
def test_release_type_refuses_other_names(name: str) -> None:
    with pytest.raises(ValueError, match="no resource type"):
        release_type(name)


def land_release(s3: Any, files: dict[str, list[dict[str, Any]]], release: str = "2.1.0") -> None:
    """Land files the way sources.mimic does: as published, SHA-256 in the metadata."""
    for name, resources in files.items():
        data = gzip.compress(_ndjson(resources), mtime=0)
        key = f"mimic_iv_demo/v{release}/{name}"
        s3.put(key, data, {"sha256": hashlib.sha256(data).hexdigest()})


def test_release_manifest_lists_the_landed_files() -> None:
    s3 = _bucket()
    land_release(
        s3,
        {
            "MimicPatient.ndjson.gz": PATIENTS,
            "MimicSpecimen.ndjson.gz": [{"resourceType": "Specimen", "id": "s-1"}],
        },
    )
    s3.put("mimic_iv_demo/v2.1.0/README.txt", b"not data")
    manifest = release_manifest(s3, "2.1.0")
    assert manifest["since"] is None
    assert [(o["type"], o["lines"]) for o in manifest["outputs"]] == [
        ("Patient", None),
        ("Specimen", None),
    ]
    assert read_lines(s3, manifest["outputs"][0]) == [json.dumps(p) for p in PATIENTS]


def test_release_manifest_needs_landed_checksums() -> None:
    s3 = _bucket()
    s3.put("mimic_iv_demo/v2.1.0/MimicPatient.ndjson.gz", b"x")
    with pytest.raises(ValueError, match="sha256"):
        release_manifest(s3, "2.1.0")
    with pytest.raises(FileNotFoundError, match="make mimic"):
        release_manifest(_bucket(), "2.1.0")


def test_flatten_file_numbers_lines_from_the_batch_start() -> None:
    _, rejected = flatten_file(SPECS["Patient"], ["{bad"], SOURCE, RUN, "k", set(), 50_001)
    assert rejected[0].line_number == 50_001


def test_iter_lines_streams_and_checks_the_count_at_the_end() -> None:
    s3 = _bucket()
    output = land_run(s3)["outputs"][0]
    lines = iter_lines(s3, output)
    assert json.loads(next(lines))["id"] == "p-1"  # read before the whole file is
    assert len(list(lines)) == 1
    with pytest.raises(ValueError, match="2 lines, manifest says 3"):
        list(iter_lines(s3, {**output, "lines": 3}))


def test_load_manifest_flattens_large_files_in_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each batch is copied before the next is read; lines keep their file position."""
    monkeypatch.setattr(raw_load, "BATCH_LINES", 2)
    lines = [json.dumps({"resourceType": "Patient", "id": f"p-{n}"}) for n in range(5)]
    lines[3] = "{bad"
    monkeypatch.setattr(raw_load, "iter_lines", lambda s3, output: iter(lines))
    copied: list[int] = []
    rejected_lines: list[int] = []
    monkeypatch.setattr(
        raw_load, "copy_frame", lambda conn, spec, frame: copied.append(frame.height)
    )
    monkeypatch.setattr(
        raw_load,
        "copy_rejected",
        lambda conn, source, run, items: rejected_lines.extend(i.line_number for i in items),
    )

    class StopAfterCopyError(Exception):
        pass

    def stop(*args: Any) -> None:
        raise StopAfterCopyError

    monkeypatch.setattr(raw_load, "apply_rules", stop)

    class FakeConn:
        def execute(self, *args: Any) -> None:
            return None

    manifest = {"outputs": [{"type": "Patient", "key": "k", "lines": None}]}
    no_bucket: Any = None
    with pytest.raises(StopAfterCopyError):
        load_manifest(FakeConn(), no_bucket, SOURCE, RUN, manifest, ("Patient",))  # type: ignore[arg-type]
    assert copied == [2, 1, 1]
    assert rejected_lines == [4]


def test_flatten_file_keeps_other_types_whole() -> None:
    lines = [
        json.dumps(
            {"resourceType": "Specimen", "id": "s-1", "subject": {"reference": "Patient/p-1"}}
        ),
        json.dumps({"resourceType": "Specimen", "id": "s-2", "subject": {"reference": "Group/g"}}),
    ]
    frame, rejected = flatten_file(other_spec("Specimen"), lines, SOURCE, RUN, "k", set())
    assert rejected == []
    assert frame.select("resource_type", "resource_id", "patient_id").rows() == [
        ("Specimen", "s-1", "p-1"),
        ("Specimen", "s-2", None),
    ]


def test_read_lines_checks_the_checksum() -> None:
    s3 = _bucket()
    output = land_run(s3)["outputs"][0]
    s3.put(output["key"], gzip.compress(_ndjson(PATIENTS[:1]), mtime=0))
    with pytest.raises(ValueError, match="SHA-256"):
        read_lines(s3, output)


def test_read_lines_checks_the_line_count() -> None:
    s3 = _bucket()
    output = land_run(s3)["outputs"][0]
    data = gzip.compress(_ndjson([*PATIENTS, PATIENTS[0]]), mtime=0)
    s3.put(output["key"], data)
    with pytest.raises(ValueError, match="3 lines, manifest says 2"):
        read_lines(s3, {**output, "sha256": hashlib.sha256(data).hexdigest()})


def test_read_lines_counts_a_last_line_without_a_newline() -> None:
    s3 = _bucket()
    output = land_run(s3)["outputs"][0]
    data = gzip.compress(_ndjson(PATIENTS).rstrip(b"\n"), mtime=0)
    s3.put(output["key"], data)
    lines = read_lines(s3, {**output, "sha256": hashlib.sha256(data).hexdigest()})
    assert [json.loads(line)["id"] for line in lines] == ["p-1", "p-2"]


def _flatten_file(lines: list[str], seen: set[str] | None = None) -> tuple[Any, list[Any]]:
    return flatten_file(
        SPECS["Patient"], lines, SOURCE, RUN, "k/00001.ndjson.gz", set() if seen is None else seen
    )


def test_flatten_file_types_the_good_lines() -> None:
    frame, rejected = _flatten_file([json.dumps(p) for p in PATIENTS])
    assert rejected == []
    assert frame.height == 2
    assert frame.row(1, named=True)["birth_date"] == date(1980, 1, 2)


def test_flatten_file_rejects_lines_with_their_rule_and_position() -> None:
    lines = [
        json.dumps(PATIENTS[0]),
        "{not json",
        json.dumps({**PATIENTS[1], "birthDate": "1980-02-30"}),
        json.dumps({"resourceType": "Patient", "id": "p-3", "note": "\u0000"}),
    ]
    frame, rejected = _flatten_file(lines)
    assert frame.height == 1
    assert [(r.line_number, r.resource_id, r.rule) for r in rejected] == [
        (2, None, "json"),
        (3, "p-2", "date"),
        (4, "p-3", "json"),
    ]
    assert rejected[0].content == "{not json"
    assert {r.landing_key for r in rejected} == {"k/00001.ndjson.gz"}


def test_flatten_file_keeps_the_first_of_a_repeated_id_across_files() -> None:
    seen: set[str] = set()
    _flatten_file([json.dumps(PATIENTS[0])], seen)
    frame, rejected = _flatten_file([json.dumps(PATIENTS[0]), json.dumps(PATIENTS[1])], seen)
    assert frame["resource_id"].to_list() == ["p-2"]
    assert [(r.resource_id, r.rule, r.line_number) for r in rejected] == [
        ("p-1", "duplicate_id", 1)
    ]


def test_main_prints_the_summary(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    s3 = _bucket()
    land_run(s3)
    monkeypatch.setattr(raw_load, "landing_client", lambda: s3)
    monkeypatch.setattr(raw_load, "warehouse_dsn", lambda: "postgresql://unused")

    class FakeConn:
        def __enter__(self) -> "FakeConn":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(psycopg, "connect", lambda dsn: FakeConn())
    loaded = LoadSummary({"Patient": 2, "Encounter": 1}, {"json": 1})
    monkeypatch.setattr(raw_load, "load_manifest", lambda *args: loaded)
    assert raw_load.main(["--source", SOURCE]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["run"], summary["rows"], summary["quarantined"]) == (RUN, 3, 1)
    assert summary["quarantined_by_rule"] == {"json": 1}


# Integration: the real raw_phi tables (needs: make up) ----------------------------------------

TEST_SOURCE = "test_raw_load"  # never a real source, and every test rolls back


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[TupleRow]]:
    with (
        psycopg.connect(warehouse_dsn()) as connection,
        connection.transaction(force_rollback=True),
    ):
        yield connection


TWO_TYPES = ("Patient", "Encounter")


def _accounting(conn: psycopg.Connection[TupleRow]) -> dict[str, tuple[int, int, int, bool]]:
    rows = conn.execute(
        "SELECT resource_type, exported_lines, raw_rows, quarantined_rows, matched"
        " FROM ops.resource_accounting WHERE source = %s AND run_id = %s",
        (TEST_SOURCE, RUN),
    ).fetchall()
    return {row[0]: tuple(row[1:]) for row in rows}


def _quarantine(conn: psycopg.Connection[TupleRow]) -> list[tuple[str, str | None, str]]:
    return [
        (row[0], row[1], row[2])
        for row in conn.execute(
            "SELECT resource_type, resource_id, rule FROM raw_phi.fhir_quarantine"
            " WHERE source = %s ORDER BY resource_type, resource_id, rule",
            (TEST_SOURCE,),
        ).fetchall()
    ]


@pytest.mark.integration
def test_load_run_replaces_the_source_rows(conn: psycopg.Connection[TupleRow]) -> None:
    s3 = _bucket()
    land_run(s3, source=TEST_SOURCE)
    for _ in range(2):  # a second load of the same run replaces rows instead of adding them
        loaded = load_run(conn, s3, TEST_SOURCE, RUN, TWO_TYPES)
        assert loaded == LoadSummary({"Encounter": 1, "Patient": 2}, {})

    patients = conn.execute(
        "SELECT resource_id, birth_date, gender, resource ->> 'id' FROM raw_phi.fhir_patient"
        " WHERE source = %s ORDER BY resource_id",
        (TEST_SOURCE,),
    ).fetchall()
    assert patients == [
        ("p-1", date(1970, 3, 4), "female", "p-1"),
        ("p-2", date(1980, 1, 2), "male", "p-2"),
    ]
    encounter = conn.execute(
        "SELECT patient_id, start_at, end_at, run_id FROM raw_phi.fhir_encounter WHERE source = %s",
        (TEST_SOURCE,),
    ).fetchone()
    assert encounter == ("p-1", datetime(2019, 5, 2, 10, tzinfo=UTC), None, RUN)
    assert _accounting(conn) == {"Encounter": (1, 1, 0, True), "Patient": (2, 2, 0, True)}


def _patient(pid: str, birth: str, **extra: Any) -> dict[str, Any]:
    return {"resourceType": "Patient", "id": pid, "birthDate": birth, **extra}


def _encounter(eid: str, patient: str | None, start: str, end: str | None = None) -> dict[str, Any]:
    resource: dict[str, Any] = {"resourceType": "Encounter", "id": eid, "period": {"start": start}}
    if patient:
        resource["subject"] = {"reference": f"Patient/{patient}"}
    if end:
        resource["period"]["end"] = end
    return resource


def _condition(cid: str, patient: str, encounter: str, onset: str) -> dict[str, Any]:
    return {
        "resourceType": "Condition",
        "id": cid,
        "subject": {"reference": f"Patient/{patient}"},
        "encounter": {"reference": f"Encounter/{encounter}"},
        "onsetDateTime": onset,
    }


@pytest.mark.integration
def test_load_run_quarantines_by_rule_and_balances(conn: psycopg.Connection[TupleRow]) -> None:
    files = {
        "Patient": [
            _patient("p-1", "1970-03-04"),
            _patient("p-dead", "1980-01-02", deceasedDateTime="1979-06-01T00:00:00Z"),
            _patient("p-1", "1970-03-04"),  # duplicate_id
            _patient("p-bad", "1980-02-30"),  # date
        ],
        "Encounter": [
            _encounter("e-ok", "p-1", "2019-05-02T10:00:00Z", "2019-05-02T11:00:00Z"),
            _encounter("e-none", None, "2019-05-02T10:00:00Z"),  # missing_patient
            _encounter("e-orphan", "p-9", "2019-05-02T10:00:00Z"),  # orphan_patient
            _encounter("e-dead", "p-dead", "2019-05-02T10:00:00Z"),  # orphan: p-dead moved
            _encounter("e-back", "p-1", "2019-05-02T10:00:00Z", "2019-05-01T10:00:00Z"),
            _encounter("e-early", "p-1", "1960-01-01T10:00:00Z"),  # event_before_birth
            _encounter("e-birthday", "p-1", "1970-03-03T23:00:00Z"),  # within a day: kept
        ],
        "Condition": [
            _condition("c-ok", "p-1", "e-ok", "2019-05-02T10:00:00Z"),
            _condition("c-cascade", "p-1", "e-back", "2019-05-02T10:00:00Z"),  # orphan_encounter
        ],
    }
    s3 = _bucket()
    land_run(s3, files=files, source=TEST_SOURCE)
    loaded = load_run(conn, s3, TEST_SOURCE, RUN, tuple(files))

    assert loaded.rows_by_type == {"Condition": 1, "Encounter": 2, "Patient": 1}
    assert loaded.quarantined_by_rule == {
        "date": 1,
        "death_before_birth": 1,
        "duplicate_id": 1,
        "encounter_end_before_start": 1,
        "event_before_birth": 1,
        "missing_patient": 1,
        "orphan_encounter": 1,
        "orphan_patient": 2,
    }
    assert _quarantine(conn) == [
        ("Condition", "c-cascade", "orphan_encounter"),
        ("Encounter", "e-back", "encounter_end_before_start"),
        ("Encounter", "e-dead", "orphan_patient"),
        ("Encounter", "e-early", "event_before_birth"),
        ("Encounter", "e-none", "missing_patient"),
        ("Encounter", "e-orphan", "orphan_patient"),
        ("Patient", "p-1", "duplicate_id"),
        ("Patient", "p-bad", "date"),
        ("Patient", "p-dead", "death_before_birth"),
    ]
    assert _accounting(conn) == {
        "Condition": (2, 1, 1, True),
        "Encounter": (7, 2, 5, True),
        "Patient": (4, 1, 3, True),
    }
    flattening = conn.execute(
        "SELECT landing_key, line_number FROM raw_phi.fhir_quarantine"
        " WHERE source = %s AND rule = 'date'",
        (TEST_SOURCE,),
    ).fetchone()
    assert flattening == (f"{TEST_SOURCE}/bulk/{RUN}/Patient/00001.ndjson.gz", 4)


@pytest.mark.integration
def test_a_release_loads_types_without_typed_columns(conn: psycopg.Connection[TupleRow]) -> None:
    s3 = _bucket()
    specimen = {"resourceType": "Specimen", "id": "s-1", "subject": {"reference": "Patient/p-1"}}
    land_release(
        s3, {"MimicPatient.ndjson.gz": PATIENTS, "MimicSpecimen.ndjson.gz": [specimen]}, "9.9.9"
    )
    manifest = release_manifest(s3, "9.9.9")
    loaded = load_manifest(conn, s3, TEST_SOURCE, "9.9.9", manifest, ("Patient",))
    assert loaded.rows_by_type == {"Patient": 2, "Specimen": 1}
    other = conn.execute(
        "SELECT resource_type, resource_id, patient_id, run_id FROM raw_phi.fhir_other_resource"
        " WHERE source = %s",
        (TEST_SOURCE,),
    ).fetchall()
    assert other == [("Specimen", "s-1", "p-1", "9.9.9")]
    accounting = conn.execute(
        "SELECT resource_type, exported_lines, raw_rows, matched FROM ops.resource_accounting"
        " WHERE source = %s AND run_id = '9.9.9' ORDER BY 1",
        (TEST_SOURCE,),
    ).fetchall()
    assert accounting == [("Patient", 2, 2, True), ("Specimen", 1, 1, True)]


@pytest.mark.integration
def test_load_run_needs_every_expected_type(conn: psycopg.Connection[TupleRow]) -> None:
    s3 = _bucket()
    land_run(s3, files={"Patient": PATIENTS}, source=TEST_SOURCE)
    with pytest.raises(RuntimeError, match="DQ-01: the export lists no Encounter"):
        load_run(conn, s3, TEST_SOURCE, RUN, TWO_TYPES)


@pytest.mark.integration
@pytest.mark.parametrize(("role", "allowed"), [("steward", True), ("analyst", False)])
def test_raw_tables_are_steward_only(
    conn: psycopg.Connection[TupleRow], role: str, allowed: bool
) -> None:
    tables = [spec.table for spec in SPECS.values()]
    for table in [*tables, "raw_phi.fhir_quarantine", "raw_phi.fhir_other_resource"]:
        row = conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, table)).fetchone()
        assert row == (allowed,), table

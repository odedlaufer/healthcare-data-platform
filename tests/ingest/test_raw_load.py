"""FR-ING3: a landed run is read only when complete and only if every file matches its manifest."""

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
from ingest.flatten import SPECS, RejectedResourceError
from ingest.raw_load import flatten_run, latest_run, load_run, read_lines, read_manifest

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
        self.page_size = page_size

    def put(self, key: str, body: bytes) -> None:
        self.objects[key] = body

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


def test_read_manifest_refuses_types_without_a_flattener() -> None:
    s3 = _bucket()
    land_run(s3, files={"Specimen": [{"resourceType": "Specimen", "id": "s-1"}]})
    with pytest.raises(ValueError, match="Specimen"):
        read_manifest(s3, SOURCE, RUN)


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


def test_flatten_run_yields_one_typed_frame_per_file() -> None:
    s3 = _bucket()
    manifest = land_run(s3)
    flattened = list(flatten_run(s3, SOURCE, RUN, manifest))
    assert [(f.spec.resource_type, f.frame.height) for f in flattened] == [
        ("Patient", 2),
        ("Encounter", 1),
    ]
    encounter = flattened[1].frame.row(0, named=True)
    assert (encounter["patient_id"], encounter["run_id"]) == ("p-1", RUN)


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
    monkeypatch.setattr(raw_load, "load_run", lambda conn, s3, source, run: {"Patient": 2})
    assert raw_load.main(["--source", SOURCE]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["run"], summary["rows"]) == (RUN, 2)


# Integration: the real raw_phi tables (needs: make up) ----------------------------------------

TEST_SOURCE = "test_raw_load"  # never a real source, and every test rolls back


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[TupleRow]]:
    with (
        psycopg.connect(warehouse_dsn()) as connection,
        connection.transaction(force_rollback=True),
    ):
        yield connection


@pytest.mark.integration
def test_load_run_replaces_the_source_rows(conn: psycopg.Connection[TupleRow]) -> None:
    s3 = _bucket()
    land_run(s3, source=TEST_SOURCE)
    assert load_run(conn, s3, TEST_SOURCE, RUN) == {"Encounter": 1, "Patient": 2}
    # A second load of the same run replaces rows instead of adding them.
    assert load_run(conn, s3, TEST_SOURCE, RUN) == {"Encounter": 1, "Patient": 2}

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


@pytest.mark.integration
def test_load_run_fails_on_a_resource_it_cannot_flatten(
    conn: psycopg.Connection[TupleRow],
) -> None:
    s3 = _bucket()
    broken = {**PATIENTS[0], "birthDate": "1970-02-30"}
    land_run(s3, files={"Patient": [broken]}, source=TEST_SOURCE)
    with pytest.raises(RejectedResourceError):
        load_run(conn, s3, TEST_SOURCE, RUN)


@pytest.mark.integration
@pytest.mark.parametrize(("role", "allowed"), [("steward", True), ("analyst", False)])
def test_raw_tables_are_steward_only(
    conn: psycopg.Connection[TupleRow], role: str, allowed: bool
) -> None:
    for spec in SPECS.values():
        row = conn.execute(
            "SELECT has_table_privilege(%s, %s, 'SELECT')", (role, spec.table)
        ).fetchone()
        assert row == (allowed,), spec.table

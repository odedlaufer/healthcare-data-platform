"""FR-ING6: Clinic B's extract is landed as a drop, validated row by row and loaded."""

import io
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from ingest import clinic_b
from ingest.clinic_b import (
    COLUMNS,
    InvalidRow,
    count_rows,
    land,
    latest_run,
    load,
    new_run_id,
    parse_us_date,
    read_extract,
    run_date,
    validate_extract,
    validate_row,
)
from sources.clinic_b.io import CLINIC_B_COLUMNS

RUN = "20261208T020000Z"
AS_OF = date(2026, 12, 8)
HEADER = ",".join(COLUMNS)
GOOD = "CB-0001,ANN,SMITH,03/04/1970,F,1 MAIN ST,BOSTON,MASSACHUSETTS,02118,5551112222"
GOOD_2 = "CB-0002,JOHN,DOE,12/31/1980,M,,,,,"


def _fields(line: str) -> list[str]:
    return line.split(",")


def _extract(*lines: str) -> bytes:
    return ("\n".join([HEADER, *lines]) + "\n").encode()


class FakeS3:
    """The landing bucket: put, get and list (with a delimiter)."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.order: list[str] = []

    def put_object(self, Bucket: str, Key: str, Body: bytes, **kwargs: Any) -> None:  # noqa: N803
        self.objects[Key] = Body
        self.order.append(Key)

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
        prefix, delimiter = kwargs["Prefix"], kwargs.get("Delimiter")
        keys = sorted(key for key in self.objects if key.startswith(prefix))
        if not delimiter:
            return {"Contents": [{"Key": key} for key in keys], "IsTruncated": False}
        rests = [key[len(prefix) :] for key in keys]
        found = sorted(
            {prefix + r.split(delimiter)[0] + delimiter for r in rests if delimiter in r}
        )
        return {"CommonPrefixes": [{"Prefix": p} for p in found], "IsTruncated": False}


def _bucket() -> Any:
    return FakeS3()


# The contract ------------------------------------------------------------------------------


def test_the_contract_is_what_the_generator_writes() -> None:
    assert COLUMNS == CLINIC_B_COLUMNS


def test_a_valid_row_keeps_the_clinic_values_and_parses_the_date() -> None:
    values = validate_row(_fields(GOOD), AS_OF)
    assert values == {
        "mrn": "CB-0001",
        "first_name": "ANN",
        "last_name": "SMITH",
        "dob": date(1970, 3, 4),
        "sex": "F",
        "street": "1 MAIN ST",
        "city": "BOSTON",
        "state": "MASSACHUSETTS",
        "zip": "02118",
        "phone": "5551112222",
    }


def test_empty_optional_fields_become_null() -> None:
    values = validate_row(_fields(GOOD_2), AS_OF)
    assert [values[name] for name in ("street", "city", "state", "zip", "phone")] == [None] * 5


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        ("CB-1,ANN,SMITH,03/04/1970,F,,,,", "field_count"),
        (",ANN,SMITH,03/04/1970,F,,,,,", "missing_mrn"),
        ("CB-1,,SMITH,03/04/1970,F,,,,,", "missing_name"),
        ("CB-1,ANN, ,03/04/1970,F,,,,,", "missing_name"),
        ("CB-1,ANN,SMITH,1970-03-04,F,,,,,", "dob"),
        ("CB-1,ANN,SMITH,02/30/1970,F,,,,,", "dob"),
        ("CB-1,ANN,SMITH,13/01/1970,F,,,,,", "dob"),
        ("CB-1,ANN,SMITH,12/09/2026,F,,,,,", "dob_future"),
        ("CB-1,ANN,SMITH,03/04/1970,female,,,,,", "sex"),
        ("CB-1,ANN,SMITH,03/04/1970,F,,,,2118,", "zip"),
        ("CB-1,ANN,SMITH,03/04/1970,F,,,,,555-111-2222", "phone"),
    ],
)
def test_each_rule(line: str, rule: str) -> None:
    with pytest.raises(InvalidRow) as raised:
        validate_row(_fields(line), AS_OF)
    assert raised.value.rule == rule


def test_a_dob_on_the_drop_date_and_zip_plus_four_are_valid() -> None:
    values = validate_row(_fields("CB-1,ANN,SMITH,12/08/2026,U,,,,02118-1234,"), AS_OF)
    assert (values["dob"], values["zip"]) == (AS_OF, "02118-1234")


def test_parse_us_date_is_month_first() -> None:
    assert parse_us_date("01/02/2003") == date(2003, 1, 2)


def test_validate_extract_rejects_with_line_numbers_and_keeps_the_first_mrn() -> None:
    data = _extract(GOOD, "CB-0003,X,Y,99/99/1999,F,,,,,", GOOD_2, GOOD.replace("ANN", "ANNE"))
    valid, rejected = validate_extract(data, AS_OF)
    assert [(line, values["mrn"]) for line, values in valid] == [(2, "CB-0001"), (4, "CB-0002")]
    assert [(r.line_number, r.mrn, r.rule) for r in rejected] == [
        (3, "CB-0003", "dob"),
        (5, "CB-0001", "duplicate_mrn"),
    ]
    assert rejected[0].fields == _fields("CB-0003,X,Y,99/99/1999,F,,,,,")


def test_validate_extract_counts_lines_across_quoted_newlines() -> None:
    data = _extract('CB-1,ANN,SMITH,03/04/1970,F,"1 MAIN ST\nAPT 2",BOSTON,MA,02118,', GOOD_2)
    valid, rejected = validate_extract(data, AS_OF)
    assert rejected == []
    assert [line for line, _ in valid] == [3, 4]  # physical line where each record ends
    assert valid[0][1]["street"] == "1 MAIN ST\nAPT 2"


def test_a_file_without_the_contract_header_is_refused() -> None:
    with pytest.raises(ValueError, match="contract"):
        validate_extract(b"mrn,name\nCB-1,ANN\n", AS_OF)


def test_a_blank_line_is_skipped_and_a_lone_field_is_rejected() -> None:
    _, rejected = validate_extract(_extract(GOOD, "", "CB-9"), AS_OF)
    assert [(r.line_number, r.rule) for r in rejected] == [(4, "field_count")]


# Landing -----------------------------------------------------------------------------------


def test_count_rows_counts_records_not_lines() -> None:
    assert count_rows(_extract(GOOD, GOOD_2)) == 2
    assert count_rows(_extract('CB-1,A,B,03/04/1970,F,"x\ny",,,,')) == 1
    assert count_rows(HEADER.encode()) == 0


def test_land_writes_the_file_then_the_manifest_then_success(tmp_path: Path) -> None:
    extract = tmp_path / "patients.csv"
    extract.write_bytes(_extract(GOOD, GOOD_2))
    s3 = _bucket()
    manifest = land(s3, extract, RUN)
    prefix = f"clinic_b/extract/{RUN}/"
    assert s3.order == [prefix + "patients.csv", prefix + "manifest.json", prefix + "_SUCCESS"]
    assert manifest["files"][0]["rows"] == 2
    assert json.loads(s3.objects[prefix + "manifest.json"]) == manifest
    assert read_extract(s3, RUN) == extract.read_bytes()


def test_land_never_takes_the_truth_file(tmp_path: Path) -> None:
    extract = tmp_path / "patients.csv"
    extract.write_bytes(_extract(GOOD))
    (tmp_path / "truth_patient_links.csv").write_text("clinic_b_mrn,hospital_a_patient_id,noise\n")
    s3 = _bucket()
    land(s3, extract, RUN)
    assert not any("truth" in key for key in s3.objects)


def test_latest_run_skips_incomplete_drops(tmp_path: Path) -> None:
    extract = tmp_path / "patients.csv"
    extract.write_bytes(_extract(GOOD))
    s3 = _bucket()
    land(s3, extract, "20261207T020000Z")
    land(s3, extract, RUN)
    del s3.objects[f"clinic_b/extract/{RUN}/_SUCCESS"]
    assert latest_run(s3) == "20261207T020000Z"
    with pytest.raises(FileNotFoundError):
        read_extract(s3, RUN)


def test_latest_run_without_a_drop_fails() -> None:
    with pytest.raises(FileNotFoundError):
        latest_run(_bucket())


def test_read_extract_checks_the_manifest(tmp_path: Path) -> None:
    extract = tmp_path / "patients.csv"
    extract.write_bytes(_extract(GOOD))
    s3 = _bucket()
    land(s3, extract, RUN)
    s3.objects[f"clinic_b/extract/{RUN}/patients.csv"] = _extract(GOOD, GOOD_2)
    with pytest.raises(ValueError, match="SHA-256"):
        read_extract(s3, RUN)


def test_run_ids() -> None:
    assert new_run_id(datetime(2026, 12, 8, 2, 0, tzinfo=UTC)) == RUN
    assert run_date(RUN) == AS_OF


def test_main_lands_the_extract(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any
) -> None:
    extract = tmp_path / "patients.csv"
    extract.write_bytes(_extract(GOOD))
    s3 = _bucket()
    monkeypatch.setattr(clinic_b, "landing_client", lambda: s3)
    assert clinic_b.main(["land", str(extract)]) == 0
    assert json.loads(capsys.readouterr().out)["files"][0]["rows"] == 1


# Integration: the real raw_phi tables (needs: make up) ---------------------------------------


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[TupleRow]]:
    with (
        psycopg.connect(warehouse_dsn()) as connection,
        connection.transaction(force_rollback=True),
    ):
        yield connection


@pytest.mark.integration
def test_load_replaces_the_rows_and_balances(conn: psycopg.Connection[TupleRow]) -> None:
    data = _extract(GOOD, "CB-0003,X,Y,99/99/1999,F,,,,,", GOOD_2, GOOD)
    for _ in range(2):  # a second load replaces, rather than adds
        summary = load(conn, data, RUN)
    assert (summary.file_rows, summary.loaded) == (4, 2)
    assert summary.quarantined_by_rule == {"dob": 1, "duplicate_mrn": 1}

    rows = conn.execute(
        "SELECT mrn, dob, sex, zip, phone, line_number FROM raw_phi.clinic_b_patient ORDER BY mrn"
    ).fetchall()
    assert rows == [
        ("CB-0001", date(1970, 3, 4), "F", "02118", "5551112222", 2),
        ("CB-0002", date(1980, 12, 31), "M", None, None, 4),
    ]
    quarantined = conn.execute(
        "SELECT line_number, rule, fields ->> 3 FROM raw_phi.clinic_b_quarantine ORDER BY 1"
    ).fetchall()
    assert quarantined == [(3, "dob", "99/99/1999"), (5, "duplicate_mrn", "03/04/1970")]
    accounting = conn.execute(
        "SELECT exported_lines, raw_rows, quarantined_rows, matched FROM ops.resource_accounting"
        " WHERE source = 'clinic_b' AND run_id = %s",
        (RUN,),
    ).fetchone()
    assert accounting == (4, 2, 2, True)


@pytest.mark.integration
@pytest.mark.parametrize(("role", "allowed"), [("steward", True), ("analyst", False)])
def test_clinic_b_tables_are_steward_only(
    conn: psycopg.Connection[TupleRow], role: str, allowed: bool
) -> None:
    for table in ("raw_phi.clinic_b_patient", "raw_phi.clinic_b_quarantine"):
        row = conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, table)).fetchone()
        assert row == (allowed,), table

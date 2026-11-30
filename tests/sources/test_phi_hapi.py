"""FR-SRC4: PHI is planted into a stable sample of notes on the FHIR server, never twice."""

import base64
import csv
import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from sources.phi.__main__ import main
from sources.phi.hapi import (
    TRUTH_COLUMNS,
    PlantedNote,
    document_ids,
    is_sampled,
    plant_note,
    write_truth,
)
from sources.phi.plant import PhiKind, PlantedPhi

BASE_URL = "http://hapi.test/fhir/"
AS_OF = date(2026, 11, 1)
NOTE = "\n2019-05-02\n\n# Chief Complaint\nCough.\n\n# Allergies\nNo Known Allergies.\n"


def _document(document_id: str, text: str = NOTE) -> dict[str, Any]:
    return {
        "resourceType": "DocumentReference",
        "id": document_id,
        "subject": {"reference": "Patient/p-1"},
        "content": [
            {
                "attachment": {
                    "contentType": "text/plain; charset=utf-8",
                    "data": base64.b64encode(text.encode()).decode(),
                }
            }
        ],
    }


class FakeHapi:
    """A FHIR server holding DocumentReferences; records every PUT."""

    def __init__(self, count: int, page_size: int = 7) -> None:
        self.documents = {f"doc-{n:03d}": _document(f"doc-{n:03d}") for n in range(count)}
        self.page_size = page_size
        self.puts: list[str] = []

    def text(self, document_id: str) -> str:
        data = self.documents[document_id]["content"][0]["attachment"]["data"]
        return base64.b64decode(data).decode()

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/fhir/")
        if request.method == "PUT":
            self.documents[path.split("/")[1]] = json.loads(request.content)
            self.puts.append(path)
            return httpx.Response(200, json={})
        if "/" in path:
            return httpx.Response(200, json=self.documents[path.split("/")[1]])
        ids = sorted(self.documents)
        page = int(request.url.params.get("page", "0"))
        chunk = ids[page * self.page_size : (page + 1) * self.page_size]
        links = []
        if (page + 1) * self.page_size < len(ids):
            links.append(
                {"relation": "next", "url": f"{BASE_URL}DocumentReference?page={page + 1}"}
            )
        entries = [{"resource": {"resourceType": "DocumentReference", "id": i}} for i in chunk]
        return httpx.Response(200, json={"entry": entries, "link": links})

    def client(self) -> httpx.Client:
        return httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(self.handler))


def test_lists_every_document_across_pages() -> None:
    hapi = FakeHapi(20)
    with hapi.client() as client:
        assert list(document_ids(client)) == sorted(hapi.documents)


def test_sampling_is_deterministic_and_close_to_the_rate() -> None:
    ids = [f"doc-{n}" for n in range(20_000)]
    sampled = [i for i in ids if is_sampled(i, 7, 0.05)]
    assert sampled == [i for i in ids if is_sampled(i, 7, 0.05)]
    assert abs(len(sampled) / len(ids) - 0.05) < 0.005
    assert sampled != [i for i in ids if is_sampled(i, 8, 0.05)]


def test_plant_note_writes_planted_text_with_exact_offsets() -> None:
    hapi = FakeHapi(1)
    with hapi.client() as client:
        note = plant_note(client, "doc-000", seed=3, as_of=AS_OF)
    assert note.written and note.patient_id == "p-1"
    assert hapi.puts == ["DocumentReference/doc-000"]
    text = hapi.text("doc-000")
    assert all(text[phi.start : phi.end] == phi.value for phi in note.planted)


def test_rerunning_does_not_plant_twice_or_write_again() -> None:
    hapi = FakeHapi(1)
    with hapi.client() as client:
        first = plant_note(client, "doc-000", seed=3, as_of=AS_OF)
        planted_text = hapi.text("doc-000")
        second = plant_note(client, "doc-000", seed=3, as_of=AS_OF)
    assert second.planted == first.planted
    assert not second.written
    assert hapi.text("doc-000") == planted_text
    assert len(hapi.puts) == 1


def test_a_new_seed_replants_from_the_original_text() -> None:
    hapi = FakeHapi(1)
    with hapi.client() as client:
        plant_note(client, "doc-000", seed=3, as_of=AS_OF)
        replanted = plant_note(client, "doc-000", seed=4, as_of=AS_OF)
    text = hapi.text("doc-000")
    assert replanted.written
    assert all(text[phi.start : phi.end] == phi.value for phi in replanted.planted)
    assert text.count("\n") == NOTE.count("\n") + 2


def test_server_errors_are_raised() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    with (
        httpx.Client(base_url=BASE_URL, transport=transport) as client,
        pytest.raises(httpx.HTTPStatusError),
    ):
        plant_note(client, "doc-000", seed=3, as_of=AS_OF)


def test_truth_has_one_row_per_value(tmp_path: Path) -> None:
    notes = [
        PlantedNote("doc-2", "p-2", (PlantedPhi(PhiKind.MRN, "HA-0000042", 5, 15),), True),
        PlantedNote(
            "doc-1",
            "p-1",
            (
                PlantedPhi(PhiKind.NAME, "Wei Chen", 0, 8),
                PlantedPhi(PhiKind.PHONE, "617-555-0101", 20, 32),
            ),
            False,
        ),
    ]
    assert write_truth(tmp_path / "truth.csv", notes) == 3
    with (tmp_path / "truth.csv").open() as handle:
        rows = list(csv.reader(handle))
    assert tuple(rows[0]) == TRUTH_COLUMNS
    assert rows[1:] == [
        ["doc-1", "p-1", "name", "Wei Chen", "0", "8"],
        ["doc-1", "p-1", "phone", "617-555-0101", "20", "32"],
        ["doc-2", "p-2", "mrn", "HA-0000042", "5", "15"],
    ]


def test_main_plants_the_sample_and_writes_the_truth(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    hapi = FakeHapi(60)
    out = tmp_path / "phi" / "truth_injected_phi.csv"
    argv = ["--fhir-url", BASE_URL, "--out", str(out), "--seed", "9", "--as-of", "20261101"]
    argv += ["--sample-rate", "0.25", "--workers", "2"]
    assert main(argv, transport=httpx.MockTransport(hapi.handler)) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["notes"] == 60
    assert 0 < summary["notes_sampled"] == summary["notes_written"] == len(hapi.puts) < 60
    assert summary["planted_values"] == out.read_text().count("\n") - 1

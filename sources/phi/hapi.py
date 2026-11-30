"""Plant PHI into a sample of Hospital A's notes on its FHIR server (FR-SRC4).

A note is sampled when a hash of the seed and its DocumentReference id falls under the sample
rate, so the sample does not depend on listing order or paging. Each sampled note is planted
from its original text with a random generator seeded by the seed and the note id: re-running
strips earlier planted lines, plants again and gets the same result, so it never plants twice
and only writes notes whose text actually changes.
"""

import base64
import csv
import hashlib
import json
import random
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from sources.phi.plant import PlantedPhi, plant_phi, strip_planted

TRUTH_COLUMNS = ("document_id", "patient_id", "kind", "value", "start_offset", "end_offset")


@dataclass(frozen=True, slots=True)
class PlantedNote:
    document_id: str
    patient_id: str
    planted: tuple[PlantedPhi, ...]
    written: bool


def is_sampled(document_id: str, seed: int, rate: float) -> bool:
    """Deterministic, order-independent sampling by hash of seed and id."""
    digest = hashlib.sha256(f"{seed}:{document_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64 < rate


def document_ids(client: httpx.Client, page_size: int = 500) -> Iterator[str]:
    """Every DocumentReference id on the server, following the search ``next`` links."""
    url: str | None = f"DocumentReference?_elements=id&_count={page_size}"
    while url:
        response = client.get(url)
        response.raise_for_status()
        bundle: dict[str, Any] = response.json()
        for entry in bundle.get("entry", []):
            yield str(entry["resource"]["id"])
        url = next(
            (link["url"] for link in bundle.get("link", []) if link.get("relation") == "next"),
            None,
        )


def plant_note(client: httpx.Client, document_id: str, seed: int, as_of: date) -> PlantedNote:
    """Plant PHI into one note's text and write it back if the text changed."""
    response = client.get(f"DocumentReference/{document_id}")
    response.raise_for_status()
    document: dict[str, Any] = response.json()
    attachment = document["content"][0]["attachment"]
    current = base64.b64decode(attachment["data"]).decode("utf-8")

    rng = random.Random(f"{seed}:{document_id}")  # noqa: S311 - simulation, not security
    text, planted = plant_phi(strip_planted(current), rng, as_of)
    written = text != current
    if written:
        attachment["data"] = base64.b64encode(text.encode("utf-8")).decode("ascii")
        body = json.dumps(document, separators=(",", ":"))
        headers = {"Content-Type": "application/fhir+json"}
        client.put(
            f"DocumentReference/{document_id}", content=body, headers=headers
        ).raise_for_status()
    patient_id = str(document.get("subject", {}).get("reference", "")).removeprefix("Patient/")
    return PlantedNote(document_id, patient_id, planted, written)


def write_truth(path: Path, notes: Iterable[PlantedNote]) -> int:
    """One row per planted value; offsets are character positions in the planted note text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(TRUTH_COLUMNS)
        for note in sorted(notes, key=lambda n: n.document_id):
            for phi in note.planted:
                writer.writerow(
                    [note.document_id, note.patient_id, phi.kind, phi.value, phi.start, phi.end]
                )
                count += 1
    return count

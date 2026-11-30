"""Load Synthea FHIR bundles into the Hospital A HAPI FHIR server (FR-SRC2).

The hospital and practitioner files go first: patient bundles refer to their organisations,
locations and practitioners by conditional references (``Practitioner?identifier=...``),
which HAPI resolves at write time. Patient bundles are sent as FHIR transactions with every
POST turned into a PUT on the resource's own Synthea id, so a reload updates resources instead
of duplicating them, and ids stay stable for the ground-truth links built later. Conditional
references with a "null" identifier, a Synthea defect, are made display-only and counted.

Usage:
    uv run python -m sources.fhir_load data/synthea/hospital_a/fhir --limit 200
"""

import argparse
import copy
import json
import sys
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

FHIR_JSON = "application/fhir+json"
SHARED_PREFIXES = ("hospitalInformation", "practitionerInformation")
RETRY_STATUSES = frozenset({502, 503, 504})


@dataclass(frozen=True, slots=True)
class LoadResult:
    file: str
    resources: int
    seconds: float
    error: str | None = None
    repaired_references: int = 0


def shared_files(directory: Path) -> list[Path]:
    """The hospital and practitioner bundles, which must be loaded before any patient."""
    files = [
        path for prefix in SHARED_PREFIXES for path in sorted(directory.glob(f"{prefix}*.json"))
    ]
    if len(files) != len(SHARED_PREFIXES):
        raise FileNotFoundError(f"expected one hospital and one practitioner file in {directory}")
    return files


def patient_files(directory: Path, limit: int | None = None) -> list[Path]:
    """Patient bundles in a stable order; ``limit`` takes the first N."""
    files = sorted(
        path for path in directory.glob("*.json") if not path.name.startswith(SHARED_PREFIXES)
    )
    return files[:limit] if limit is not None else files


def as_idempotent(bundle: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a transaction bundle with each POST turned into a PUT on the resource's
    own id. Entries without a resource id are left as they are."""
    result = copy.deepcopy(bundle)
    for entry in result.get("entry", []):
        resource = entry.get("resource", {})
        request = entry.get("request", {})
        if request.get("method") == "POST" and resource.get("id"):
            entry["request"] = {
                "method": "PUT",
                "url": f"{resource['resourceType']}/{resource['id']}",
            }
    return result


def repair_null_references(bundle: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Synthea occasionally writes a conditional reference whose identifier is the text "null"
    (``Location?identifier=...|null``), which matches nothing, so the server rejects the whole
    bundle. Such a reference becomes display-only, which is valid FHIR and keeps the element.
    Returns a copy of the bundle and the number of references repaired."""
    result = copy.deepcopy(bundle)
    repaired = 0

    def walk(node: Any) -> None:
        nonlocal repaired
        if isinstance(node, dict):
            reference = node.get("reference")
            if isinstance(reference, str) and "?" in reference and reference.endswith("|null"):
                target = reference.split("?", 1)[0]
                node.pop("reference")
                node.setdefault("display", f"Unknown {target.lower()}")
                repaired += 1
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(result)
    return result, repaired


def _diagnostics(response: httpx.Response) -> str:
    try:
        outcome = response.json()
        issues = outcome.get("issue", [])
        details = "; ".join(issue.get("diagnostics", "") for issue in issues)
    except (ValueError, AttributeError):
        details = response.text[:300]
    return f"HTTP {response.status_code}: {details or 'no details'}"


def _entry_errors(response_bundle: dict[str, Any]) -> list[str]:
    errors = []
    for index, entry in enumerate(response_bundle.get("entry", [])):
        status = str(entry.get("response", {}).get("status", ""))
        if not status.startswith("2"):
            errors.append(f"entry {index}: {status or 'no status'}")
    return errors


class FhirLoader:
    """Posts bundles to a FHIR server, retrying only transient failures."""

    def __init__(
        self,
        base_url: str,
        retries: int = 3,
        backoff_seconds: float = 2.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Content-Type": FHIR_JSON, "Accept": FHIR_JSON},
            timeout=httpx.Timeout(600.0, connect=10.0),
            transport=transport,
        )
        self._retries = retries
        self._backoff_seconds = backoff_seconds

    def close(self) -> None:
        self._client.close()

    def post_bundle(self, bundle: dict[str, Any]) -> int:
        """Send one bundle; return the number of resources written. Raises RuntimeError with
        the server's diagnostics when the bundle, or any entry of a batch, fails."""
        body = json.dumps(bundle, separators=(",", ":"))
        for attempt in range(1, self._retries + 1):
            try:
                response = self._client.post("", content=body)
            except httpx.TransportError as error:
                if attempt == self._retries:
                    raise RuntimeError(f"transport error: {error}") from error
            else:
                if response.status_code not in RETRY_STATUSES:
                    break
                if attempt == self._retries:
                    raise RuntimeError(_diagnostics(response))
            time.sleep(self._backoff_seconds * attempt)
        if response.status_code != 200:
            raise RuntimeError(_diagnostics(response))
        response_bundle = response.json()
        errors = _entry_errors(response_bundle)
        if errors:
            raise RuntimeError(f"{len(errors)} failed entries, first: {errors[0]}")
        return len(response_bundle.get("entry", []))

    def load_file(self, path: Path, idempotent: bool) -> LoadResult:
        started = time.monotonic()
        bundle, repaired = repair_null_references(json.loads(path.read_text()))
        if idempotent:
            bundle = as_idempotent(bundle)
        try:
            resources = self.post_bundle(bundle)
        except RuntimeError as error:
            return LoadResult(path.name, 0, time.monotonic() - started, str(error), repaired)
        return LoadResult(path.name, resources, time.monotonic() - started, None, repaired)


def run(
    directory: Path,
    base_url: str,
    limit: int | None = None,
    workers: int = 4,
    transport: httpx.BaseTransport | None = None,
    backoff_seconds: float = 2.0,
) -> list[LoadResult]:
    """Load the shared files, then the patient bundles in parallel. Stops before the patients
    if a shared file fails, because every patient bundle depends on them."""
    loader = FhirLoader(base_url, backoff_seconds=backoff_seconds, transport=transport)
    try:
        results = [loader.load_file(path, idempotent=False) for path in shared_files(directory)]
        if any(result.error for result in results):
            return results
        patients = patient_files(directory, limit)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for done, result in enumerate(
                pool.map(lambda path: loader.load_file(path, idempotent=True), patients), 1
            ):
                results.append(result)
                if done % 100 == 0 or done == len(patients):
                    print(f"patients loaded: {done}/{len(patients)}", file=sys.stderr, flush=True)
        return results
    finally:
        loader.close()


def summarise(results: Iterable[LoadResult], seconds: float) -> dict[str, Any]:
    results = list(results)
    failed = [result for result in results if result.error]
    resources = sum(result.resources for result in results)
    return {
        "files": len(results),
        "failed_files": len(failed),
        "resources": resources,
        "seconds": round(seconds, 1),
        "resources_per_second": round(resources / seconds, 1) if seconds else 0.0,
        "repaired_references": sum(result.repaired_references for result in results),
        "first_errors": [f"{result.file}: {result.error}" for result in failed[:5]],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path, help="directory of Synthea FHIR bundles")
    parser.add_argument("--base-url", default="http://127.0.0.1:48090/fhir")
    parser.add_argument("--limit", type=int, default=None, help="load only the first N patients")
    parser.add_argument("--workers", type=int, default=4, help="parallel patient bundles")
    args = parser.parse_args()

    started = time.monotonic()
    results = run(args.directory, args.base_url, args.limit, args.workers)
    summary = summarise(results, time.monotonic() - started)
    print(json.dumps(summary, indent=2))
    return 1 if summary["failed_files"] else 0


if __name__ == "__main__":
    sys.exit(main())

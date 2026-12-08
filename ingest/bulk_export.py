"""FHIR Bulk Data export from a source server into the landing zone (FR-ING1).

One system-level ``$export`` per run (measured: all 8 resource types of Hospital A export in
under two minutes), optionally incremental with ``_since``. The status endpoint is polled until
the manifest is ready; every output file is then downloaded in parallel, counted line by line
(the exported side of resource accounting, FR-ING4), gzipped and stored as its own object:

    <source>/bulk/<run id>/<Type>/<nnnnn>.ndjson.gz
    <source>/bulk/<run id>/manifest.json   (server manifest plus lines and SHA-256 per file)
    <source>/bulk/<run id>/_SUCCESS        (written last: the run is complete)

The run id is the export's transactionTime, which is also the ``_since`` of the next
incremental run. A server-side error file in the manifest fails the run, because accounting
must be complete.
"""

import argparse
import contextlib
import gzip
import hashlib
import json
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from hdp_env import fhir_url
from ingest.landing import BUCKET, landing_client

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

EXPORT_TYPES = (
    "Patient",
    "Encounter",
    "Condition",
    "Observation",
    "MedicationRequest",
    "Procedure",
    "Immunization",
    "DocumentReference",
)
NDJSON = "application/fhir+ndjson"


@dataclass(frozen=True, slots=True)
class LandedOutput:
    type: str
    url: str
    key: str
    lines: int
    sha256: str
    bytes: int


def kick_off(client: httpx.Client, types: Sequence[str], since: str | None = None) -> str:
    """Start a system-level export; return the status URL to poll."""
    params = {"_type": ",".join(types), "_outputFormat": NDJSON}
    if since:
        params["_since"] = since
    response = client.get(
        "$export",
        params=params,
        headers={"Accept": "application/fhir+json", "Prefer": "respond-async"},
    )
    if response.status_code != 202:
        raise RuntimeError(
            f"export kick-off failed: HTTP {response.status_code} {response.text[:300]}"
        )
    return response.headers["Content-Location"]


def wait_for_manifest(
    client: httpx.Client,
    status_url: str,
    poll_seconds: float = 10.0,
    timeout_seconds: float = 3600.0,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Poll the status URL until the manifest is ready, honouring Retry-After up to a limit."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        response = client.get(status_url, headers={"Accept": "application/json"})
        if response.status_code == 200:
            manifest: dict[str, Any] = response.json()
            return manifest
        if response.status_code != 202:
            raise RuntimeError(f"export failed: HTTP {response.status_code} {response.text[:300]}")
        if time.monotonic() > deadline:
            raise TimeoutError(f"export not ready after {timeout_seconds:.0f} s")
        retry_after = response.headers.get("Retry-After", "")
        wait = float(retry_after) if retry_after.isdigit() else poll_seconds
        sleep(min(wait, poll_seconds * 6))


def run_id(transaction_time: str) -> str:
    """A sortable run id from the export's transactionTime, e.g. 20261201T074301Z."""
    instant = datetime.fromisoformat(transaction_time.replace("Z", "+00:00"))
    return instant.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def land_output(
    client: httpx.Client, s3: "S3Client", output: dict[str, Any], key: str, scratch: Path
) -> LandedOutput:
    """Download one output file, count its lines, gzip it and put it in the landing zone."""
    path = scratch / key.replace("/", "_")
    lines = 0
    last = b"\n"
    with (
        client.stream("GET", output["url"], headers={"Accept": NDJSON}) as response,
        path.open("wb") as raw,
        gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as compressed,
    ):
        response.raise_for_status()
        for chunk in response.iter_bytes():
            if chunk:
                lines += chunk.count(b"\n")
                last = chunk[-1:]
                compressed.write(chunk)
    lines += last != b"\n"
    data = path.read_bytes()
    path.unlink()
    sha256 = hashlib.sha256(data).hexdigest()
    s3.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=data,
        ContentType="application/gzip",
        Metadata={"sha256": sha256, "lines": str(lines), "resource-type": output["type"]},
    )
    return LandedOutput(output["type"], output["url"], key, lines, sha256, len(data))


def export_to_landing(
    client: httpx.Client,
    s3: "S3Client",
    source: str,
    types: Sequence[str] = EXPORT_TYPES,
    since: str | None = None,
    workers: int = 4,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run one export into the landing zone; return the run summary."""
    started = time.monotonic()
    status_url = kick_off(client, types, since)
    manifest = wait_for_manifest(client, status_url, sleep=sleep)
    if manifest.get("error"):
        raise RuntimeError(f"export reported {len(manifest['error'])} error file(s)")

    prefix = f"{source}/bulk/{run_id(manifest['transactionTime'])}/"
    per_type: Counter[str] = Counter()
    keyed = []
    for output in manifest.get("output", []):
        per_type[output["type"]] += 1
        keyed.append((output, f"{prefix}{output['type']}/{per_type[output['type']]:05d}.ndjson.gz"))

    with tempfile.TemporaryDirectory() as scratch, ThreadPoolExecutor(workers) as pool:
        landed = list(
            pool.map(lambda item: land_output(client, s3, item[0], item[1], Path(scratch)), keyed)
        )

    lines = Counter[str]()
    for item in landed:
        lines[item.type] += item.lines
    record = {
        "source": source,
        "transaction_time": manifest["transactionTime"],
        "since": since,
        "request": manifest.get("request"),
        "outputs": [asdict(item) for item in landed],
        "lines_by_type": dict(sorted(lines.items())),
    }
    s3.put_object(
        Bucket=BUCKET,
        Key=f"{prefix}manifest.json",
        Body=json.dumps(record, indent=2).encode(),
        ContentType="application/json",
    )
    s3.put_object(Bucket=BUCKET, Key=f"{prefix}_SUCCESS", Body=b"")
    _delete_job(client, status_url)
    return {
        "prefix": f"s3://{BUCKET}/{prefix}",
        "transaction_time": manifest["transactionTime"],
        "files": len(landed),
        "lines": sum(lines.values()),
        "lines_by_type": record["lines_by_type"],
        "gzip_bytes": sum(item.bytes for item in landed),
        "seconds": round(time.monotonic() - started, 1),
    }


def _delete_job(client: httpx.Client, status_url: str) -> None:
    """Ask the server to remove the finished job's files. HAPI may answer 404 and remove them
    later through its own retention instead, so the answer is not an error."""
    with contextlib.suppress(httpx.HTTPError):
        client.delete(status_url)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fhir-url", default=fhir_url(), help="default: HDP_FHIR_URL")
    parser.add_argument("--source", default="hospital_a", help="landing prefix for this source")
    parser.add_argument("--since", default=None, help="FHIR instant; omit for a full export")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    base_url = args.fhir_url.rstrip("/") + "/"
    timeout = httpx.Timeout(300.0, connect=10.0)
    with httpx.Client(base_url=base_url, timeout=timeout) as client:
        summary = export_to_landing(
            client, landing_client(), args.source, since=args.since, workers=args.workers
        )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

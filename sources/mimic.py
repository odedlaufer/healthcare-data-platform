"""Download the MIMIC-IV Clinical Database Demo on FHIR into the landing zone (FR-SRC5).

The release's SHA256SUMS.txt is checked against a hash pinned in the repo, so a changed release
is refused, and every NDJSON file is checked against it before upload. Files are stored as
published (gzipped NDJSON) under ``mimic_iv_demo/v<release>/`` in the landing bucket, with
their SHA-256 as object metadata; a file already landed with the right hash is skipped.

Data: Bennett et al., MIMIC-IV Clinical Database Demo on FHIR, PhysioNet, ODbL v1.0.
See docs/data-sources.md.

Usage (normally through `make mimic`):
    uv run python -m sources.mimic --release 2.1.0 --sums-sha256 HASH
"""

import argparse
import hashlib
import json
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import boto3
import httpx
from botocore.config import Config
from botocore.exceptions import ClientError

from hdp_env import secret

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

BASE_URL = "https://physionet.org/files/mimic-iv-fhir-demo"
BUCKET = "landing"
_SUMS_LINE = re.compile(r"^([0-9a-f]{64})\s+fhir/([A-Za-z0-9_]+\.ndjson\.gz)$")


@dataclass(frozen=True, slots=True)
class LandedFile:
    name: str
    key: str
    sha256: str
    size: int
    uploaded: bool


def parse_sums(text: str, pinned_sha256: str) -> dict[str, str]:
    """The fhir/ NDJSON files and their SHA-256 from SHA256SUMS.txt, after checking the file
    itself against the pinned hash."""
    actual = hashlib.sha256(text.encode()).hexdigest()
    if actual != pinned_sha256:
        raise ValueError(f"SHA256SUMS.txt changed: expected {pinned_sha256}, got {actual}")
    files = {}
    for line in text.splitlines():
        match = _SUMS_LINE.match(line.strip())
        if match:
            files[match.group(2)] = match.group(1)
    if not files:
        raise ValueError("SHA256SUMS.txt lists no fhir/*.ndjson.gz files")
    return files


def landing_key(release: str, name: str) -> str:
    return f"mimic_iv_demo/v{release}/{name}"


def already_landed(s3: "S3Client", key: str, sha256: str) -> bool:
    try:
        head = s3.head_object(Bucket=BUCKET, Key=key)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
            return False
        raise
    return head.get("Metadata", {}).get("sha256") == sha256


def download(client: httpx.Client, url: str, destination: Path) -> str:
    """Stream ``url`` to ``destination``; return its SHA-256."""
    digest = hashlib.sha256()
    with client.stream("GET", url) as response, destination.open("wb") as handle:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            digest.update(chunk)
            handle.write(chunk)
    return digest.hexdigest()


def land_release(
    client: httpx.Client, s3: "S3Client", release: str, pinned_sha256: str
) -> list[LandedFile]:
    """Download every fhir/ file of the release and put it in the landing bucket."""
    sums_response = client.get(f"{BASE_URL}/{release}/SHA256SUMS.txt")
    sums_response.raise_for_status()
    expected = parse_sums(sums_response.text, pinned_sha256)
    landed = []
    with tempfile.TemporaryDirectory() as scratch:
        for name, sha256 in sorted(expected.items()):
            key = landing_key(release, name)
            if already_landed(s3, key, sha256):
                landed.append(LandedFile(name, key, sha256, 0, uploaded=False))
                continue
            path = Path(scratch) / name
            actual = download(client, f"{BASE_URL}/{release}/fhir/{name}", path)
            if actual != sha256:
                raise ValueError(f"{name}: checksum {actual} does not match {sha256}")
            with path.open("rb") as body:
                s3.put_object(Bucket=BUCKET, Key=key, Body=body, Metadata={"sha256": sha256})
            landed.append(LandedFile(name, key, sha256, path.stat().st_size, uploaded=True))
            path.unlink()
    return landed


def s3_client(endpoint_url: str = "http://127.0.0.1:48333") -> "S3Client":
    """The landing zone, with the pipeline identity from .env (ADR-006)."""
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=secret("S3_ACCESS_KEY"),
        aws_secret_access_key=secret("S3_SECRET_KEY"),
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--release", required=True, help="PhysioNet release, e.g. 2.1.0")
    parser.add_argument("--sums-sha256", required=True, help="pinned SHA-256 of SHA256SUMS.txt")
    args = parser.parse_args(argv)
    with httpx.Client(timeout=httpx.Timeout(300.0, connect=10.0), follow_redirects=True) as client:
        landed = land_release(client, s3_client(), args.release, args.sums_sha256)
    summary = {
        "files": len(landed),
        "uploaded": sum(f.uploaded for f in landed),
        "already_landed": sum(not f.uploaded for f in landed),
        "uploaded_bytes": sum(f.size for f in landed),
        "prefix": f"s3://{BUCKET}/{landing_key(args.release, '')}",
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

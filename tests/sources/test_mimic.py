"""FR-SRC5: the MIMIC-IV demo lands checksum-verified and is never uploaded twice."""

import gzip
import hashlib
from collections.abc import Iterator
from typing import Any

import boto3
import httpx
import pytest
from botocore.stub import ANY, Stubber

from sources.mimic import BASE_URL, already_landed, land_release, landing_key, parse_sums

RELEASE = "2.1.0"
FILES = {
    "MimicPatient.ndjson.gz": gzip.compress(b'{"resourceType":"Patient","id":"1"}\n', mtime=0),
    "MimicEncounter.ndjson.gz": gzip.compress(b'{"resourceType":"Encounter","id":"9"}\n', mtime=0),
}
SUMS = "".join(f"{hashlib.sha256(body).hexdigest()} fhir/{name}\n" for name, body in FILES.items())
SUMS += f"{'0' * 64} README_DEMO.md\n"
PINNED = hashlib.sha256(SUMS.encode()).hexdigest()


def _physionet(files: dict[str, bytes] = FILES, sums: str = SUMS) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        if name == "SHA256SUMS.txt":
            return httpx.Response(200, text=sums)
        return httpx.Response(200, content=files[name])

    return httpx.MockTransport(handler)


@pytest.fixture
def s3() -> Iterator[tuple[Any, Stubber]]:
    client = boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="stub",
        aws_secret_access_key="stub",  # noqa: S106 - stubbed client, never sent anywhere
    )
    with Stubber(client) as stubber:
        yield client, stubber
        stubber.assert_no_pending_responses()


def _missing(stubber: Stubber, name: str) -> None:
    stubber.add_client_error(
        "head_object",
        service_error_code="404",
        http_status_code=404,
        expected_params={"Bucket": "landing", "Key": landing_key(RELEASE, name)},
    )


def _put(stubber: Stubber, name: str) -> None:
    sha = hashlib.sha256(FILES[name]).hexdigest()
    params = {
        "Bucket": "landing",
        "Key": landing_key(RELEASE, name),
        "Body": ANY,
        "Metadata": {"sha256": sha},
    }
    stubber.add_response("put_object", {}, params)


def test_parse_sums_keeps_only_fhir_ndjson_files() -> None:
    assert parse_sums(SUMS, PINNED) == {
        name: hashlib.sha256(body).hexdigest() for name, body in FILES.items()
    }


def test_parse_sums_refuses_a_changed_release() -> None:
    with pytest.raises(ValueError, match=r"SHA256SUMS\.txt changed"):
        parse_sums(SUMS + "extra\n", PINNED)


def test_parse_sums_refuses_an_empty_listing() -> None:
    text = "abc README.md\n"
    with pytest.raises(ValueError, match="lists no fhir"):
        parse_sums(text, hashlib.sha256(text.encode()).hexdigest())


def test_lands_every_file_with_its_checksum(s3: tuple[Any, Stubber]) -> None:
    client, stubber = s3
    for name in sorted(FILES):
        _missing(stubber, name)
        _put(stubber, name)
    with httpx.Client(transport=_physionet()) as http:
        landed = land_release(http, client, RELEASE, PINNED)
    assert [(f.name, f.uploaded) for f in landed] == [
        ("MimicEncounter.ndjson.gz", True),
        ("MimicPatient.ndjson.gz", True),
    ]
    assert [f.key for f in landed][1] == "mimic_iv_demo/v2.1.0/MimicPatient.ndjson.gz"


def test_skips_files_already_landed_with_the_same_hash(s3: tuple[Any, Stubber]) -> None:
    client, stubber = s3
    for name in sorted(FILES):
        sha = hashlib.sha256(FILES[name]).hexdigest()
        params = {"Bucket": "landing", "Key": landing_key(RELEASE, name)}
        stubber.add_response("head_object", {"Metadata": {"sha256": sha}}, params)
    with httpx.Client(transport=_physionet()) as http:
        landed = land_release(http, client, RELEASE, PINNED)
    assert not any(f.uploaded for f in landed)


def test_reuploads_a_file_landed_with_another_hash(s3: tuple[Any, Stubber]) -> None:
    client, stubber = s3
    name = "MimicPatient.ndjson.gz"
    params = {"Bucket": "landing", "Key": landing_key(RELEASE, name)}
    stubber.add_response("head_object", {"Metadata": {"sha256": "old"}}, params)
    assert already_landed(client, landing_key(RELEASE, name), "new") is False


def test_refuses_a_corrupted_download(s3: tuple[Any, Stubber]) -> None:
    client, stubber = s3
    _missing(stubber, "MimicEncounter.ndjson.gz")
    corrupted = {**FILES, "MimicEncounter.ndjson.gz": b"not the published bytes"}
    with (
        httpx.Client(transport=_physionet(corrupted)) as http,
        pytest.raises(ValueError, match="does not match"),
    ):
        land_release(http, client, RELEASE, PINNED)


def test_other_landing_errors_are_raised(s3: tuple[Any, Stubber]) -> None:
    client, stubber = s3
    stubber.add_client_error("head_object", service_error_code="403", http_status_code=403)
    with pytest.raises(Exception, match="403"):
        already_landed(client, "any", "sha")


def test_release_location() -> None:
    assert BASE_URL == "https://physionet.org/files/mimic-iv-fhir-demo"
    assert landing_key("2.1.0", "x.ndjson.gz") == "mimic_iv_demo/v2.1.0/x.ndjson.gz"

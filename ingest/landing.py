"""The landing zone: an S3 bucket on SeaweedFS (ADR-006), written with the pipeline identity."""

from typing import TYPE_CHECKING, Any

import boto3
from botocore.config import Config

from hdp_env import landing_endpoint, secret

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

BUCKET = "landing"


def landing_client(endpoint_url: str | None = None) -> "S3Client":
    """An S3 client for the landing zone (default ``HDP_S3_ENDPOINT``), with the pipeline
    identity from the secrets."""
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url or landing_endpoint(),
        aws_access_key_id=secret("S3_ACCESS_KEY"),
        aws_secret_access_key=secret("S3_SECRET_KEY"),
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )


def list_keys(s3: "S3Client", prefix: str, delimiter: str | None = None) -> list[str]:
    """Object keys (or, with a delimiter, common prefixes) under ``prefix``, every page."""
    found: list[str] = []
    token: str | None = None
    while True:
        args: dict[str, Any] = {"Bucket": BUCKET, "Prefix": prefix}
        if delimiter:
            args["Delimiter"] = delimiter
        if token:
            args["ContinuationToken"] = token
        page = s3.list_objects_v2(**args)
        if delimiter:
            found += [item["Prefix"] for item in page.get("CommonPrefixes", [])]
        else:
            found += [item["Key"] for item in page.get("Contents", [])]
        if not page.get("IsTruncated"):
            return found
        token = page["NextContinuationToken"]

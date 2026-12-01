"""The landing zone: an S3 bucket on SeaweedFS (ADR-006), written with the pipeline identity."""

from typing import TYPE_CHECKING

import boto3
from botocore.config import Config

from hdp_env import secret

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

BUCKET = "landing"


def landing_client(endpoint_url: str = "http://127.0.0.1:48333") -> "S3Client":
    """An S3 client for the landing zone, with the pipeline identity from .env."""
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=secret("S3_ACCESS_KEY"),
        aws_secret_access_key=secret("S3_SECRET_KEY"),
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )

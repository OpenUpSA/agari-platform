"""S3-compatible object storage client.

One thin module instead of the three different MinIO client constructions the
legacy app had. Everything goes through :func:`client`, which caches a boto3
client per endpoint: writes talk to the in-cluster endpoint, while presigned
URLs are generated for the *public* endpoint the browser can reach.

The storage service itself is a deployment choice — set
``OBJECT_STORAGE_ENDPOINT`` and any S3-compatible server works (MinIO, Garage,
SeaweedFS, Ceph RGW, AWS S3), with no code change.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator
from datetime import datetime
from functools import lru_cache
from typing import BinaryIO
from uuid import UUID

import boto3
from botocore.client import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings

from .keys import object_key, object_key_is_valid

logger = logging.getLogger(__name__)

__all__ = [
    "ObjectStorageError",
    "bucket_exists",
    "delete_object",
    "ensure_bucket",
    "get_object_bytes",
    "get_object_to_file",
    "iter_objects",
    "md5_of_file",
    "object_exists",
    "presigned_get_url",
    "put_object",
    "storage_client",
]

#: Default lifetime of a download link. The legacy service agreed on 24 hours.
DEFAULT_PRESIGN_TTL_HOURS = 24


class ObjectStorageError(RuntimeError):
    """Raised when the object store cannot be reached or returns an error."""


def _build_client(endpoint: str):
    return boto3.client(
        "s3",
        endpoint_url=endpoint or None,
        aws_access_key_id=settings.OBJECT_STORAGE_ACCESS_KEY or None,
        aws_secret_access_key=settings.OBJECT_STORAGE_SECRET_KEY or None,
        region_name=settings.OBJECT_STORAGE_REGION,
        use_ssl=settings.OBJECT_STORAGE_USE_SSL,
        config=BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=5,
            read_timeout=30,
        ),
    )


@lru_cache(maxsize=4)
def storage_client(*, public: bool = False):
    """Return a cached S3 client.

    ``public=True`` builds the client against ``OBJECT_STORAGE_PUBLIC_ENDPOINT``
    when it is set, which is what presigned URLs must be signed against: the
    Host header is part of the signature, so a URL signed against an internal
    service name is rejected by the browser.
    """
    endpoint = settings.OBJECT_STORAGE_ENDPOINT
    if public and settings.OBJECT_STORAGE_PUBLIC_ENDPOINT:
        endpoint = settings.OBJECT_STORAGE_PUBLIC_ENDPOINT
    if not endpoint:
        raise ObjectStorageError(
            "OBJECT_STORAGE_ENDPOINT is not configured; cannot reach the object store"
        )
    return _build_client(endpoint)


def _bucket() -> str:
    return settings.OBJECT_STORAGE_BUCKET


def bucket_exists() -> bool:
    try:
        storage_client().head_bucket(Bucket=_bucket())
    except ClientError:
        return False
    except BotoCoreError as exc:
        raise ObjectStorageError(str(exc)) from exc
    return True


def ensure_bucket() -> None:
    """Create the bucket if it is missing (the legacy app did this on connect)."""
    try:
        if not bucket_exists():
            storage_client().create_bucket(Bucket=_bucket())
            logger.info("Created object storage bucket %s", _bucket())
    except (BotoCoreError, ClientError) as exc:  # pragma: no cover - depends on server
        raise ObjectStorageError(str(exc)) from exc


def put_object(key: UUID | str, data: bytes | BinaryIO, *, content_type: str | None = None):
    """Store ``data`` under ``key``."""
    name = object_key(key)
    kwargs = {"Bucket": _bucket(), "Key": name, "Body": data}
    if content_type:
        kwargs["ContentType"] = content_type
    try:
        storage_client().put_object(**kwargs)
    except (BotoCoreError, ClientError) as exc:
        raise ObjectStorageError(f"Failed to upload object {name}: {exc}") from exc
    return name


def get_object_bytes(key: UUID | str) -> bytes:
    name = object_key(key)
    try:
        response = storage_client().get_object(Bucket=_bucket(), Key=name)
        return response["Body"].read()
    except (BotoCoreError, ClientError) as exc:
        raise ObjectStorageError(f"Failed to read object {name}: {exc}") from exc


def get_object_to_file(key: UUID | str, target: BinaryIO) -> None:
    """Stream an object into an open file object (used by the splitting task)."""
    name = object_key(key)
    try:
        storage_client().download_fileobj(_bucket(), name, target)
    except (BotoCoreError, ClientError) as exc:
        raise ObjectStorageError(f"Failed to download object {name}: {exc}") from exc


def iter_objects() -> Iterator[tuple[str, datetime]]:
    """Yield ``(key, last_modified)`` for every object in the bucket."""
    try:
        pages = storage_client().get_paginator("list_objects_v2").paginate(Bucket=_bucket())
        for page in pages:
            for item in page.get("Contents", []):
                yield item["Key"], item["LastModified"]
    except (BotoCoreError, ClientError) as exc:
        raise ObjectStorageError(f"Failed to list the bucket: {exc}") from exc


def delete_object(key: UUID | str) -> None:
    """Delete an object. ``NoSuchKey`` is not an error — the caller wanted it gone."""
    name = object_key(key)
    try:
        storage_client().delete_object(Bucket=_bucket(), Key=name)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in {"NoSuchKey", "404"}:
            logger.debug("Object %s was already absent", name)
            return
        raise ObjectStorageError(f"Failed to delete object {name}: {exc}") from exc
    except BotoCoreError as exc:
        raise ObjectStorageError(f"Failed to delete object {name}: {exc}") from exc


def object_exists(key: UUID | str) -> bool:
    name = object_key(key)
    try:
        storage_client().head_object(Bucket=_bucket(), Key=name)
    except ClientError:
        return False
    except BotoCoreError as exc:  # pragma: no cover - depends on server
        raise ObjectStorageError(str(exc)) from exc
    return True


def presigned_get_url(
    key: UUID | str, *, expires_in_hours: int = DEFAULT_PRESIGN_TTL_HOURS
) -> str | None:
    """Presign a browser-facing download URL.

    Returns ``None`` rather than raising when the store is unreachable: the
    legacy ``/download/isolates`` response included a null URL for objects it
    could not sign, and the frontend tolerates that.
    """
    name = object_key(key)
    if not object_key_is_valid(name):
        logger.warning("Refusing to presign invalid object key %r", name)
        return None
    try:
        client = storage_client(public=True)
        return client.generate_presigned_url(
            "get_object",
            Params={"Bucket": _bucket(), "Key": name},
            ExpiresIn=expires_in_hours * 3600,
        )
    except (BotoCoreError, ClientError, ObjectStorageError) as exc:
        logger.warning("Failed to presign object %s: %s", name, exc)
        return None


def md5_of_file(file_obj: BinaryIO) -> tuple[str, int]:
    """Return ``(hexdigest, size)`` for an uploaded file without keeping it in memory."""
    digest = hashlib.md5()  # noqa: S324 - content fingerprint, matching the legacy column
    size = 0
    for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
        digest.update(chunk)
        size += len(chunk)
    file_obj.seek(0)
    return digest.hexdigest(), size

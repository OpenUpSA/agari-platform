"""Object key layout in the bucket.

The legacy service stored every object under its own UUID — no prefixes, no
date sharding, no per-submission folders. That layout is kept deliberately: an
existing MinIO bucket can be copied into MinIO, Garage, SeaweedFS, Ceph RGW or
plain AWS S3 with ``mc mirror`` / ``aws s3 sync`` and nothing in the database
needs rewriting.
"""

from __future__ import annotations

from uuid import UUID

__all__ = ["object_key", "object_key_is_valid"]


def object_key(object_id: UUID | str | None) -> str:
    """Return the bucket key for an object id."""
    if object_id is None:
        raise ValueError("object_id is required")
    return str(object_id)


def object_key_is_valid(key: str | None) -> bool:
    """Guard for keys that arrive from a client rather than from the database.

    Keys are UUIDs; anything with a path separator, a ``..`` segment or a NUL
    byte is rejected so a crafted key cannot escape the bucket prefix.
    """
    if not key or len(key) > 255:
        return False
    if any(char in key for char in ("/", "\\", "\x00")):
        return False
    if ".." in key:
        return False
    try:
        UUID(key)
    except (TypeError, ValueError):
        return False
    return True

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
    """Guard for keys that arrive from the bucket rather than from the database.

    Only the canonical UUID text :func:`object_key` writes is accepted, which
    also rules out path separators, ``..`` segments and NUL bytes.
    """
    try:
        return str(UUID(key)) == key
    except (TypeError, ValueError, AttributeError):
        return False

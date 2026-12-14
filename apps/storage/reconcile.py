"""Find differences between the object bucket and the database.

The counterpart to :mod:`apps.search.reconcile`, but with one crucial
difference: the search index is *derived* data that can be rebuilt from the
database at will, so that reconcile repairs it in place. The bucket holds the
*primary bytes*, so this module only ever **reports** — it deletes nothing.
Removing orphaned objects is a separate, deliberate step
(``manage.py delete_orphans``).

Drift is named by the side it sits on:

* **MinIO** — an object in the bucket that no database row points at. It
  appears when a process dies between writing the object and saving its row
  (writes go to the bucket first), or when a row is removed but its object is
  not. Harmless (a storage leak), and the only kind that is safe to delete.
* **Postgres** — a row whose ``object_id`` names an object that is not in the
  bucket. This is lost primary data, never something to "repair" by deleting
  the row; it is reported so a human can restore from backup.

The scan holds the set of referenced object ids and the set of bucket keys in
memory, one pass over each. Orphans and missing blobs are both expected to be
rare, so the report keeps the full lists (``delete_orphans`` needs every
orphan, not a sample).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.utils import timezone

from apps.submissions.models import Isolate, SubmissionFile

from . import s3
from .keys import object_key_is_valid

logger = logging.getLogger(__name__)

__all__ = ["StorageReconcileReport", "delete_orphans", "reconcile_storage"]

#: Models that carry an ``object_id`` pointing into the bucket.
_REFERENCING_MODELS = (SubmissionFile, Isolate)


@dataclass
class StorageReconcileReport:
    """What one storage reconcile pass found. Counts and full id lists."""

    checked_objects: int = 0
    checked_rows: int = 0
    #: MinIO side: ``(key, last_modified)`` for objects no row references.
    orphans: list[tuple[str, datetime]] = field(default_factory=list)
    #: Postgres side: object ids that rows reference but the bucket lacks.
    missing: list[str] = field(default_factory=list)

    @property
    def drift(self) -> int:
        return len(self.orphans) + len(self.missing)


def _referenced_object_ids() -> set[str]:
    """Every ``object_id`` any row points at, including soft-deleted rows.

    ``_base_manager`` is used so a soft-deleted isolate still protects its
    object from being called an orphan while its row is only hidden, not gone.
    """
    return {
        str(value)
        for model in _REFERENCING_MODELS
        for value in model._base_manager.exclude(object_id=None).values_list("object_id", flat=True)
    }


def reconcile_storage(*, min_age_hours: int = 24) -> StorageReconcileReport:
    """Compare the bucket with the database. Report only; change nothing.

    Objects younger than ``min_age_hours`` are never called orphans: an upload
    in progress is written to the bucket a moment before its row is saved.

    Raises :class:`apps.storage.s3.ObjectStorageError` when the bucket cannot
    be listed.
    """
    referenced = _referenced_object_ids()
    report = StorageReconcileReport(checked_rows=len(referenced))
    cutoff = timezone.now() - timedelta(hours=min_age_hours)

    present: set[str] = set()
    for key, modified in s3.iter_objects():
        report.checked_objects += 1
        present.add(key)
        if key not in referenced and modified < cutoff:
            report.orphans.append((key, modified))

    report.missing = sorted(referenced - present)
    return report


def delete_orphans(
    *, min_age_hours: int = 24, dry_run: bool = False
) -> tuple[list[str], list[str], StorageReconcileReport]:
    """Delete the bucket's orphaned objects. The one destructive entry point.

    Only keys in the canonical object-id layout are deleted; anything else in
    the bucket (a foreign object in a shared bucket) is reported as skipped and
    left untouched. Missing blobs (the Postgres side) are never acted on here.

    Returns ``(deleted, skipped, report)``.
    """
    report = reconcile_storage(min_age_hours=min_age_hours)
    deleted: list[str] = []
    skipped: list[str] = []
    for key, _modified in report.orphans:
        if not object_key_is_valid(key):
            skipped.append(key)
            continue
        if not dry_run:
            s3.delete_object(key)
        deleted.append(key)
    return deleted, skipped, report

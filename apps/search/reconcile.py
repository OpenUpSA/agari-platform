"""Find and repair differences between the search index and the database.

The syncs in :mod:`apps.search.sync` keep the index current as things change;
this is the safety net behind them, for whatever slipped past (an outage that
outlasted the retries, a change made in raw SQL, a restored backup). Run
nightly by the chart, and by hand with ``manage.py reconcile_search``.

Two passes, each in bounded memory:

1. every indexable isolate in the database, a batch at a time, against the
   documents the index holds for that batch: missing ones are indexed, ones
   whose content differs are re-indexed;
2. every document in the index, a batch at a time, against the database:
   documents with no indexable isolate behind them are deleted.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from .backend import get_backend, isolate_document, iter_batches
from .sync import indexable_isolates

logger = logging.getLogger(__name__)

__all__ = ["ReconcileReport", "normalise", "reconcile"]

BATCH_SIZE = 500
#: How many ids of each kind the report keeps, for the log.
SAMPLE_SIZE = 20


@dataclass
class ReconcileReport:
    checked: int = 0
    missing: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    orphaned: list[str] = field(default_factory=list)
    missing_count: int = 0
    stale_count: int = 0
    orphaned_count: int = 0

    @property
    def drift(self) -> int:
        return self.missing_count + self.stale_count + self.orphaned_count

    def note(self, kind: str, ids: list[str]) -> None:
        setattr(self, f"{kind}_count", getattr(self, f"{kind}_count") + len(ids))
        sample = getattr(self, kind)
        sample.extend(ids[: max(0, SAMPLE_SIZE - len(sample))])


def _default(value: Any) -> Any:
    # The same conversions the Elasticsearch client applies when it sends a
    # document, so a stored ``_source`` and a freshly built document compare.
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Cannot serialise {type(value).__name__}")


def _is_uuid(value: str) -> bool:
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def normalise(document: dict[str, Any]) -> Any:
    """``document`` as it reads back from the index."""
    return json.loads(json.dumps(document, default=_default, sort_keys=True))


def reconcile(*, dry_run: bool = False) -> ReconcileReport:
    """Compare the index with the database and, unless ``dry_run``, repair it.

    Raises :class:`apps.search.backend.SearchUnavailable` when the cluster is
    unreachable, and ``RuntimeError`` when a repair is refused.
    """
    backend = get_backend()
    backend.require_available()
    report = ReconcileReport()

    # 1. the database's view: missing and stale documents.
    queryset = indexable_isolates().order_by("pk")
    for batch in iter_batches(queryset.iterator(chunk_size=BATCH_SIZE), BATCH_SIZE):
        indexed = backend.fetch_documents([str(isolate.pk) for isolate in batch])
        missing: list[str] = []
        stale: list[str] = []
        repairs: list[dict[str, Any]] = []
        for isolate in batch:
            document = isolate_document(isolate)
            stored = indexed.get(document["id"])
            if stored is None:
                missing.append(document["id"])
            elif normalise(stored) != normalise(document):
                stale.append(document["id"])
            else:
                continue
            repairs.append(document)
        report.checked += len(batch)
        report.note("missing", missing)
        report.note("stale", stale)
        if repairs and not dry_run and not backend.index_isolates(repairs):
            raise RuntimeError("Elasticsearch refused a bulk index request")

    # 2. the index's view: documents with nothing behind them.
    for batch in iter_batches(backend.iter_documents(fields=["id"]), BATCH_SIZE):
        ids = [doc_id for doc_id, _source in batch]
        # An id that is not a UUID cannot name an isolate (a hand-made or
        # legacy document); asking the database about it would only error.
        candidates = [doc_id for doc_id in ids if _is_uuid(doc_id)]
        live = {
            str(pk)
            for pk in indexable_isolates().filter(pk__in=candidates).values_list("pk", flat=True)
        }
        orphans = [doc_id for doc_id in ids if doc_id not in live]
        report.note("orphaned", orphans)
        if orphans and not dry_run and not backend.delete_documents(orphans):
            raise RuntimeError("Elasticsearch refused a bulk delete request")

    return report

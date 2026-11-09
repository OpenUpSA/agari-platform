"""Search-index maintenance.

Indexing happens off the request path where it can, through the same
database-backed task queue the splitting worker uses (queue ``search``).

Each function is decorated with ``@task`` so its importable module path — the
path ``django-tasks`` stores and the worker re-imports — resolves back to the
``Task``. Callers that cannot wait use the ``*_now`` aliases, which run the same
code on their own thread.

Failures are logged, never raised: an Elasticsearch outage must not turn a
successful upload into a 500.
"""

from __future__ import annotations

import logging
from typing import Any

from django.tasks import task

from .backend import get_backend, isolate_document, iter_batches

logger = logging.getLogger(__name__)

__all__ = [
    "BULK_SIZE",
    "delete_isolate_documents",
    "delete_isolate_documents_now",
    "delete_submission_documents",
    "delete_submission_documents_now",
    "index_isolates",
    "index_isolates_now",
    "update_project_visibility",
    "update_project_visibility_now",
]

BULK_SIZE = 500


def _isolate_queryset(isolate_ids=None):
    from apps.submissions.models import Isolate

    queryset = Isolate.objects.select_related(
        "submission", "submission__project", "submission__project__pathogen"
    ).filter(deleted_at__isnull=True)
    if isolate_ids is not None:
        queryset = queryset.filter(pk__in=list(isolate_ids))
    return queryset


@task(queue_name="search")
def index_isolates(isolate_ids=None) -> int:
    """(Re)index isolates. Returns how many documents were accepted."""
    indexed = 0
    pending: list[dict[str, Any]] = []
    try:
        for isolate in _isolate_queryset(isolate_ids).iterator(chunk_size=BULK_SIZE):
            pending.append(isolate_document(isolate))
            if len(pending) >= BULK_SIZE:
                if get_backend().index_isolates(pending):
                    indexed += len(pending)
                pending = []
        if pending and get_backend().index_isolates(pending):
            indexed += len(pending)
    except Exception:
        logger.exception("Indexing isolates failed (indexed %s so far)", indexed)
    return indexed


@task(queue_name="search")
def update_project_visibility(project_id, visibility: str) -> bool:
    """Re-stamp the ``visibility`` field of every document in a project."""
    try:
        return get_backend().update_project_visibility(project_id, visibility)
    except Exception:
        logger.exception("Updating visibility for project %s failed", project_id)
        return False


@task(queue_name="search")
def delete_isolate_documents(isolate_ids) -> bool:
    isolate_ids = [str(pk) for pk in isolate_ids]
    if not isolate_ids:
        return True
    try:
        return get_backend().delete_isolates(isolate_ids)
    except Exception:
        logger.exception("Removing isolates %s from the index failed", isolate_ids)
        return False


@task(queue_name="search")
def delete_submission_documents(submission_id) -> bool:
    try:
        return get_backend().delete_submission(submission_id)
    except Exception:
        logger.exception("Removing submission %s from the index failed", submission_id)
        return False


#: Inline handles. ``django.tasks`` objects are not callable, so a caller that
#: needs the work done before answering (a view reporting how many documents
#: were written, a worker that must index before it settles a status) calls
#: ``*_now(...)``; a caller that can wait uses ``<name>.enqueue(...)``.
index_isolates_now = index_isolates.func
update_project_visibility_now = update_project_visibility.func
delete_isolate_documents_now = delete_isolate_documents.func
delete_submission_documents_now = delete_submission_documents.func


def chunks(items, size: int = BULK_SIZE):
    """The batch size indexing uses, for callers that want to match it."""
    return iter_batches(items, size)

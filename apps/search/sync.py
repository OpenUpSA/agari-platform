"""Keep the search index in step with the database.

The database is the source of truth; the index is a copy of it, rebuilt one
scope at a time. Every write path calls :func:`schedule` with the scope it
touched (a submission or a project) instead of deciding for itself which
documents to add, change or remove. A sync reads the current database state of
that scope and makes the index match it: live isolates are (re)indexed, and
every other document in the scope is deleted. Running one twice, or out of
order, leaves the same result.

* **Submissions** sync inline, as soon as the surrounding transaction commits:
  the submission page reads a draft's isolates through search, so it must see
  them at once. If Elasticsearch is down the sync is queued for a retry.
* **Projects** (privacy, name, soft or hard delete, restore) sync on the
  ``search`` queue: a project may hold many thousands of documents, and the
  search access filter does not depend on them (see
  :func:`apps.search.views.access_filter`), so there is no need to make the
  request wait.

A retry backs off and gives up after :data:`MAX_ATTEMPTS`. Whatever is still
out of step after that is repaired by ``manage.py reconcile_search``, which the
chart runs nightly.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db.transaction import on_commit
from django.tasks import default_task_backend, task
from django.utils import timezone

from .backend import get_backend, isolate_document

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_ATTEMPTS",
    "indexable_isolates",
    "schedule",
    "sync",
    "sync_project",
    "sync_submission",
]

BULK_SIZE = 500
#: Attempts of a queued sync, the first included, before it is left to the
#: nightly reconciliation.
MAX_ATTEMPTS = 6

SUBMISSION = "submission"
PROJECT = "project"


def enabled() -> bool:
    return bool(settings.ELASTICSEARCH_URL)


def indexable_isolates():
    """Every isolate that belongs in the index: live, in a live project.

    The single definition of "indexed", shared by the syncs and by
    ``reconcile_search``.
    """
    from apps.submissions.models import Isolate

    return Isolate.objects.select_related(
        "submission", "submission__project", "submission__project__pathogen"
    ).filter(deleted_at__isnull=True, submission__project__deleted_at__isnull=True)


def _index(queryset) -> None:
    """Index ``queryset`` in batches. Raises when Elasticsearch refuses a batch."""
    backend = get_backend()
    batch: list[dict[str, Any]] = []
    for isolate in queryset.order_by("pk").iterator(chunk_size=BULK_SIZE):
        batch.append(isolate_document(isolate))
        if len(batch) >= BULK_SIZE:
            if not backend.index_isolates(batch):
                raise RuntimeError("Elasticsearch refused a bulk index request")
            batch = []
    if batch and not backend.index_isolates(batch):
        raise RuntimeError("Elasticsearch refused a bulk index request")


def _delete(query: dict[str, Any]) -> None:
    if not get_backend().delete_by_query(query):
        raise RuntimeError("Elasticsearch refused a delete-by-query request")


def sync_submission(submission_id) -> None:
    """Make the index hold exactly the indexable isolates of one submission."""
    submission_id = str(submission_id)
    live = indexable_isolates().filter(submission_id=submission_id)
    live_ids = [str(pk) for pk in live.values_list("pk", flat=True)]
    _index(live)
    stale: dict[str, Any] = {"bool": {"filter": [{"term": {"submission_id": submission_id}}]}}
    if live_ids:
        stale["bool"]["must_not"] = [{"terms": {"id": live_ids}}]
    _delete(stale)


def sync_project(project_id) -> None:
    """Make the index hold exactly the indexable isolates of one project.

    Re-stamps ``project_name``, ``visibility`` and the pathogen on every
    document, and removes the documents of deleted submissions. A soft-deleted
    or vanished project ends with no documents.
    """
    from apps.submissions.models import Submission

    project_id = str(project_id)
    _index(indexable_isolates().filter(submission__project_id=project_id))
    live_submissions = [
        str(pk)
        for pk in Submission.objects.filter(
            project_id=project_id, project__deleted_at__isnull=True
        ).values_list("pk", flat=True)
    ]
    stale: dict[str, Any] = {"bool": {"filter": [{"term": {"project_id": project_id}}]}}
    if live_submissions:
        stale["bool"]["must_not"] = [{"terms": {"submission_id": live_submissions}}]
    _delete(stale)


_SYNCS = {SUBMISSION: sync_submission, PROJECT: sync_project}


def sync(kind: str, key) -> bool:
    """Run one sync now. Returns whether it succeeded; never raises."""
    if not enabled():
        return True
    try:
        _SYNCS[kind](key)
    except Exception:
        logger.exception("Search sync of %s %s failed", kind, key)
        return False
    return True


@task(queue_name="search")
def sync_task(kind: str, key: str, attempt: int = 1) -> bool:
    """The queued form of :func:`sync`, which re-queues itself on failure."""
    if sync(kind, key):
        return True
    if attempt >= MAX_ATTEMPTS:
        logger.error(
            "Giving up on the search sync of %s %s after %s attempts; "
            "reconcile_search will repair it",
            kind,
            key,
            attempt,
        )
        return False
    _enqueue(kind, key, attempt + 1)
    return False


def _enqueue(kind: str, key: str, attempt: int = 1) -> None:
    """Queue a sync; attempts after the first wait 1, 2, 4, 8... minutes."""
    queued = sync_task
    if attempt > 1 and default_task_backend.supports_defer:
        queued = sync_task.using(run_after=timezone.now() + timedelta(minutes=2 ** (attempt - 2)))
    elif attempt > 1:
        # An inline backend (tests, a dev box without a worker) would retry
        # at once, in a tight loop; leave it to reconcile_search instead.
        logger.warning("Search sync of %s %s not retried: no deferred tasks", kind, key)
        return
    try:
        queued.enqueue(kind, key, attempt)
    except Exception:
        logger.exception("Could not queue the search sync of %s %s", kind, key)


def schedule(kind: str, key, *, inline: bool | None = None) -> None:
    """Sync ``kind``/``key`` once the current transaction commits.

    Outside a transaction this runs at once. ``inline`` defaults to ``True`` for
    submissions and ``False`` for projects (see the module docstring); an
    inline sync that fails is queued for a retry.
    """
    if not enabled():
        return
    key = str(key)
    run_inline = (kind == SUBMISSION) if inline is None else inline

    def run() -> None:
        if not run_inline:
            _enqueue(kind, key)
        elif not sync(kind, key):
            _enqueue(kind, key, attempt=2)

    on_commit(run, robust=True)

"""The job queue, as seen by the old ``/admin/jobs`` endpoints.

The legacy service kept its own single-table queue: a ``jobs`` table with
``status`` in ``pending|in_progress|done|failed``, a JSONB ``payload`` holding
``{"job_type": ..., "data": {...}}``, and a hand-written polling worker
(``worker.py``) that claimed rows with ``SELECT ... FOR UPDATE SKIP LOCKED`` and
retried three times before giving up.

All of that is now ``django-tasks`` on its database backend
(``django_tasks_db``), which provides the same guarantees — the row is claimed
atomically, a failed task records its traceback — plus a worker command and an
admin view. The admin API predates it, so this module translates one vocabulary
into the other instead of forcing the frontend to change:

============================  ==========================
legacy job status             django-tasks status
============================  ==========================
``pending``                   ``READY``
``in_progress``               ``RUNNING``
``done``                      ``SUCCESSFUL``
``failed``                    ``FAILED``
============================  ==========================

Job ids became UUIDs. The admin page treats them as opaque strings, so this is
invisible unless something stored a legacy integer id.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "LEGACY_STATUS",
    "job_payload",
    "job_summary",
    "job_type_for",
    "status_to_legacy",
    "legacy_to_status",
]

#: django-tasks status → legacy status.
LEGACY_STATUS: dict[str, str] = {
    "READY": "pending",
    "RUNNING": "in_progress",
    "SUCCESSFUL": "done",
    "FAILED": "failed",
}

#: legacy status → django-tasks status.
_TASK_STATUS: dict[str, str] = {value: key for key, value in LEGACY_STATUS.items()}

#: Task paths are long; the legacy ``job_type`` was a short name.
_TASK_NAMES: dict[str, str] = {
    "apps.submissions.tasks.validate_sequences": "validate_sequences",
    "apps.submissions.tasks.split_tsv": "split_tsv",
    "apps.search.tasks.index_isolates": "index_isolates",
    "apps.search.tasks.delete_submission_documents": "delete_submission_documents",
    "apps.search.tasks.delete_isolate_documents": "delete_isolate_documents",
    "apps.search.tasks.update_project_visibility": "update_project_visibility",
    "apps.search.sync.sync_task": "search_sync",
}


def status_to_legacy(status: str) -> str:
    """``SUCCESSFUL`` → ``done``; unknown values pass through unchanged."""
    return LEGACY_STATUS.get(str(status), str(status).lower())


def legacy_to_status(status: str) -> str | None:
    """``done`` → ``SUCCESSFUL``; ``None`` when the caller sent nonsense."""
    return _TASK_STATUS.get(status)


def job_type_for(task_path: str) -> str:
    """The short ``job_type`` the admin UI shows for a task path."""
    return _TASK_NAMES.get(task_path, task_path.rsplit(".", 1)[-1])


def job_payload(result) -> dict[str, Any]:
    """Reconstruct the legacy ``{"job_type", "data"}`` payload.

    The task's arguments are positional for our own tasks (``validate_sequences``
    takes ``submission_id``, ``isolate_ids``, ``split_on_fasta_headers``), so the
    legacy ``data`` keys are recovered from ``args_kwargs`` by name where the
    signature is known and passed through where it is not.
    """
    args_kwargs = result.args_kwargs or {}
    args = list(args_kwargs.get("args") or [])
    kwargs = dict(args_kwargs.get("kwargs") or {})

    data: dict[str, Any] = {}
    if result.task_path.endswith(".validate_sequences"):
        for index, key in enumerate(("submission_id", "isolate_ids", "split_on_fasta_headers")):
            if key in kwargs:
                data[key] = kwargs[key]
            elif index < len(args):
                data[key] = args[index]
    else:
        if kwargs:
            data.update(kwargs)
        if args:
            data["args"] = args

    return {"job_type": job_type_for(result.task_path), "data": data}


def job_summary(result) -> dict[str, Any]:
    """One row of ``GET /admin/jobs``.

    Legacy keys (``id``, ``status``, ``retry_count``, ``created_at``,
    ``updated_at``, ``submission_id``, ``split_on_fasta_headers``, ``job_type``)
    plus the queue metadata that is genuinely useful for debugging. There is no
    retry counter any more: the task queue does not retry behind your back, so
    ``retry_count`` is always ``0`` and a failure has to be re-enqueued
    deliberately.
    """
    payload = job_payload(result)
    data = payload.get("data", {})

    summary: dict[str, Any] = {
        "id": str(result.pk),
        "status": status_to_legacy(result.status),
        "retry_count": 0,
        "created_at": result.enqueued_at,
        "updated_at": result.finished_at or result.started_at or result.enqueued_at,
        "job_type": payload.get("job_type"),
        "queue_name": result.queue_name,
        "task_path": result.task_path,
        "started_at": result.started_at,
        "finished_at": result.finished_at,
    }
    if "submission_id" in data:
        summary["submission_id"] = data["submission_id"]
    if "split_on_fasta_headers" in data:
        summary["split_on_fasta_headers"] = data["split_on_fasta_headers"]
    return summary


def job_detail(result) -> dict[str, Any]:
    """``GET /admin/jobs/<job_id>`` — the whole row.

    The legacy endpoint returned the raw ``jobs`` row (its JSONB ``payload``
    included). This is the same information, normalised, with the failure reason
    where the legacy row only had ``retry_count``.
    """
    summary = job_summary(result)
    summary.update(
        {
            "payload": job_payload(result),
            "return_value": result.return_value,
            "exception_class_path": result.exception_class_path or None,
            "traceback": result.traceback or None,
            "priority": result.priority,
            "worker_ids": result.worker_ids,
        }
    )
    if result.finished_at and result.started_at:
        summary["duration_seconds"] = (result.finished_at - result.started_at).total_seconds()
    return summary


def requeue(result) -> Any:
    """Run a finished (usually failed) task again, in place.

    ``django-tasks`` has no retry, so this re-enqueues the same task with the same
    arguments and marks the old row as superseded by deleting it — the admin API
    only ever showed one row per job.
    """
    payload = job_payload(result)
    task = result.task
    args = list((result.args_kwargs or {}).get("args") or [])
    kwargs = dict((result.args_kwargs or {}).get("kwargs") or {})
    logger.info("Re-enqueueing %s (was %s)", result.pk, payload.get("job_type"))
    return task.enqueue(*args, **kwargs)

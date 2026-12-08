"""Background task: per-isolate sequence extraction and validation.

This is the old ``worker.py``. The queue itself is ``django-tasks`` on the
database backend, and the process that runs these functions is
``manage.py db_worker`` — one command, no bespoke polling loop, no retry counter,
and no second container image to build.

The function is decorated with ``@task`` (rather than wrapped in a separately
named ``Task``) so that its module path — the path stored on the queued row and
re-imported by the worker — resolves back to the ``Task`` itself. Callers that
want it inline use ``validate_sequences.func(...)``.

Behaviour:

* only isolates still in ``validated`` are processed;
* each FASTA file is downloaded once and read once for all the isolates that
  point into it (see :func:`~apps.submissions.services.stage_sequences`);
* the whole task has a wall-clock budget, ``AGARI_SEQUENCE_TASK_BUDGET``
  seconds; isolates it has not reached by then fail with a timeout message;
* a failure is written to ``seq_error`` as ``{"row": <tsv row>, "seq_error":
  "<message>"}``;
* the submission ends up ``validated`` only when *every* isolate validated and
  there is at least one isolate, else ``error``.

The task is safe to run again: isolates whose sequence is already stored are
skipped, which is what ``manage.py recover_submissions`` relies on when a worker
was killed halfway through.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable

from django.conf import settings
from django.tasks import task

from apps.core.enums import IsolateStatus, SubmissionStatus

from .models import Isolate, Submission
from .services import index_isolates, stage_sequences

logger = logging.getLogger(__name__)

__all__ = ["settle_submission", "validate_sequences"]


@task(queue_name="submissions")
def validate_sequences(
    submission_id: str, isolate_ids: Iterable[str], split_on_fasta_headers: bool = True
) -> dict:
    """Extract sequences for ``isolate_ids`` and settle the submission status."""
    deadline = time.monotonic() + settings.AGARI_SEQUENCE_TASK_BUDGET

    isolate_ids = [str(isolate_id) for isolate_id in isolate_ids]
    logger.info(
        "Processing sequence validation for submission %s with %s isolates",
        submission_id,
        len(isolate_ids),
    )

    submission = Submission.objects.filter(pk=submission_id).first()
    pending = (
        list(
            Isolate.objects.filter(
                pk__in=isolate_ids, submission_id=submission_id, status=IsolateStatus.VALIDATED
            ).order_by("tsv_row", "id")
        )
        if submission
        else []
    )
    logger.info("%s isolates are still validated and ready for sequence checking", len(pending))

    try:
        errors = stage_sequences(
            submission,
            pending,
            split_on_fasta_headers=split_on_fasta_headers,
            deadline=deadline,
        )
    except Exception as exc:  # noqa: BLE001 - a bad file must settle, not crash the worker
        logger.exception("Unexpected error staging sequences for submission %s", submission_id)
        staged = set(
            Isolate.objects.filter(
                pk__in=[i.pk for i in pending], object_id__isnull=False
            ).values_list("pk", flat=True)
        )
        errors = {i.pk: f"Processing error: {exc}" for i in pending if i.pk not in staged}

    updated: list[str] = []
    failures: list[dict[str, str]] = []
    for isolate in pending:
        message = errors.get(isolate.pk)
        if message is None:
            updated.append(str(isolate.pk))
        else:
            isolate.mark_error({"row": isolate.tsv_row, "seq_error": message}, sequence=True)
            failures.append({"isolate_id": str(isolate.pk), "seq_error": message})

    if pending:
        index_isolates(Isolate.objects.filter(pk__in=[isolate.pk for isolate in pending]))

    final_status = settle_submission(submission_id)
    logger.info(
        "Submission %s final status: %s (%s validated, %s failed)",
        submission_id,
        final_status,
        len(updated),
        len(failures),
    )
    return {
        "submission_id": str(submission_id),
        "processed": len(pending),
        "validated": len(updated),
        "failures": failures,
        "status": final_status,
    }


def settle_submission(submission_id: str) -> str | None:
    """All-or-nothing status, as the legacy worker computed it."""
    submission = Submission.objects.filter(pk=submission_id).first()
    if submission is None:
        return None

    statuses = list(
        Isolate.objects.filter(submission_id=submission_id).values_list("status", flat=True)
    )
    total = len(statuses)
    validated = sum(1 for status in statuses if status == IsolateStatus.VALIDATED)

    final = (
        SubmissionStatus.VALIDATED if validated == total and total > 0 else SubmissionStatus.ERROR
    )
    if submission.status != final:
        submission.status = final
        submission.save(update_fields=["status", "updated_at"])
    return final

"""Background task: per-isolate sequence extraction and validation.

This is the old ``worker.py``. The queue itself is ``django-tasks`` on the
database backend, and the process that runs these functions is
``manage.py db_worker`` — one command, no bespoke polling loop, no retry counter,
and no second container image to build.

The function is decorated with ``@task`` (rather than wrapped in a separately
named ``Task``) so that its module path — the path stored on the queued row and
re-imported by the worker — resolves back to the ``Task`` itself. Callers that
want it inline use ``validate_sequences.func(...)``.

Behaviour is unchanged:

* only isolates still in ``validated`` are processed;
* each isolate gets a 120 second budget (the legacy ``asyncio.wait_for``); the
  work is blocking I/O, so a thread with a timeout is used instead;
* a failure is written to ``seq_error`` as ``{"row": <tsv row>, "seq_error":
  "<message>"}``;
* the submission ends up ``validated`` only when *every* isolate validated and
  there is at least one isolate, else ``error``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from django.db import close_old_connections
from django.tasks import task

from apps.core.enums import IsolateStatus, SubmissionStatus

from .models import Isolate, Submission
from .services import SequenceError, index_isolates, stage_sequence

logger = logging.getLogger(__name__)

#: Seconds a single isolate may take, matching the legacy per-isolate timeout.
PER_ISOLATE_TIMEOUT = 120

__all__ = ["validate_sequences"]


def _process_one(isolate_id: str, split_on_fasta_headers: bool) -> tuple[bool, str]:
    """Extract the sequence for one isolate.

    ``returns (ok, message)``; on success the message is unused. The isolate is
    re-read inside the worker thread so the timeout applies to the storage and
    parsing work, not to the database fetch.
    """
    isolate = Isolate.objects.select_related("submission__project").filter(pk=isolate_id).first()
    if isolate is None or isolate.status != IsolateStatus.VALIDATED:
        return True, "skipped"

    try:
        stage_sequence(isolate, split_on_fasta_headers=split_on_fasta_headers)
    except SequenceError as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - the worker must never crash on one row
        logger.exception("Unexpected error extracting the sequence of isolate %s", isolate_id)
        return False, f"Processing error: {exc}"
    return True, "ok"


@task(queue_name="submissions")
def validate_sequences(
    submission_id: str, isolate_ids: Iterable[str], split_on_fasta_headers: bool = True
) -> dict:
    """Extract sequences for ``isolate_ids`` and settle the submission status."""
    close_old_connections()

    isolate_ids = [str(isolate_id) for isolate_id in isolate_ids]
    logger.info(
        "Processing sequence validation for submission %s with %s isolates",
        submission_id,
        len(isolate_ids),
    )

    pending = list(
        Isolate.objects.filter(pk__in=isolate_ids, status=IsolateStatus.VALIDATED)
        .order_by("id")
        .values_list("pk", flat=True)
    )
    logger.info("%s isolates are still validated and ready for sequence checking", len(pending))

    updated: list[str] = []
    failures: list[dict[str, str]] = []

    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="agari-seq")
    try:
        for index, isolate_id in enumerate(pending, start=1):
            logger.info("Processing isolate %s/%s: %s", index, len(pending), isolate_id)
            future = executor.submit(_process_one, str(isolate_id), split_on_fasta_headers)
            try:
                ok, message = future.result(timeout=PER_ISOLATE_TIMEOUT)
            except FutureTimeout:
                logger.error("Timeout processing isolate %s - marking as error", isolate_id)
                ok, message = False, "Processing timeout - sequence check took too long"
            except Exception as exc:  # noqa: BLE001
                logger.exception("Exception processing isolate %s", isolate_id)
                ok, message = False, f"Processing error: {exc}"

            isolate = Isolate.objects.filter(pk=isolate_id).first()
            if isolate is None:
                continue
            if ok:
                if message != "skipped":
                    isolate.status = IsolateStatus.VALIDATED
                    isolate.save(update_fields=["status", "updated_at"])
                    updated.append(str(isolate.pk))
            else:
                isolate.mark_error({"row": isolate.tsv_row, "seq_error": message}, sequence=True)
                failures.append({"isolate_id": str(isolate.pk), "seq_error": message})
    finally:
        executor.shutdown(wait=False)

    if updated or failures:
        index_isolates(
            Isolate.objects.filter(pk__in=[*updated, *[f["isolate_id"] for f in failures]])
        )

    final_status = _settle_submission(submission_id)
    logger.info("Submission %s final status: %s", submission_id, final_status)
    return {
        "submission_id": str(submission_id),
        "processed": len(pending),
        "validated": len(updated),
        "failures": failures,
        "status": final_status,
    }


def _settle_submission(submission_id: str) -> str | None:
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

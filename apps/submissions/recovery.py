"""Put submissions back on track after a worker died mid-task.

A worker pod can be killed in the middle of a sequence task: an out-of-memory
kill, a node drain, or a deployment that outlasts the termination grace period.
The task row is then left ``RUNNING`` and its submission ``validating`` for
ever, and the frontend shows a spinner that never ends.

:func:`recover` repairs both, and is safe to run at any time and as often as
needed (``manage.py recover_submissions``, run by the chart's maintenance
CronJob):

1. a ``RUNNING`` row older than the task budget plus a margin cannot belong to
   a live task — the task gives up at its budget — so it is marked failed;
2. a submission that has been ``validating`` for a while with no queued or
   running sequence task gets a new one. The task skips isolates whose
   sequence is already stored, so only the missing work is redone.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.tasks import TaskResultStatus
from django.utils import timezone
from django_tasks_db.models import DBTaskResult

from apps.core.enums import IsolateStatus, SubmissionStatus

from .models import Isolate, Submission
from .tasks import settle_submission, validate_sequences

logger = logging.getLogger(__name__)

__all__ = ["RecoveryReport", "WorkerLost", "recover"]

TASK_PATH = "apps.submissions.tasks.validate_sequences"

#: Extra minutes on top of the task budget before a running row counts as lost.
STALE_MARGIN_MINUTES = 10

#: Minutes a submission may sit in ``validating`` before it is looked at, so a
#: task that is being queued right now is not queued twice.
SETTLE_MINUTES = 10


class WorkerLost(RuntimeError):
    """Stored on a task row whose worker stopped before the task finished."""


@dataclass
class RecoveryReport:
    failed_rows: list[str] = field(default_factory=list)
    requeued: list[str] = field(default_factory=list)
    settled: list[str] = field(default_factory=list)


def _submission_of(row: DBTaskResult) -> str | None:
    args = (row.args_kwargs or {}).get("args") or []
    return str(args[0]) if args else None


def _split_flag(row: DBTaskResult | None) -> bool:
    args = ((row.args_kwargs or {}).get("args") or []) if row else []
    return bool(args[2]) if len(args) > 2 else True


def recover(*, dry_run: bool = False, now=None) -> RecoveryReport:
    """Fail lost task rows and re-queue stuck submissions."""
    now = now or timezone.now()
    report = RecoveryReport()

    stale_before = now - timedelta(
        seconds=settings.AGARI_SEQUENCE_TASK_BUDGET, minutes=STALE_MARGIN_MINUTES
    )
    lost = DBTaskResult.objects.filter(status=TaskResultStatus.RUNNING, started_at__lt=stale_before)
    for row in lost:
        report.failed_rows.append(str(row.pk))
        logger.warning("Task %s (%s) lost its worker; marking it failed", row.pk, row.task_path)
        if not dry_run:
            row.set_failed(WorkerLost("The worker stopped before the task finished."))

    rows = list(DBTaskResult.objects.filter(task_path=TASK_PATH).order_by("enqueued_at"))
    live = {
        _submission_of(row)
        for row in rows
        if row.status in (TaskResultStatus.READY, TaskResultStatus.RUNNING)
        and str(row.pk) not in report.failed_rows
    }
    latest = {_submission_of(row): row for row in rows}

    stuck = Submission.objects.filter(
        status=SubmissionStatus.VALIDATING,
        updated_at__lt=now - timedelta(minutes=SETTLE_MINUTES),
    )
    for submission in stuck:
        key = str(submission.pk)
        if key in live:
            continue
        isolate_ids = [
            str(pk)
            for pk in Isolate.objects.filter(
                submission=submission, status=IsolateStatus.VALIDATED
            ).values_list("pk", flat=True)
        ]
        if not isolate_ids:
            report.settled.append(key)
            if not dry_run:
                settle_submission(key)
            continue
        report.requeued.append(key)
        logger.warning("Submission %s was stuck validating; queueing its sequence check", key)
        if not dry_run:
            validate_sequences.enqueue(key, isolate_ids, _split_flag(latest.get(key)))
    return report

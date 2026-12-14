"""Worker load: the sequence-validation queue, measured from its own task rows.

Only ``validate_sequences`` counts: the Biopython work that reads each FASTA
file once, splits it on headers and checks every isolate. Search indexing runs
through the same worker but on its own queue, and is left out on purpose.

Everything here is read from ``django_tasks_db``'s result table, which already
records when a task was queued, picked up and finished — no extra bookkeeping,
no migration. The admin page (:mod:`apps.jobs.admin`) renders the result and
polls it as JSON to keep the numbers and charts live.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from django.utils import timezone
from django_tasks_db.models import DBTaskResult

__all__ = ["TASK_PATH", "WINDOWS", "isolate_count", "worker_load"]

#: The one task this page measures.
TASK_PATH = "apps.submissions.tasks.validate_sequences"

#: Window choice → (span shown, width of one chart bucket).
WINDOWS: dict[str, tuple[timedelta, timedelta]] = {
    "1h": (timedelta(hours=1), timedelta(minutes=1)),
    "6h": (timedelta(hours=6), timedelta(minutes=5)),
    "24h": (timedelta(hours=24), timedelta(minutes=15)),
}
DEFAULT_WINDOW = "1h"

#: How many recent failures the page lists.
RECENT_FAILURES = 5


def isolate_count(args_kwargs: dict | None) -> int:
    """Isolates one ``validate_sequences`` task covers (its second argument)."""
    args_kwargs = args_kwargs or {}
    ids = (args_kwargs.get("kwargs") or {}).get("isolate_ids")
    if ids is None:
        args = args_kwargs.get("args") or []
        ids = args[1] if len(args) > 1 else None
    return len(ids) if isinstance(ids, list) else 0


def _submission_id(args_kwargs: dict | None) -> str | None:
    args_kwargs = args_kwargs or {}
    sid = (args_kwargs.get("kwargs") or {}).get("submission_id")
    if sid is None:
        args = args_kwargs.get("args") or []
        sid = args[0] if args else None
    return str(sid) if sid is not None else None


def _duration(seconds: float | None) -> str:
    """``None`` → ``—``; otherwise ``42s``, ``3m 05s`` or ``2h 07m``."""
    if seconds is None:
        return "—"
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def _seconds(later: datetime | None, earlier: datetime | None) -> float | None:
    if later is None or earlier is None:
        return None
    return (later - earlier).total_seconds()


def _average(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def worker_load(window: str = DEFAULT_WINDOW, now: datetime | None = None) -> dict[str, Any]:
    """The queue's state now, and its throughput over ``window``.

    Returns plain JSON-ready data: ``cards`` (pre-formatted numbers for the
    page), ``charts`` (Chart.js ``labels`` + ``datasets``) and ``failures``.
    """
    if window not in WINDOWS:
        window = DEFAULT_WINDOW
    span, step = WINDOWS[window]
    now = now or timezone.now()
    start = now - span
    buckets = int(span / step)

    tasks = DBTaskResult.objects.filter(task_path=TASK_PATH)

    waiting = list(tasks.filter(status="READY").values_list("enqueued_at", "args_kwargs"))
    running = list(tasks.filter(status="RUNNING").values_list("started_at", "args_kwargs"))
    finished = list(
        tasks.filter(status__in=("SUCCESSFUL", "FAILED"), finished_at__gte=start)
        .values_list("status", "enqueued_at", "started_at", "finished_at", "args_kwargs")
        .order_by("finished_at")
    )

    isolates = [0] * buckets
    done = [0] * buckets
    failed = [0] * buckets
    waits: list[float] = []
    runs: list[float] = []
    for status, enqueued_at, started_at, finished_at, args_kwargs in finished:
        index = min(buckets - 1, int((finished_at - start) / step))
        isolates[index] += isolate_count(args_kwargs)
        if status == "FAILED":
            failed[index] += 1
        else:
            done[index] += 1
        if (wait := _seconds(started_at, enqueued_at)) is not None:
            waits.append(wait)
        if (run := _seconds(finished_at, started_at)) is not None:
            runs.append(run)

    isolates_done = sum(isolates)
    oldest_waiting = min((enqueued for enqueued, _ in waiting), default=None)
    longest_running = min((started for started, _ in running if started), default=None)
    label_format = "%H:%M"
    labels = [
        timezone.localtime(start + step * (i + 1)).strftime(label_format) for i in range(buckets)
    ]
    per_minute = isolates_done / (span.total_seconds() / 60)

    cards = [
        {
            "key": "waiting",
            "title": "Waiting",
            "value": f"{len(waiting)} tasks",
            "footer": f"{sum(isolate_count(a) for _, a in waiting)} isolates · oldest "
            f"{_duration(_seconds(now, oldest_waiting))}",
        },
        {
            "key": "running",
            "title": "Running",
            "value": f"{len(running)} tasks",
            "footer": f"{sum(isolate_count(a) for _, a in running)} isolates · longest "
            f"{_duration(_seconds(now, longest_running))}",
        },
        {
            "key": "finished",
            "title": "Finished",
            "value": f"{sum(done)} tasks",
            "footer": f"{sum(failed)} failed · {isolates_done} isolates",
        },
        {
            "key": "rate",
            "title": "Isolates / minute",
            "value": f"{per_minute:.1f}",
            "footer": "average over the window",
        },
        {
            "key": "wait",
            "title": "Wait before start",
            "value": _duration(_average(waits)),
            "footer": f"average · longest {_duration(max(waits, default=None))}",
        },
        {
            "key": "run",
            "title": "Run time",
            "value": _duration(_average(runs)),
            "footer": f"average · longest {_duration(max(runs, default=None))}",
        },
    ]

    failures = [
        {
            "id": str(pk),
            "finished_at": timezone.localtime(finished_at).strftime("%Y-%m-%d %H:%M:%S")
            if finished_at
            else "—",
            "error": (exception or "").rsplit(".", 1)[-1] or "—",
            "submission_id": _submission_id(args_kwargs) or "—",
            "isolates": isolate_count(args_kwargs),
        }
        for pk, finished_at, exception, args_kwargs in tasks.filter(status="FAILED")
        .order_by("-finished_at")
        .values_list("pk", "finished_at", "exception_class_path", "args_kwargs")[:RECENT_FAILURES]
    ]

    return {
        "window": window,
        "generated_at": timezone.localtime(now).strftime("%H:%M:%S"),
        "cards": cards,
        "charts": {
            "isolates": {
                "labels": labels,
                "datasets": [
                    {
                        "label": "Isolates finished",
                        "data": isolates,
                        "borderColor": "var(--color-primary-600)",
                        "backgroundColor": "var(--color-primary-600)",
                    }
                ],
            },
            "tasks": {
                "labels": labels,
                "datasets": [
                    {
                        "label": "Tasks finished",
                        "data": done,
                        "backgroundColor": "var(--color-primary-600)",
                    },
                    {
                        "label": "Tasks failed",
                        "data": failed,
                        "backgroundColor": "#dc2626",
                    },
                ],
            },
        },
        "failures": failures,
    }

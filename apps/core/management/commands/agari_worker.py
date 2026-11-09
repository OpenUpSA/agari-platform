"""Run the background worker for every configured task queue.

``django_tasks_db`` ships ``db_worker``, whose ``--queue-name`` flag takes a
*comma separated* list. Passing the flag repeatedly (the natural guess) silently
keeps only the last value, which produces a worker that runs forever without
ever seeing its own queues. This command removes that footgun: the queues come
from the ``QUEUES`` option of the ``TASKS`` backend, so the settings file is the
single source of truth for both enqueuing and processing.

Deployments should run ``manage.py agari_worker``; ``--queue-name`` remains
available as an override for one-off debugging.
"""

from __future__ import annotations

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.tasks import task_backends
from django_tasks_db.backend import DatabaseBackend

DEFAULT_BACKEND_ALIAS = "default"
FALLBACK_QUEUE = "default"

__all__ = ["Command", "configured_queues"]


def configured_queues(backend: str = DEFAULT_BACKEND_ALIAS) -> list[str]:
    """Return the queue names the given task backend is configured for."""
    options = settings.TASKS.get(backend) or {}
    queues = [str(queue) for queue in (options.get("QUEUES") or []) if str(queue)]
    return queues or [FALLBACK_QUEUE]


class Command(BaseCommand):
    help = "Run the database task worker for all queues configured in TASKS."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--queue-name",
            default=None,
            help=(
                "Comma separated queues to process, or '*' for every queue. "
                "Defaults to the QUEUES option of the TASKS backend."
            ),
        )
        parser.add_argument(
            "--exclude-queues",
            default="",
            help="Comma separated queues this worker must ignore.",
        )
        parser.add_argument(
            "--backend",
            dest="backend_name",
            default=DEFAULT_BACKEND_ALIAS,
            help=f"Task backend alias to process (default: {DEFAULT_BACKEND_ALIAS!r}).",
        )
        parser.add_argument(
            "--interval",
            type=float,
            default=1,
            help="Seconds to sleep when the queues are empty (default: 1).",
        )
        parser.add_argument(
            "--batch",
            action="store_true",
            help="Drain the queues and exit instead of polling.",
        )
        parser.add_argument(
            "--max-tasks",
            type=int,
            default=None,
            help="Exit after this many tasks.",
        )
        parser.add_argument("--worker-id", default=None, help="Explicit worker id.")

    def handle(self, *args, **options) -> None:
        backend_name = options["backend_name"]
        backend = task_backends[backend_name]
        if not isinstance(backend, DatabaseBackend):
            raise CommandError(
                f"TASKS[{backend_name!r}] uses {type(backend).__name__}, which has no worker. "
                "agari_worker is only for django_tasks_db."
            )

        queue_name = options["queue_name"]
        if queue_name is None:
            queue_name = ",".join(configured_queues(backend_name))
            self.stdout.write(f"Processing queues from TASKS[{backend_name!r}]: {queue_name}")

        call_command(
            "db_worker",
            queue_name=queue_name,
            exclude_queues=options["exclude_queues"],
            interval=options["interval"],
            batch=options["batch"],
            max_tasks=options["max_tasks"],
            backend_name=backend_name,
            worker_id=options["worker_id"],
            # A task worker must not reload on code changes: it would kill a
            # task mid-flight and, unlike runserver, redeployments replace the
            # pod anyway.
            reload=False,
            verbosity=options["verbosity"],
        )

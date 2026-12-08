"""Report bucket objects that no database row points at. Report only.

An object becomes an orphan when a process dies between writing it and
recording it, or when a row is removed without its object. Nothing here
deletes anything: review the list, then remove objects with the storage
server's own tools if they are really unwanted.

Objects younger than ``--min-age-hours`` are left out, because an upload in
progress is written to the bucket a moment before its row is saved.
"""

from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.storage import s3
from apps.submissions.models import Isolate, SubmissionFile


class Command(BaseCommand):
    help = "List bucket objects that no submission file or isolate refers to (changes nothing)."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--min-age-hours", type=int, default=24)

    def handle(self, *args, min_age_hours: int = 24, **options) -> None:
        known = {
            str(value)
            for model in (SubmissionFile, Isolate)
            for value in model._base_manager.exclude(object_id=None).values_list(
                "object_id", flat=True
            )
        }
        cutoff = timezone.now() - timedelta(hours=min_age_hours)
        try:
            orphans = [
                (key, modified)
                for key, modified in s3.iter_objects()
                if key not in known and modified < cutoff
            ]
        except s3.ObjectStorageError as exc:
            raise CommandError(str(exc)) from exc

        for key, modified in orphans:
            self.stdout.write(f"{key}\t{modified.isoformat()}")
        self.stderr.write(f"{len(orphans)} orphaned object(s) older than {min_age_hours}h")

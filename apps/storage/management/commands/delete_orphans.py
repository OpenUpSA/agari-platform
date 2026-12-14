"""Delete the bucket's orphaned objects — the one destructive storage command.

An orphan is a bucket object older than ``--min-age-hours`` that no database
row points at. This never touches the other direction (a row whose object is
missing): that is lost primary data, reported by ``manage.py reconcile``, and
only ever restored, never "fixed" by deleting the row.

Run ``--dry-run`` first to see exactly what would go.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from apps.storage import s3
from apps.storage.reconcile import delete_orphans


class Command(BaseCommand):
    help = "Delete bucket objects that no database row refers to (destructive)."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--min-age-hours",
            type=int,
            default=24,
            help="Only delete objects older than this (protects uploads in progress).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List what would be deleted; delete nothing.",
        )

    def handle(self, *args, min_age_hours: int = 24, dry_run: bool = False, **options) -> None:
        try:
            deleted, skipped, report = delete_orphans(min_age_hours=min_age_hours, dry_run=dry_run)
        except s3.ObjectStorageError as exc:
            raise CommandError(str(exc)) from exc

        verb = "Would delete" if dry_run else "Deleted"
        for key in deleted:
            self.stdout.write(f"{verb}: {key}")
        for key in skipped:
            self.stdout.write(f"Skipped (not a recognised object key): {key}")

        self.stdout.write(
            f"{len(deleted)} orphan object(s) {'to delete' if dry_run else 'deleted'}, "
            f"{len(skipped)} skipped, older than {min_age_hours}h."
        )
        if report.missing:
            self.stdout.write(
                self.style.WARNING(
                    f"{len(report.missing)} row(s) still reference a missing object — "
                    "not handled here; see `manage.py reconcile`."
                )
            )

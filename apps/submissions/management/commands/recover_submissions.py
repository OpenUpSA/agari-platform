"""Fail task rows whose worker died and re-queue submissions stuck validating."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.submissions.recovery import recover


class Command(BaseCommand):
    help = "Fail lost sequence tasks and re-queue submissions stuck in 'validating'."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run", action="store_true", help="Report what would change; change nothing."
        )

    def handle(self, *args, dry_run: bool = False, **options) -> None:
        report = recover(dry_run=dry_run)
        prefix = "Would mark" if dry_run else "Marked"
        self.stdout.write(f"{prefix} {len(report.failed_rows)} lost task row(s) failed")
        for label, items in (("re-queue", report.requeued), ("settle", report.settled)):
            verb = f"Would {label}" if dry_run else label.capitalize() + "d"
            self.stdout.write(f"{verb} {len(items)} stuck submission(s)")
            for item in items:
                self.stdout.write(f"  {item}")

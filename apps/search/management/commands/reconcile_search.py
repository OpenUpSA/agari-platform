"""Repair differences between the search index and the database."""

from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.search.reconcile import reconcile


class Command(BaseCommand):
    help = (
        "Compare the search index with the database: index missing and stale "
        "documents, delete orphaned ones."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run", action="store_true", help="Report the differences; change nothing."
        )

    def handle(self, *args, dry_run: bool = False, **options) -> None:
        if not settings.ELASTICSEARCH_URL:
            self.stdout.write("ELASTICSEARCH_URL is not set; nothing to reconcile.")
            return
        try:
            report = reconcile(dry_run=dry_run)
        except Exception as exc:
            raise CommandError(f"Reconciling the search index failed: {exc}") from exc

        verb = "would be" if dry_run else "were"
        self.stdout.write(f"Checked {report.checked} indexable isolate(s).")
        for kind, count, sample in (
            ("missing", report.missing_count, report.missing),
            ("stale", report.stale_count, report.stale),
            ("orphaned", report.orphaned_count, report.orphaned),
        ):
            action = {"missing": "indexed", "stale": "re-indexed", "orphaned": "deleted"}[kind]
            self.stdout.write(f"{count} {kind} document(s) {verb} {action}.")
            if sample:
                self.stdout.write("  e.g. " + ", ".join(sample))
        if report.drift:
            # Drift means a sync was missed: worth a look even though it is now
            # repaired. The style makes it stand out in the CronJob's log.
            self.stdout.write(
                self.style.WARNING(f"Search index drift: {report.drift} document(s).")
            )
        else:
            self.stdout.write(self.style.SUCCESS("Search index matches the database."))

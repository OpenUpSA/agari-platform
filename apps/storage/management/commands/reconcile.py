"""Nightly safety net across all three stores, reported by side.

Run by the chart's CronJob, and by hand with ``manage.py reconcile``.

* **Elasticsearch** is derived data, so it is *repaired* in place (unless
  ``--dry-run``): missing and stale documents re-indexed, orphaned ones
  deleted. Deleting a search document loses nothing.
* **MinIO** and **Postgres** drift is *reported only*. Removing orphaned bucket
  objects is the separate, deliberate ``manage.py delete_orphans``; a row that
  points at a missing object is lost primary data for a human to restore.

A failure on one side does not stop the other: both run, and the command exits
non-zero if either failed.
"""

from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.search.reconcile import reconcile as reconcile_search
from apps.storage.reconcile import reconcile_storage

SAMPLE = 10


class Command(BaseCommand):
    help = "Repair the search index and report object-storage drift, by side."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report every side; repair nothing.",
        )
        parser.add_argument(
            "--min-age-hours",
            type=int,
            default=24,
            help="Ignore bucket objects younger than this when finding orphans.",
        )

    def handle(self, *args, dry_run: bool = False, min_age_hours: int = 24, **options) -> None:
        failures: list[str] = []

        es = None
        if settings.ELASTICSEARCH_URL:
            try:
                es = reconcile_search(dry_run=dry_run)
            except Exception as exc:  # noqa: BLE001 - reported, then re-raised below
                failures.append(f"Elasticsearch: {exc}")
        else:
            self.stdout.write("Elasticsearch: not configured; skipped.")

        storage = None
        try:
            storage = reconcile_storage(min_age_hours=min_age_hours)
        except Exception as exc:  # noqa: BLE001 - reported, then re-raised below
            failures.append(f"storage: {exc}")

        self.stdout.write("Drift by side:")
        if es is not None:
            suffix = " (dry run, not repaired)" if dry_run else " (repaired)"
            self.stdout.write(
                f"  Elasticsearch : {es.missing_count} missing, {es.stale_count} stale, "
                f"{es.orphaned_count} orphan document(s){suffix if es.drift else ''}"
            )
        if storage is not None:
            self.stdout.write(
                f"  MinIO         : {len(storage.orphans)} orphan object(s) with no database row"
            )
            for key, modified in storage.orphans[:SAMPLE]:
                self.stdout.write(f"                    {key}\t{modified.isoformat()}")
            self.stdout.write(
                f"  Postgres      : {len(storage.missing)} row(s) reference an object "
                f"missing from the bucket"
            )
            for key in storage.missing[:SAMPLE]:
                self.stdout.write(f"                    {key}")
            if storage.orphans:
                self.stdout.write(
                    "  MinIO orphans are report-only; run `manage.py delete_orphans` to remove them."
                )
            if storage.missing:
                self.stdout.write(
                    self.style.WARNING(
                        "  Missing blobs are lost primary data — restore from backup; "
                        "nothing here deletes a row."
                    )
                )

        if failures:
            raise CommandError("; ".join(failures))

        drift = (es.drift if es else 0) + (storage.drift if storage else 0)
        if drift:
            self.stdout.write(self.style.WARNING(f"Total drift: {drift}. A sync was missed."))
        else:
            self.stdout.write(self.style.SUCCESS("All stores match the database."))

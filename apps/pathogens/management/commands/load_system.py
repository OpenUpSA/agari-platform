"""``manage.py load_system``: the system reference data a deployment needs.

Unlike the fixture seeds (``seed_dev_data``, ``seed_uat_data``) this is not
test data — it is what makes a migrated database usable at all: pathogens
selectable in the SPA, schemas validating uploads, the isolate index present so
dashboards answer instead of 503-ing.

So it never refuses to run in production, ships its own input (the schemas in
``agari-platform/schemas``), and is called from the deploy path: the Helm
migrate Job and Compose's migrate service both run it straight after
``migrate``. Idempotent — run it as often as you like.
"""

from __future__ import annotations

import os

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.pathogens.system_seed import (
    PACKAGED_SCHEMAS_DIR,
    ensure_search_index,
    load_pathogens,
)

__all__ = ["Command"]


class Command(BaseCommand):
    help = (
        "Seed the system reference data every deployment needs: one pathogen "
        "per schema in --schemas-dir (default: the schemas shipped with the "
        "image) plus the isolate search index. Idempotent; always safe to run."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--schemas-dir",
            default=os.environ.get("AGARI_SEED_SCHEMAS_DIR", "") or str(PACKAGED_SCHEMAS_DIR),
            help=(
                "Directory of per-pathogen JSON schemas. Defaults to "
                "AGARI_SEED_SCHEMAS_DIR, else the schemas shipped with the image."
            ),
        )
        parser.add_argument(
            "--skip-index",
            action="store_true",
            help="Do not create the isolate search index (schemas only).",
        )

    def handle(self, *args, **options) -> None:
        schemas_dir = options["schemas_dir"]
        if not schemas_dir:
            # Only reachable by an explicit `--schemas-dir ""`.
            raise CommandError("No --schemas-dir given (empty string)")

        pathogens = load_pathogens(
            schemas_dir, out=self.stdout.write
        )

        index = "skipped" if options["skip_index"] else (
            "created" if ensure_search_index() else "unavailable"
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded {len(pathogens)} pathogens with their schemas "
                f"(search index: {index})."
            )
        )

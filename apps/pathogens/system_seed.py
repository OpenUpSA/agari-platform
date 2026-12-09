"""System reference data every deployment needs: pathogens and their schemas.

The schema JSON ships inside the platform image (``agari-platform/schemas`` —
synced from ``agari-stack/schemas``; see ``schemas/README.md``), so nothing
outside the container is needed to make a freshly migrated database usable:
pathogens selectable, submissions validated.

``manage.py load_system`` runs this from the deploy path (the migrate Job and
Compose's migrate service). The optional fixture seeds ``seed_dev_data`` and
``seed_uat_data`` call :func:`load_pathogens` too, so a fixture run can never
leave a stale schema behind — a plain ``get_or_create`` would keep the first
copy forever, which is how a corrected schema JSON stops reaching a database.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

from django.core.management.base import CommandError

from .models import Pathogen, Schema, with_column_order

logger = logging.getLogger(__name__)

__all__ = [
    "DESCRIPTION",
    "PACKAGED_SCHEMAS_DIR",
    "PATHOGENS",
    "ensure_search_index",
    "load_pathogens",
]

#: Where the schemas that ship with the image live. ``parents[2]``:
#: ``apps/pathogens/system_seed.py`` → ``apps/pathogens`` → ``apps`` → repo root.
PACKAGED_SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "schemas"

DESCRIPTION = "Ships with the platform (manage.py load_system)."

#: ``{schema file stem: (pathogen name, scientific name)}`` - the names double
#: as the SPA's ``getPathogenTypeFromId`` keys, so keep them matching. Every
#: entry needs a ``<stem>.json`` in the schemas directory.
PATHOGENS: dict[str, tuple[str, str]] = {
    "cholera": ("Cholera", "Vibrio cholerae"),
    "ecoli": ("Escherichia coli", "Escherichia coli"),
    "klebsiella": ("Klebsiella pneumoniae", "Klebsiella pneumoniae"),
    "malariaHuman": ("Malaria (human)", "Plasmodium falciparum"),
    "malariaVector": ("Malaria (vector)", "Anopheles gambiae"),
    "mpox": ("Mpox", "Monkeypox virus"),
    "sarscov": ("COVID-19", "Severe acute respiratory syndrome coronavirus 2"),
}


def load_pathogens(
    schemas_dir: str | Path,
    *,
    description: str = DESCRIPTION,
    out: Callable[[str], None] | None = None,
) -> dict[str, Pathogen]:
    """Upsert every pathogen in :data:`PATHOGENS` with its schema from ``schemas_dir``.

    Returns ``{stem: pathogen}``. Three things a plain ``get_or_create`` cannot
    do, and this must: a schema whose JSON changed is rewritten in place (an
    existing database would keep the stale copy forever), a soft-deleted
    pathogen fails loudly instead of hitting the unique constraint or silently
    resurrecting, and a missing file aborts the whole run — a system seeded with
    6 of 7 pathogens is worse than one that refused.

    Raises ``CommandError`` for all three, so callers (management commands)
    report them as command failures.
    """
    schemas_dir = Path(schemas_dir)
    if not schemas_dir.is_dir():
        raise CommandError(f"--schemas-dir {schemas_dir} is not a directory")

    loaded: dict[str, Pathogen] = {}
    for stem, (name, scientific_name) in PATHOGENS.items():
        schema_file = schemas_dir / f"{stem}.json"
        if not schema_file.is_file():
            raise CommandError(f"{schema_file} not found in {schemas_dir}")
        document = json.loads(schema_file.read_text())

        tombstone = Pathogen.all_objects.filter(name=name).first()
        if tombstone is not None and tombstone.deleted_at is not None:
            raise CommandError(f"pathogen {name!r} is soft-deleted; restore it before seeding")

        pathogen, created = Pathogen.objects.get_or_create(
            name=name,
            defaults={
                "scientific_name": scientific_name,
                "description": description,
            },
        )
        if created and out is not None:
            out(f"  pathogen: {name}")

        # Compare with the column order included: the stored copy carries it,
        # and a stored copy without it (saved before the key existed) has lost
        # its order in jsonb, so it is re-saved from the file.
        document = with_column_order(document)
        schema = _current_schema(pathogen, stem)
        if schema is None:
            schema = Schema.objects.create(
                pathogen=pathogen, name=stem, schema=document, description=description
            )
            if out is not None:
                out(f"  schema: {stem} v{schema.version}")
        elif schema.schema != document:
            schema.schema = document
            # version stays put: it is a per-pathogen sequence number, and the
            # JSON is what the column stores — the correction is the same row.
            schema.save(update_fields=["schema", "updated_at"])
            if out is not None:
                out(f"  schema updated: {stem} v{schema.version}")

        if pathogen.schema_id != schema.id:
            pathogen.schema = schema
            pathogen.save(update_fields=["schema"])

        loaded[stem] = pathogen
    return loaded


def _current_schema(pathogen: Pathogen, stem: str) -> Schema | None:
    """The live schema to compare/update: what the pathogen points at when it
    is still current, else the newest live row for this stem."""
    current = pathogen.schema
    if current is not None and current.name == stem and current.deleted_at is None:
        return current
    return Schema.objects.filter(pathogen=pathogen, name=stem).order_by("-version").first()


def ensure_search_index() -> bool:
    """Create the isolate index when it is missing, best-effort.

    Dashboards search the index directly, so a system without it answers 503
    instead of "no data". Never raises: no cluster configured (dev, tests) or an
    unreachable one (Elasticsearch still starting) is reported as ``False`` —
    the schemas must not fail to load because of it. The field mapping comes
    from the cluster's index template, which the chart also applies to indices
    that already exist.
    """
    from apps.search.backend import get_backend

    try:
        return get_backend().ensure_index()
    except Exception:  # pragma: no cover - defensive
        logger.warning("could not ensure the search index exists", exc_info=True)
        return False

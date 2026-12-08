"""Pathogen and submission-schema reference data.

Legacy schema (``agari-folio/migrations/v1.sql``)::

    pathogens(id, name UNIQUE, scientific_name, description, schema_id -> schemas.id,
              created_at, updated_at, deleted_at)
    schemas(id, pathogen_id -> pathogens.id, name, version IDENTITY, schema JSONB,
            description, created_at, updated_at, deleted_at)

The two tables reference each other: a pathogen points at its *current* schema
while every schema belongs to a pathogen. Both sides are nullable so a pathogen
can exist before its first schema is registered.
"""

from __future__ import annotations

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import BaseModel


class Pathogen(BaseModel):
    """A species the platform accepts submissions for."""

    name = models.CharField(max_length=255, unique=True)
    scientific_name = models.CharField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    schema = models.ForeignKey(
        "pathogens.Schema",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="current_for_pathogens",
        help_text=_("The schema currently in force for new submissions."),
    )

    class Meta:
        verbose_name = _("pathogen")
        verbose_name_plural = _("pathogens")
        ordering = ("name",)

    def __str__(self) -> str:
        return self.name


#: Key under which a schema stores its column order. Postgres ``jsonb`` does
#: not keep object key order (it sorts keys by length), so the order of
#: ``properties`` is lost once a schema has been saved. A list keeps its order.
COLUMN_ORDER_KEY = "x-column-order"


def with_column_order(document: dict) -> dict:
    """Return ``document`` with ``x-column-order`` naming every property once.

    An existing order is kept, without names that are no longer properties.
    Missing properties are appended in the order the document lists them. Only
    a document that has not been through ``jsonb`` (a schema file, an API
    request) still lists them in their original order.
    """
    if not isinstance(document, dict):
        return document
    properties = document.get("properties")
    if not isinstance(properties, dict):
        return document
    current = document.get(COLUMN_ORDER_KEY)
    order = [name for name in current if name in properties] if isinstance(current, list) else []
    order = list(dict.fromkeys(order))
    order += [name for name in properties if name not in order]
    if current == order:
        return document
    return {**document, COLUMN_ORDER_KEY: order}


def column_order(document: dict | None) -> list[str]:
    """The schema's columns in template order."""
    document = with_column_order(document or {})
    order = document.get(COLUMN_ORDER_KEY)
    return list(order) if isinstance(order, list) else []


class Schema(BaseModel):
    """A versioned JSON Schema describing a submission TSV."""

    pathogen = models.ForeignKey(
        Pathogen,
        on_delete=models.PROTECT,
        related_name="schemas",
    )
    name = models.CharField(max_length=255)
    #: Monotonic per-table sequence number, mirroring the legacy IDENTITY column.
    version = models.PositiveIntegerField(editable=False, default=0)
    schema = models.JSONField(default=dict)
    description = models.TextField(blank=True, default="")

    class Meta:
        verbose_name = _("submission schema")
        verbose_name_plural = _("submission schemas")
        ordering = ("pathogen__name", "-version")
        constraints = [
            models.UniqueConstraint(
                fields=["pathogen", "name", "version"], name="unique_schema_version_per_pathogen"
            )
        ]

    def __str__(self) -> str:
        return f"{self.name} v{self.version}"

    def save(self, *args, **kwargs):
        if not self.version:
            last = (
                Schema.all_objects.filter(pathogen_id=self.pathogen_id)
                .order_by("-version")
                .values_list("version", flat=True)
                .first()
            )
            self.version = (last or 0) + 1
        self.schema = with_column_order(self.schema)
        super().save(*args, **kwargs)

    @property
    def field_count(self) -> int:
        properties = (self.schema or {}).get("properties") or {}
        return len(properties)

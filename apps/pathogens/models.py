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
        super().save(*args, **kwargs)

    @property
    def field_count(self) -> int:
        properties = (self.schema or {}).get("properties") or {}
        return len(properties)

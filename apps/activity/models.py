"""The ``logs`` table — the activity feed.

One row per user-visible event, exactly like the legacy schema:
``log_type``, ``resource_id``, ``log_entry``. The legacy app wrote free-text
``log_type`` values all over ``app.py``; the write side is now centralised in
:mod:`apps.activity.services` so every caller uses the same spelling.
"""

from __future__ import annotations

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.enums import ActivityType
from apps.core.models import UUIDModel

__all__ = ["ActivityLog", "ActivityLogQuerySet"]


class ActivityLogQuerySet(models.QuerySet):
    def for_resource(self, resource_id):
        return self.filter(resource_id=resource_id)

    def newest_first(self):
        return self.order_by("-created_at")


class ActivityLog(UUIDModel):
    #: Kept as free text (with the known values as choices) because the legacy
    #: rows contain values that are not in the enum and must keep rendering.
    log_type = models.CharField(max_length=50, choices=ActivityType.choices)
    resource_id = models.UUIDField(null=True, blank=True, db_index=True)
    log_entry = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)

    objects = ActivityLogQuerySet.as_manager()

    class Meta:
        verbose_name = _("activity log entry")
        verbose_name_plural = _("activity log")
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["log_type"], name="log_type_idx"),
            models.Index(fields=["resource_id", "-created_at"], name="log_resource_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.log_type} {self.resource_id} @ {self.created_at:%Y-%m-%d %H:%M:%S}"

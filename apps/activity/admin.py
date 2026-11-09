"""Unfold admin for the activity feed.

Read-only by design: the feed is an append-only audit trail written by
:mod:`apps.activity.services`, and an editable audit trail is not an audit
trail. Filters mirror the questions operators actually ask — "what happened to
this project", "what did this person do", "what happened last week".
"""

from __future__ import annotations

import json

from django.contrib import admin
from django.utils.html import format_html
from unfold.admin import ModelAdmin
from unfold.contrib.filters.admin import ChoicesDropdownFilter, RangeDateFilter
from unfold.decorators import display

from .models import ActivityLog


@admin.register(ActivityLog)
class ActivityLogAdmin(ModelAdmin):
    list_display = ("created_at", "log_type_badge", "resource_id", "summary")
    list_filter = (
        ("log_type", ChoicesDropdownFilter),
        ("created_at", RangeDateFilter),
    )
    search_fields = ("log_type", "resource_id", "log_entry")
    ordering = ("-created_at",)
    date_hierarchy = "created_at"
    list_per_page = 50
    readonly_fields = ("id", "log_type", "resource_id", "log_entry_pretty", "created_at")

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    def get_fields(self, request, obj=None):
        return list(self.readonly_fields)

    @display(description="Event", ordering="log_type", label=True)
    def log_type_badge(self, obj):
        return obj.log_type, "info"

    @display(description="Payload")
    def summary(self, obj):
        payload = _payload(obj.log_entry)
        if payload is None:
            return obj.log_entry[:120]
        return ", ".join(f"{key}={_short(value)}" for key, value in payload.items())

    @display(description="Entry")
    def log_entry_pretty(self, obj):
        payload = _payload(obj.log_entry)
        if payload is None:
            return obj.log_entry or "—"
        return format_html("<pre>{}</pre>", json.dumps(payload, indent=2, ensure_ascii=False))


def _payload(log_entry: str):
    """The entry is JSON text, but legacy rows are free text."""
    try:
        value = json.loads(log_entry)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _short(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 40 else f"{text[:37]}..."

"""Serialisers for the activity feed.

``log_entry`` is returned as the raw JSON *string* the column holds, because the
React client ``JSON.parse``s it itself. ``entry`` carries the same data already
parsed, so new callers do not have to.
"""

from __future__ import annotations

import json
from typing import Any

from rest_framework import serializers

from .models import ActivityLog


class ActivityLogSerializer(serializers.ModelSerializer):
    entry = serializers.SerializerMethodField()

    class Meta:
        model = ActivityLog
        fields = ("id", "log_type", "resource_id", "log_entry", "entry", "created_at")
        read_only_fields = fields

    def get_entry(self, obj: ActivityLog) -> dict[str, Any] | None:
        if not obj.log_entry:
            return None
        try:
            parsed = json.loads(obj.log_entry)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else {"value": parsed}

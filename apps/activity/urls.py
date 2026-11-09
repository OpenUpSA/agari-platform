"""``/activity-log/...`` URLs."""

from __future__ import annotations

from django.urls import path

from .views import ActivityLogView

app_name = "activity"

urlpatterns = [
    path("<uuid:resource_id>", ActivityLogView.as_view(), name="activity-log"),
]

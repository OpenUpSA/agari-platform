"""Submissions, isolates and uploaded files app configuration."""

from __future__ import annotations

from django.apps import AppConfig


class SubmissionsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.submissions"
    label = "submissions"
    verbose_name = "Submissions, isolates and uploaded files"

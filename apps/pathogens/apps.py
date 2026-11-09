"""Pathogens and submission schemas app configuration."""

from __future__ import annotations

from django.apps import AppConfig


class PathogensConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.pathogens"
    label = "pathogens"
    verbose_name = "Pathogens and submission schemas"

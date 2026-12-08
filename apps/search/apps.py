"""Elasticsearch backed search and indexing app configuration."""

from __future__ import annotations

from django.apps import AppConfig


class SearchConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.search"
    label = "search"
    verbose_name = "Elasticsearch backed search and indexing"

    def ready(self) -> None:
        from . import signals  # noqa: F401 - connects the receivers

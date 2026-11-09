"""Accounts and authentication app configuration."""

from __future__ import annotations

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    label = "accounts"
    verbose_name = "Accounts and authentication"

    def ready(self) -> None:
        # Importing registers the OpenAPI authentication scheme (drf-spectacular
        # only discovers extensions that have been imported).
        from . import schema  # noqa: F401

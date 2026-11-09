"""S3-compatible object storage integration app configuration."""

from __future__ import annotations

from django.apps import AppConfig


class StorageConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.storage"
    label = "storage"
    verbose_name = "S3-compatible object storage integration"

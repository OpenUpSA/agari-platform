"""Background job introspection for the admin API app configuration."""

from __future__ import annotations

from django.apps import AppConfig


class JobsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.jobs"
    label = "jobs"
    verbose_name = "Background job introspection for the admin API"

    def ready(self) -> None:
        from .admin import register_task_admin

        register_task_admin()

from __future__ import annotations

from django.apps import AppConfig
from django.db.models.signals import post_migrate


def sync_roles_after_migrate(sender, **kwargs) -> None:
    """Keep Django groups/permissions in step with the AGARI registry.

    Connected to ``post_migrate`` so ``manage.py migrate`` is always enough to
    make ``user.has_perm("core.<permission>")`` truthful.
    """
    from .roles import sync_roles

    try:
        sync_roles()
    except Exception:  # pragma: no cover - never break migrate because of this
        import logging

        logging.getLogger(__name__).exception("sync_roles failed after migrate")


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    label = "core"
    verbose_name = "Core"

    def ready(self) -> None:
        from . import checks  # noqa: F401  (registers system checks)

        post_migrate.connect(
            sync_roles_after_migrate,
            sender=self,
            dispatch_uid="apps.core.sync_roles_after_migrate",
        )

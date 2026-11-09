"""Abstract base models reused by every domain app."""

from __future__ import annotations

import uuid

from django.db import models
from django.utils import timezone


class UUIDModel(models.Model):
    """Primary key is a UUID, matching the identifiers the legacy API emitted."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)
    updated_at = models.DateTimeField(auto_now=True, editable=False)

    class Meta:
        abstract = True


class SoftDeleteQuerySet(models.QuerySet):
    def alive(self) -> SoftDeleteQuerySet:
        return self.filter(deleted_at__isnull=True)

    def dead(self) -> SoftDeleteQuerySet:
        return self.filter(deleted_at__isnull=False)

    def delete(self) -> tuple[int, dict[str, int]]:
        """Soft delete: never issues a SQL DELETE."""
        return self.update(deleted_at=timezone.now()), {}

    def hard_delete(self) -> tuple[int, dict[str, int]]:
        return super().delete()

    def restore(self) -> int:
        return self.update(deleted_at=None)


class SoftDeleteManager(models.Manager.from_queryset(SoftDeleteQuerySet)):
    """Default manager that hides soft-deleted rows.

    ``all_objects`` on the concrete model exposes everything, including rows the
    ``deleted=true`` query parameter asks for.
    """

    def get_queryset(self) -> SoftDeleteQuerySet:
        return super().get_queryset().filter(deleted_at__isnull=True)


class SoftDeleteModel(models.Model):
    deleted_at = models.DateTimeField(null=True, blank=True, default=None, db_index=True)

    objects = SoftDeleteManager()
    all_objects = SoftDeleteQuerySet.as_manager()

    class Meta:
        abstract = True

    def delete(self, using: str | None = None, keep_parents: bool = False):
        """Soft delete this instance (and any soft-deletable parents)."""
        self.deleted_at = timezone.now()
        self.save(update_fields=["deleted_at"])

    def hard_delete(self, using: str | None = None, keep_parents: bool = False):
        return super().delete(using=using, keep_parents=keep_parents)

    def restore(self) -> None:
        self.deleted_at = None
        self.save(update_fields=["deleted_at"])

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None


class BaseModel(UUIDModel, TimeStampedModel, SoftDeleteModel):
    """UUID primary key + timestamps + soft delete. The default for domain models."""

    class Meta:
        abstract = True


class RoleDefinition(TimeStampedModel):
    """A role from the AGARI registry, mirrored into the database for administration.

    The registry in :mod:`apps.core.permissions` remains the source of truth —
    ``manage.py sync_roles`` reconciles these rows (and the matching Django
    ``Group``) with it after every migrate. Keeping a row per role is what lets
    the Unfold admin present the roles for review.
    """

    key = models.CharField(
        max_length=64,
        unique=True,
        help_text="Legacy role identifier, e.g. agari-org-owner. Also the Django group name.",
    )
    name = models.CharField(max_length=128)
    description = models.TextField(blank=True)
    scope = models.CharField(max_length=16, default="global")
    is_system = models.BooleanField(
        default=False, help_text="System roles bypass scope checks and cannot be edited."
    )
    group = models.OneToOneField(
        "auth.Group",
        on_delete=models.PROTECT,
        related_name="role_definition",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ("scope", "key")
        verbose_name = "role"
        verbose_name_plural = "roles"

    def __str__(self) -> str:
        return self.key


class PermissionDefinition(TimeStampedModel):
    """A permission from the AGARI registry.

    ``name`` is the exact string used by ``require_permission`` in the legacy
    app and by the frontend. The attached Django ``Permission`` row (same
    codename, content type = this model) makes ``user.has_perm("core.create_project")``
    work the way Django expects.
    """

    name = models.CharField(max_length=64, unique=True)
    scope = models.CharField(max_length=16, default="global")
    description = models.TextField(blank=True)
    django_permission = models.OneToOneField(
        "auth.Permission",
        on_delete=models.SET_NULL,
        related_name="permission_definition",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ("name",)
        verbose_name = "permission"
        verbose_name_plural = "permissions"

    def __str__(self) -> str:
        return self.name

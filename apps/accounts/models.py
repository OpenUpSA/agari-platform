"""The AGARI user model.

Field names (``name``, ``surname``, ``title``, ``bio``, ``preferences``,
``accepted_terms``) are the keys ``/info/whoami`` and ``PUT /users/<id>``
expose to the frontend; ``first_name`` and ``last_name`` remain as aliases for
Django's admin and tooling.

Authentication is by email. ``username`` still exists (defaulting to the email
address) and is used as the ``preferred_username`` claim.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import UUIDModel

if TYPE_CHECKING:  # pragma: no cover
    pass


class UserQuerySet(models.QuerySet["User"]):
    def alive(self) -> UserQuerySet:
        return self.filter(deleted_at__isnull=True)

    def dead(self) -> UserQuerySet:
        return self.filter(deleted_at__isnull=False)

    def delete(self):
        return self.update(deleted_at=timezone.now(), is_active=False), {}

    def hard_delete(self):
        return super().delete()

    def restore(self) -> int:
        return self.update(deleted_at=None)


class UserManager(BaseUserManager.from_queryset(UserQuerySet)):  # type: ignore[misc]
    use_in_migrations = True

    def get_queryset(self) -> UserQuerySet:
        return super().get_queryset().filter(deleted_at__isnull=True)

    def _create_user(self, email: str, password: str | None, **extra: Any) -> User:
        if not email:
            raise ValueError("The email address is required")
        email = self.normalize_email(email).lower()
        extra.setdefault("username", email)
        user = self.model(email=email, **extra)
        user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_user(self, email: str, password: str | None = None, **extra: Any) -> User:
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email: str, password: str | None = None, **extra: Any) -> User:
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        extra.setdefault("accepted_terms", True)
        if extra.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")
        return self._create_user(email, password, **extra)


class User(UUIDModel, AbstractBaseUser, PermissionsMixin):
    """Platform account. Identified by email, soft-deleted by default."""

    # AGARI has no passwords: sign-in is only by a one-time emailed link. Any
    # code path that tries to set one (createsuperuser, an admin form, a
    # fixture) leaves the account with an unusable password instead, and no
    # password ever checks out.
    def set_password(self, raw_password: str | None) -> None:
        self.set_unusable_password()

    def check_password(self, raw_password: str | None) -> bool:
        return False

    def save(self, *args, **kwargs) -> None:
        # A row created without going through the manager (get_or_create,
        # fixtures, the admin) would otherwise store "", and Django counts ""
        # as a usable password.
        if not self.password:
            self.set_unusable_password()
        super().save(*args, **kwargs)

    email = models.EmailField(_("email address"), unique=True, db_index=True)
    username = models.CharField(
        _("username"),
        max_length=254,
        unique=True,
        db_index=True,
        help_text=_("Defaults to the email address. Emitted as preferred_username."),
    )

    name = models.CharField(_("name"), max_length=150, blank=True)
    surname = models.CharField(_("surname"), max_length=150, blank=True)
    title = models.CharField(max_length=64, blank=True)
    bio = models.TextField(blank=True)
    preferences = models.JSONField(default=dict, blank=True)
    #: Free-form Keycloak-compatible attributes (e.g. extra project-* claims).
    attributes = models.JSONField(default=dict, blank=True)
    accepted_terms = models.BooleanField(default=False)
    accepted_governance = models.BooleanField(default=False)

    primary_organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="primary_members",
        help_text=_("Default organisation, used when creating new projects."),
    )

    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(
        default=False, help_text=_("Can sign in to the administration site.")
    )
    date_joined = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True, default=None, db_index=True)

    objects = UserManager()
    all_objects = UserQuerySet.as_manager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []

    class Meta:
        ordering = ("name", "surname", "email")
        verbose_name = _("user")
        verbose_name_plural = _("users")

    def __str__(self) -> str:
        return self.email

    # -- legacy aliases -----------------------------------------------------

    @property
    def first_name(self) -> str:
        return self.name

    @first_name.setter
    def first_name(self, value: str) -> None:
        self.name = value

    @property
    def last_name(self) -> str:
        return self.surname

    @last_name.setter
    def last_name(self, value: str) -> None:
        self.surname = value

    @property
    def full_name(self) -> str:
        return " ".join(part for part in (self.name, self.surname) if part).strip()

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    # -- authorisation ------------------------------------------------------

    @property
    def is_system_admin(self) -> bool:
        """Superusers, plus anyone in the ``system-admin`` group.

        ``sync_roles`` grants that group every registry permission, so the
        ``has_perm`` lookup is the single source of truth.
        """
        if self.is_superuser:
            return True
        if not self.is_active:
            return False
        return self.has_perm("core.system_admin_access")

    def organisation_ids(self) -> list[str]:
        """Organisation ids the user belongs to, primary organisation first."""
        member_ids = list(
            self.organisation_memberships.filter(deleted_at__isnull=True).values_list(
                "organisation_id", flat=True
            )
        )
        ids = [str(pk) for pk in member_ids]
        if self.primary_organisation_id:
            primary = str(self.primary_organisation_id)
            ids = [primary, *(pk for pk in ids if pk != primary)]
        return ids

    def delete(self, using: str | None = None, keep_parents: bool = False):  # type: ignore[override]
        """Soft delete: deactivate and stamp ``deleted_at``."""
        self.is_active = False
        self.deleted_at = timezone.now()
        self.save(update_fields=["is_active", "deleted_at"])

    def hard_delete(self, using: str | None = None, keep_parents: bool = False):
        return super().delete(using=using, keep_parents=keep_parents)

    def restore(self) -> None:
        self.deleted_at = None
        self.is_active = True
        self.save(update_fields=["deleted_at", "is_active"])

    def record_seen(self) -> None:
        User.all_objects.filter(pk=self.pk).update(last_seen_at=timezone.now())

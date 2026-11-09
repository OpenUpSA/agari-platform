"""Organisations and their memberships.

The legacy schema stored an organisation as a free-text ``organisation_id`` on
``projects`` and kept membership in Keycloak user attributes. Here membership is
a first-class row, which is what makes scoped RBAC checks a database lookup
instead of a Keycloak admin round-trip.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.enums import OrgRole, Role, SharingPolicy
from apps.core.models import BaseModel, TimeStampedModel


class Organisation(BaseModel):
    name = models.CharField(max_length=255, unique=True)
    abbreviation = models.CharField(max_length=50, blank=True, default="")
    url = models.URLField(max_length=255, blank=True, default="")
    about = models.TextField(blank=True, default="")
    sharing_policy = models.CharField(
        max_length=20, choices=SharingPolicy.choices, default=SharingPolicy.PRIVATE
    )
    #: Convenience pointer to the current owner; ownership itself is the
    #: ``org-owner`` membership row, which is unique per organisation.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="owned_organisations",
    )

    class Meta:
        verbose_name = _("organisation")
        verbose_name_plural = _("organisations")
        ordering = ("name",)

    def __str__(self) -> str:
        return self.name

    @property
    def slug(self) -> str:
        """Stable, human-readable identifier used in exports and group names."""
        return self.name.lower().replace(" ", "-")

    def member_count(self) -> int:
        return self.memberships.filter(deleted_at__isnull=True).count()


class OrganisationMembershipQuerySet(models.QuerySet):
    def alive(self):
        return self.filter(deleted_at__isnull=True)

    def for_user(self, user):
        return self.alive().filter(user=user)


class OrganisationMembership(TimeStampedModel):
    """One user's role inside one organisation."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="organisation_memberships",
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(max_length=32, choices=OrgRole.choices, default=OrgRole.VIEWER)
    deleted_at = models.DateTimeField(null=True, blank=True, default=None, db_index=True)

    objects = OrganisationMembershipQuerySet.as_manager()

    class Meta:
        verbose_name = _("organisation membership")
        verbose_name_plural = _("organisation memberships")
        ordering = ("organisation__name", "user__email")
        constraints = [
            models.UniqueConstraint(
                fields=["user", "organisation"],
                condition=models.Q(deleted_at__isnull=True),
                name="unique_active_organisation_membership",
            )
        ]

    def __str__(self) -> str:
        return f"{self.user} @ {self.organisation} ({self.role})"

    def soft_delete(self) -> None:
        self.deleted_at = timezone.now()
        self.save(update_fields=["deleted_at"])

    @property
    def role_identifier(self) -> str:
        identifier = Role.from_org_role(self.role)
        return str(identifier) if identifier else ""

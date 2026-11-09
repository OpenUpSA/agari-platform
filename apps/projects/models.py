"""Projects and project memberships.

The legacy schema kept a project's owner as a ``user_id`` string and project
membership entirely in Keycloak attributes (``project-admin: ["<uuid>"]``).
Here both are ordinary foreign keys and rows, so an access check is a join
rather than a Keycloak admin API call.

Two deliberate changes from the legacy DDL:

* ``projects.name`` is **not** unique. The legacy table had no unique
  constraint on it either (only ``pathogens.name`` and ``organisations.name``
  were unique) even though the API tried to report a 409 on a duplicate key.
* ``projects.organisation_id`` is a real FK. It used to be a free-text column
  defaulting to the literal string ``default-org``.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.enums import Privacy, ProjectRole, Role
from apps.core.models import BaseModel, TimeStampedModel


class Project(BaseModel):
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="projects",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_projects",
        help_text=_("User who created the project (legacy ``projects.user_id``)."),
    )
    pathogen = models.ForeignKey(
        "pathogens.Pathogen",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="projects",
    )
    privacy = models.CharField(max_length=20, choices=Privacy.choices, default=Privacy.PUBLIC)

    class Meta:
        verbose_name = _("project")
        verbose_name_plural = _("projects")
        ordering = ("name",)
        indexes = [
            models.Index(fields=["privacy"], name="project_privacy_idx"),
            models.Index(fields=["pathogen"], name="project_pathogen_idx"),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def is_public(self) -> bool:
        return self.privacy == Privacy.PUBLIC

    @property
    def is_visible_to_anonymous(self) -> bool:
        """``public`` and ``semi-private`` projects are listable without a token."""
        return self.privacy in {Privacy.PUBLIC, Privacy.SEMI_PRIVATE}

    def member_count(self) -> int:
        return self.memberships.filter(deleted_at__isnull=True).count()


class ProjectMembershipQuerySet(models.QuerySet):
    def alive(self):
        return self.filter(deleted_at__isnull=True)

    def for_user(self, user):
        return self.alive().filter(user=user)


class ProjectMembership(TimeStampedModel):
    """A user's role inside one project.

    A user holds at most one active role per project, mirroring the Keycloak
    attribute model where ``project-admin``/``project-contributor``/
    ``project-viewer`` were mutually exclusive.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="project_memberships",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(max_length=50, choices=ProjectRole.choices)
    deleted_at = models.DateTimeField(null=True, blank=True, default=None, db_index=True)

    objects = ProjectMembershipQuerySet.as_manager()

    class Meta:
        verbose_name = _("project membership")
        verbose_name_plural = _("project memberships")
        ordering = ("project__name", "user__email")
        constraints = [
            models.UniqueConstraint(
                fields=["user", "project"],
                condition=models.Q(deleted_at__isnull=True),
                name="unique_active_project_membership",
            )
        ]

    def __str__(self) -> str:
        return f"{self.user} — {self.role} on {self.project}"

    def soft_delete(self) -> None:
        self.deleted_at = timezone.now()
        self.save(update_fields=["deleted_at"])

    @property
    def role_identifier(self) -> str:
        """The ``attr-*`` role identifier this membership maps to."""
        return str(Role.from_project_role(self.role))

"""Project membership writes.

Keeping these out of the views matters for two reasons: the invite accept
endpoint (``apps.invites``) performs the exact same upsert, and the single-active
-role invariant is easier to reason about in one place.
"""

from __future__ import annotations

import logging

from django.db import transaction

from apps.accounts.models import User
from apps.core.enums import ProjectRole, Role

from .models import Project, ProjectMembership

logger = logging.getLogger(__name__)

__all__ = [
    "add_project_member",
    "project_role_identifier",
]


def project_role_identifier(role: str | None) -> str | None:
    """Map a stored membership role to the legacy role identifier."""
    identifier = Role.from_project_role(role) if role else None
    return str(identifier) if identifier else None


@transaction.atomic
def add_project_member(
    project: Project, user: User, role: str, *, invited_by: User | None = None
) -> ProjectMembership:
    """Give ``user`` ``role`` on ``project``, replacing any other active role.

    A user holds at most one role per project (the ``unique_active_project_membership``
    constraint), so this is an upsert rather than an insert.
    """
    if role not in {choice.value for choice in ProjectRole}:
        raise ValueError(f"Unknown project role: {role!r}")

    membership = (
        ProjectMembership.objects.select_for_update()
        .filter(project=project, user=user, deleted_at__isnull=True)
        .first()
    )
    if membership is not None:
        if membership.role != role:
            membership.role = role
            membership.save(update_fields=["role", "updated_at"])
            logger.info(
                "project.member.role_changed project=%s user=%s role=%s by=%s",
                project.pk,
                user.pk,
                role,
                invited_by or "system",
            )
        return membership

    membership = ProjectMembership.objects.create(project=project, user=user, role=role)
    logger.info(
        "project.member.added project=%s user=%s role=%s by=%s",
        project.pk,
        user.pk,
        role,
        invited_by or "system",
    )
    return membership

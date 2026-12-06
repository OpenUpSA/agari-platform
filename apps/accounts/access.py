"""Who may see or change another person's account.

An account is not owned by any one organisation: a person can belong to
several, and disabling, deleting or editing them changes their account
everywhere. So the registry's ``view_users`` / ``manage_users`` are checked
against the *target's* organisations, not "any organisation the caller
administers" (which is what the engine answers when no resource is given):

* **view** — the caller holds ``view_users`` in at least one organisation the
  person belongs to;
* **manage** (edit, disable, enable, delete) — the caller holds
  ``manage_users`` in *every* organisation the person belongs to, is an owner
  wherever the person is an owner, and the person is not a system
  administrator. An account that belongs to no organisation can only be
  managed by a system administrator.

System administrators may do all of it. A person's organisations include the
organisations of the projects they are a member of.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rest_framework import status
from rest_framework.response import Response

from apps.core.enums import OrgRole
from apps.core.rbac import PermissionEngine

__all__ = [
    "ORG_ADMIN_EDITABLE_FIELDS",
    "UserAccess",
    "can_manage_user",
    "can_view_user",
    "organisation_roles_of",
]

#: Profile fields an organisation owner/admin may change on someone else's
#: account. Everything else (email, staff flag, active flag, attributes,
#: primary organisation, consent flags) is the person's own or a system
#: administrator's to change: changing someone's email to an address you read
#: is an account takeover.
ORG_ADMIN_EDITABLE_FIELDS: frozenset[str] = frozenset({"name", "surname", "title", "bio"})


@dataclass(frozen=True)
class UserAccess:
    granted: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.granted

    def denied_response(self) -> Response:
        return Response({"error": self.reason}, status=status.HTTP_403_FORBIDDEN)


_GRANTED = UserAccess(True)


def organisation_roles_of(user: Any) -> dict[str, set[str]]:
    """``{organisation_id: {membership role, ...}}`` for every live membership.

    Project memberships count too: a project member belongs to the project's
    organisation even without an organisation membership row.
    """
    roles: dict[str, set[str]] = {}
    for org_id, role in user.organisation_memberships.filter(deleted_at__isnull=True).values_list(
        "organisation_id", "role"
    ):
        roles.setdefault(str(org_id), set()).add(role)
    for org_id in user.project_memberships.filter(
        deleted_at__isnull=True, project__organisation__isnull=False
    ).values_list("project__organisation_id", flat=True):
        roles.setdefault(str(org_id), set())
    return roles


def can_view_user(actor: Any, target: Any) -> UserAccess:
    if actor.is_system_admin or str(actor.pk) == str(target.pk):
        return _GRANTED
    engine = PermissionEngine(actor)
    for org_id in organisation_roles_of(target):
        if engine.check("view_users", organisation=org_id).granted:
            return _GRANTED
    return UserAccess(False, "You can only see accounts in an organisation you administer.")


def can_manage_user(actor: Any, target: Any) -> UserAccess:
    if actor.is_system_admin:
        return _GRANTED
    if target.is_system_admin:
        return UserAccess(
            False, "Only a system administrator can change a system administrator's account."
        )
    target_orgs = organisation_roles_of(target)
    if not target_orgs:
        return UserAccess(
            False,
            "Only a system administrator can change an account that belongs to no organisation.",
        )
    engine = PermissionEngine(actor)
    for org_id, roles in target_orgs.items():
        if not engine.check("manage_users", organisation=org_id).granted:
            return UserAccess(
                False,
                "This account belongs to an organisation you do not administer, so only a "
                "system administrator can change it.",
            )
        if OrgRole.OWNER in roles and OrgRole.OWNER not in engine.org_roles.get(org_id, set()):
            return UserAccess(False, "Only an owner can change another owner's account.")
    return _GRANTED

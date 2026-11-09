"""The AGARI permission registry.

This is a **verbatim** port of ``agari-folio/permissions.py``. Permission names
and the role identifiers used in their role lists are part of the public API
contract: ``GET /info/permissions`` returns this mapping as-is and the React
client keys off these exact strings. Do not rename anything here without a
coordinated frontend release.

An empty role list means "no roles required", i.e. the permission is held by
anonymous callers as well (see ``view_pathogens`` / ``view_projects``).

One role is a platform addition rather than a port: ``agari-service-account``,
which a ``client_credentials`` token holds and which exists so a machine client
can mint a sign-in link (``create_user``) without being an administrator. See
``docs/deviations.md``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from types import MappingProxyType

from .enums import ORG_ROLE_KEYS, PROJECT_ROLE_KEYS, Role

PERMISSIONS: Mapping[str, tuple[Role, ...]] = MappingProxyType(
    {
        # System admin
        "system_admin_access": (Role.SYSTEM_ADMIN,),
        # User management
        "create_user": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN, Role.SERVICE_ACCOUNT),
        "manage_users": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN),
        "view_users": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN),
        # Organisation management
        "create_org": (Role.SYSTEM_ADMIN,),
        "delete_org": (Role.SYSTEM_ADMIN,),
        "manage_org_settings": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN),
        # Organisation members management
        "add_org_members": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN),
        "remove_org_members": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN),
        "change_org_member_roles": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN),
        "view_org_members": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN),
        "change_org_owner": (Role.SYSTEM_ADMIN, Role.ORG_OWNER),
        # Pathogen management
        "create_pathogen": (Role.SYSTEM_ADMIN,),
        "edit_pathogen": (Role.SYSTEM_ADMIN,),
        "delete_pathogen": (Role.SYSTEM_ADMIN,),
        "view_pathogens": (),
        # Project management
        "create_project": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN),
        "edit_projects": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN),
        "delete_projects": (Role.SYSTEM_ADMIN, Role.ORG_OWNER, Role.ORG_ADMIN),
        "view_projects": (),
        "view_project_users": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.PROJECT_ADMIN,
        ),
        "manage_project_users": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.PROJECT_ADMIN,
        ),
        "view_project_submissions": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.ORG_VIEWER,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
            Role.PROJECT_VIEWER,
        ),
        # Study management
        "view_studies": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.ORG_CONTRIBUTOR,
            Role.ORG_VIEWER,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
            Role.PROJECT_VIEWER,
        ),
        "create_study": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
        ),
        "edit_study": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
        ),
        "delete_study": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
        ),
        "list_study_users": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.PROJECT_ADMIN,
        ),
        "manage_study_users": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.PROJECT_ADMIN,
        ),
        "submit_to_study": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.ORG_CONTRIBUTOR,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
        ),
        "upload_analysis": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.ORG_CONTRIBUTOR,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
        ),
        "upload_submission": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.ORG_CONTRIBUTOR,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
        ),
        "publish_submission": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.ORG_CONTRIBUTOR,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
        ),
        "unpublish_submission": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.ORG_CONTRIBUTOR,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
        ),
        "download_isolates": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.ORG_CONTRIBUTOR,
            Role.ORG_VIEWER,
            Role.PROJECT_ADMIN,
            Role.PROJECT_CONTRIBUTOR,
            Role.PROJECT_VIEWER,
        ),
        # Other
        "view_activity_log": (
            Role.SYSTEM_ADMIN,
            Role.ORG_OWNER,
            Role.ORG_ADMIN,
            Role.PROJECT_ADMIN,
        ),
    }
)

PERMISSION_NAMES: tuple[str, ...] = tuple(PERMISSIONS)

#: Permissions with no role requirement. Held by everyone, including anonymous
#: callers, exactly as the legacy registry behaved.
PUBLIC_PERMISSIONS: frozenset[str] = frozenset(
    name for name, roles in PERMISSIONS.items() if not roles
)

#: Permissions that any authenticated user holds implicitly on a ``public``
#: resource. The legacy implementation special-cased exactly this one
#: permission; the set is kept at parity on purpose.
PUBLIC_RESOURCE_PERMISSIONS: frozenset[str] = frozenset({"view_project_submissions"})

# ---------------------------------------------------------------------------
# Scope derivation
# ---------------------------------------------------------------------------


class Scope(StrEnum):
    """Where a permission is evaluated."""

    GLOBAL = "global"
    ORGANISATION = "organisation"
    PROJECT = "project"


def scope_for_roles(role_keys: Iterable[str]) -> Scope:
    """Derive the evaluation scope from a set of role keys.

    Any project role in the list means the permission can be granted by project
    membership; otherwise org roles make it organisation scoped; global roles
    (and an empty list, i.e. a public permission) are evaluated site-wide.
    """
    keys = {str(key) for key in role_keys}
    if keys & PROJECT_ROLE_KEYS:
        return Scope.PROJECT
    if keys & ORG_ROLE_KEYS:
        return Scope.ORGANISATION
    return Scope.GLOBAL


def scope_for(permission: str) -> Scope:
    """Derive the evaluation scope of a permission from its registry role list."""
    return scope_for_roles(str(role) for role in PERMISSIONS.get(permission, ()))


def as_api_payload() -> dict[str, list[str]]:
    """The payload ``GET /info/permissions`` serves: the registry itself.

    A permission missing from the mapping cannot exist — callers that hold a
    stale name fall back to their own registry lookup rather than widening.
    """
    return {name: [str(role) for role in roles] for name, roles in PERMISSIONS.items()}

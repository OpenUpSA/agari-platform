"""The AGARI RBAC engine.

Design goals
------------
1. **A debuggable decision**: every check resolves to allow/deny plus a
   ``/info/permissions/check`` payload the client can render.
2. **Idiomatic Django**: roles are modelled as ordinary membership rows
   (``OrganisationMembership`` / ``ProjectMembership``), and the registry is
   mirrored into Django ``Permission`` +
   ``Group`` rows (see ``apps.core.management.commands.sync_roles``) so
   ``user.has_perm()``, the admin, and Unfold's sidebar gating all work the way
   Django expects. Global roles — including any custom role an administrator
   creates — are carried by group membership alone.
3. **One place to reason about access**: every DRF permission class and every
   template/admin gate funnels through :class:`PermissionEngine`.
4. **One place to define grants**: *which roles* grant a permission lives where
   *which permissions exist* lives — the registry in
   :mod:`apps.core.permissions`. Nothing can edit grants at runtime.

Evaluation order:

0. Undefined permission -> deny.
1. ``system-admin`` -> grant (bypasses every other check).
2. ``view_project_submissions`` on a ``public`` project -> grant to any
   authenticated user (implicit viewer).
3. **Global roles** -> a global role held through Django group membership grants
   site-wide, without an organisation or project to scope it to. Scoped roles
   (``agari-org-*`` / ``attr-project-*``) are never granted this way — their
   backing group is only a projection of the membership rows below.
4. Organisation roles -> the user must be a member of the *resource's*
   organisation. When no resource is in play (list endpoints) any org membership
   with the required role is enough.
5. Project roles -> the user must hold the required project role on the
   resource's project.
6. Otherwise deny.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from django.apps import apps

from .enums import (
    ORG_IDENTIFIER_TO_MEMBERSHIP,
    ORG_ROLE_KEYS,
    PROJECT_ROLE_KEYS,
    OrgRole,
    Privacy,
    ProjectRole,
    Role,
    SubmissionStatus,
)
from .permissions import (
    PERMISSIONS,
    PUBLIC_RESOURCE_PERMISSIONS,
    Scope,
    scope_for_roles,
)
from .roles import global_group_roles

__all__ = [
    "PermissionDecision",
    "PermissionEngine",
    "has_permission",
    "project_ids_for_user",
    "resolve_organisation",
    "resolve_project",
    "roles_for",
    "user_attributes",
]


class _HasPrimaryKey(Protocol):
    pk: Any


#: Registry org role identifier -> ``OrganisationMembership.role`` value.
_ORG_ROLE_TO_MEMBERSHIP: dict[str, str] = ORG_IDENTIFIER_TO_MEMBERSHIP


# ---------------------------------------------------------------------------
# Decision object
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    """The result of a permission check, plus the audit trail behind it."""

    permission: str
    granted: bool = False
    reason: str = ""
    granted_by: str | None = None
    required_roles: tuple[str, ...] = ()
    scope: Scope = Scope.GLOBAL
    checks_performed: tuple[str, ...] = ()
    attribute_checks: tuple[dict[str, Any], ...] = ()
    organisation_id: str | None = None
    project_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.granted

    def as_details(self) -> dict[str, Any]:
        """The ``access_details`` shape returned by ``/info/permissions/check``."""
        return {
            "permission_checked": self.permission,
            "checks_performed": list(self.checks_performed),
            "access_granted_by": self.granted_by,
            "reason": self.reason,
            "required_roles": [str(role) for role in self.required_roles],
            "attribute_checks": list(self.attribute_checks),
        }


# ---------------------------------------------------------------------------
# Object graph helpers
# ---------------------------------------------------------------------------

#: Attribute paths walked (in order) to find the organisation that owns an object.
_ORGANISATION_PATHS: tuple[str, ...] = (
    "organisation",
    "project.organisation",
    "submission.project.organisation",
    "project.submission.project.organisation",
    "submission_file.submission.project.organisation",
    "isolate.submission.project.organisation",
)

#: Attribute paths walked (in order) to find the project an object belongs to.
_PROJECT_PATHS: tuple[str, ...] = (
    "project",
    "submission.project",
    "submission_file.submission.project",
    "isolate.submission.project",
    "study.project",
)


def _resolve(obj: Any, paths: tuple[str, ...]) -> Any | None:
    if obj is None:
        return None
    for path in paths:
        target = obj
        for part in path.split("."):
            target = getattr(target, part, None)
            if target is None:
                break
        if target is not None:
            return target
    return None


def _is_instance_of(obj: Any, label: str) -> bool:
    """True when ``obj`` is an instance of the model with that ``app.Model`` label."""
    meta = getattr(obj, "_meta", None)
    return getattr(meta, "label_lower", None) == label


def resolve_organisation(obj: Any) -> Any | None:
    """Find the organisation a permission is being evaluated against.

    A passed-in ``Organisation`` *is* the scoped organisation, so it resolves to
    itself rather than being walked. This matters: without it, an admin of org A
    would satisfy ``manage_org_settings`` for org B because no organisation id
    would be attached to the check.
    """
    if _is_instance_of(obj, "organisations.organisation"):
        return obj
    return _resolve(obj, _ORGANISATION_PATHS)


def resolve_project(obj: Any) -> Any | None:
    """Find the project a permission is being evaluated against (see above)."""
    if _is_instance_of(obj, "projects.project"):
        return obj
    return _resolve(obj, _PROJECT_PATHS)


def _pk(value: Any) -> str | None:
    if value is None:
        return None
    pk = getattr(value, "pk", value)
    return None if pk is None else str(pk)


# ---------------------------------------------------------------------------
# Role/attribute projections (used by ``/info/whoami``)
# ---------------------------------------------------------------------------


def roles_for(user: Any, organisation: Any | None = None, project: Any | None = None) -> list[str]:
    """Every role identifier the user holds.

    With no scope given this returns the union across all memberships, which is
    what ``/info/whoami`` reports.
    """
    if not getattr(user, "is_authenticated", False):
        return []

    roles: list[str] = []
    if getattr(user, "is_system_admin", False):
        roles.append(str(Role.SYSTEM_ADMIN))

    OrganisationMembership = apps.get_model("organisations", "OrganisationMembership")  # noqa: N806
    org_qs = OrganisationMembership.objects.filter(user=user, deleted_at__isnull=True)
    if organisation is not None:
        org_qs = org_qs.filter(organisation=organisation)
    roles.extend(
        identifier
        for role in org_qs.values_list("role", flat=True).distinct()
        if (identifier := Role.from_org_role(role))
    )

    ProjectMembership = apps.get_model("projects", "ProjectMembership")  # noqa: N806
    project_qs = ProjectMembership.objects.filter(user=user, deleted_at__isnull=True)
    if project is not None:
        project_qs = project_qs.filter(project=project)
    roles.extend(
        str(Role.from_project_role(role))
        for role in project_qs.values_list("role", flat=True).distinct()
    )

    # Global roles are carried by Django groups rather than a membership table.
    # Sorted so administrator-created roles appear in a stable order after the
    # catalogue roles below.
    roles.extend(sorted(global_group_roles(user)))

    # Preserve registry ordering so the payload is stable across calls.
    ordered = {
        str(role): index
        for index, role in enumerate(
            [
                Role.SYSTEM_ADMIN,
                Role.ORG_OWNER,
                Role.ORG_ADMIN,
                Role.ORG_CONTRIBUTOR,
                Role.ORG_VIEWER,
                Role.PROJECT_ADMIN,
                Role.PROJECT_CONTRIBUTOR,
                Role.PROJECT_VIEWER,
            ]
        )
    }
    return sorted(dict.fromkeys(roles), key=lambda role: ordered.get(role, 99))


def project_ids_for_user(user: Any, role: ProjectRole | str) -> list[str]:
    """Project ids where ``user`` holds ``role``.

    Populates the ``project-admin``-style attributes that ``/info/whoami``
    returns.
    """
    if not getattr(user, "is_authenticated", False):
        return []
    ProjectMembership = apps.get_model("projects", "ProjectMembership")  # noqa: N806
    return [
        str(pk)
        for pk in ProjectMembership.objects.filter(
            user=user, role=ProjectRole(role), deleted_at__isnull=True
        )
        .order_by("project_id")
        .values_list("project_id", flat=True)
    ]


def user_attributes(user: Any) -> dict[str, list[str]]:
    """The ``attributes`` block of ``/info/whoami``."""
    return {
        "project-admin": project_ids_for_user(user, ProjectRole.ADMIN),
        "project-contributor": project_ids_for_user(user, ProjectRole.CONTRIBUTOR),
        "project-viewer": project_ids_for_user(user, ProjectRole.VIEWER),
    }


def _live_project_member_ids(user: Any) -> set[str]:
    ProjectMembership = apps.get_model("projects", "ProjectMembership")  # noqa: N806
    return {
        str(pk)
        for pk in ProjectMembership.objects.filter(user=user, deleted_at__isnull=True).values_list(
            "project_id", flat=True
        )
    }


def _projects_of_organisations(organisation_ids: list[Any]) -> set[str]:
    if not organisation_ids:
        return set()
    Project = apps.get_model("projects", "Project")  # noqa: N806
    return {
        str(pk)
        for pk in Project.objects.filter(
            organisation_id__in=organisation_ids, deleted_at__isnull=True
        ).values_list("pk", flat=True)
    }


def _organisation_ids_with_roles(user: Any, roles: list[str] | None) -> list[Any]:
    """Live memberships only, optionally limited to ``roles``.

    ``primary_organisation`` is deliberately not consulted: it is set when a
    person first joins and is never cleared, so it outlives the membership.
    """
    OrganisationMembership = apps.get_model(  # noqa: N806
        "organisations", "OrganisationMembership"
    )
    rows = OrganisationMembership.objects.filter(user=user, deleted_at__isnull=True)
    if roles is not None:
        rows = rows.filter(role__in=roles)
    return list(rows.values_list("organisation_id", flat=True))


def _all_project_ids() -> list[str]:
    Project = apps.get_model("projects", "Project")  # noqa: N806
    return [
        str(pk)
        for pk in Project.objects.filter(deleted_at__isnull=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    ]


#: Organisation roles that see every project their organisation owns.
#: ``org-partial`` is missing on purpose: it is the membership a project invite
#: adds so the organisation shows in the person's profile, and it grants only
#: the projects they were invited to.
ORG_WIDE_VISIBILITY_ROLES: tuple[str, ...] = (
    OrgRole.OWNER,
    OrgRole.ADMIN,
    OrgRole.CONTRIBUTOR,
    OrgRole.VIEWER,
)


def accessible_project_ids(user: Any) -> list[str]:
    """Projects ``user`` may see, as strings.

    The union of two sets:

    * projects the user is a member of, whatever their role;
    * projects belonging to an organisation where the user holds a full
      organisation role (owner, admin, contributor, viewer) — which is how an
      ``org-viewer`` sees everything their organisation owns. A partial member
      sees only the projects they belong to.

    A system administrator sees every project. Used by the search access filter
    and the download endpoints.
    """
    if not getattr(user, "is_authenticated", False):
        return []
    if getattr(user, "is_system_admin", False):
        return _all_project_ids()
    org_ids = _organisation_ids_with_roles(user, list(ORG_WIDE_VISIBILITY_ROLES))
    return sorted(_live_project_member_ids(user) | _projects_of_organisations(org_ids))


def draft_project_ids(user: Any) -> list[str]:
    """Projects whose unpublished data ``user`` may see in full.

    The project's admins and its organisation's owners and admins (RBAC
    matrix: "View sample data from all drafts"); see
    ``apps.submissions.services.sees_all_drafts``. Contributors' own drafts are
    :func:`own_draft_submission_ids`.
    """
    if not getattr(user, "is_authenticated", False):
        return []
    if getattr(user, "is_system_admin", False):
        return _all_project_ids()
    ProjectMembership = apps.get_model("projects", "ProjectMembership")  # noqa: N806
    administered = {
        str(pk)
        for pk in ProjectMembership.objects.filter(
            user=user, role=ProjectRole.ADMIN, deleted_at__isnull=True
        ).values_list("project_id", flat=True)
    }
    org_ids = _organisation_ids_with_roles(user, [OrgRole.OWNER, OrgRole.ADMIN])
    return sorted(administered | _projects_of_organisations(org_ids))


def own_draft_submission_ids(user: Any) -> list[str]:
    """Unpublished submissions ``user`` created and may still work on.

    The contributor's half of the drafts rule (RBAC matrix: contributors see
    their own drafts): the submission page reads a draft's isolates through
    search, so the search filter admits these alongside
    :func:`draft_project_ids`. A creator who can no longer upload to the
    project (say, downgraded to viewer) is left out, as in
    ``apps.submissions.services.owns_submission``.
    """
    if not getattr(user, "is_authenticated", False):
        return []
    from apps.submissions.services import may_upload  # noqa: PLC0415 - avoids an import cycle

    Submission = apps.get_model("submissions", "Submission")  # noqa: N806
    drafts = (
        Submission.objects.filter(user_id=user.pk)
        .exclude(status=SubmissionStatus.PUBLISHED)
        .select_related("project")
    )
    allowed: dict[Any, bool] = {}
    ids: list[str] = []
    for submission in drafts:
        if submission.project_id not in allowed:
            allowed[submission.project_id] = may_upload(submission.project, user)
        if allowed[submission.project_id]:
            ids.append(str(submission.pk))
    return sorted(ids)


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------


class PermissionEngine:
    """Evaluates the permission registry for one user.

    Instances are cheap and single-use; construct one per request. Membership
    lookups are memoised on the instance.
    """

    def __init__(self, user: Any):
        self.user = user
        self._org_roles: dict[str, set[str]] | None = None
        self._project_roles: dict[str, set[str]] | None = None
        self._global_roles: set[str] | None = None

    # -- membership caches --------------------------------------------------

    @property
    def global_roles(self) -> set[str]:
        """Global role keys the user holds through Django groups."""
        if self._global_roles is None:
            self._global_roles = global_group_roles(self.user)
        return self._global_roles

    @property
    def org_roles(self) -> dict[str, set[str]]:
        """``{organisation_id: {role, ...}}`` for the user."""
        if self._org_roles is None:
            self._org_roles = {}
            if getattr(self.user, "is_authenticated", False):
                OrganisationMembership = apps.get_model(  # noqa: N806
                    "organisations", "OrganisationMembership"
                )
                rows = OrganisationMembership.objects.filter(
                    user=self.user, deleted_at__isnull=True
                ).values_list("organisation_id", "role")
                for organisation_id, role in rows:
                    self._org_roles.setdefault(str(organisation_id), set()).add(role)
        return self._org_roles

    @property
    def project_roles(self) -> dict[str, set[str]]:
        """``{project_id: {role, ...}}`` for the user."""
        if self._project_roles is None:
            self._project_roles = {}
            if getattr(self.user, "is_authenticated", False):
                ProjectMembership = apps.get_model("projects", "ProjectMembership")  # noqa: N806
                rows = ProjectMembership.objects.filter(
                    user=self.user, deleted_at__isnull=True
                ).values_list("project_id", "role")
                for project_id, role in rows:
                    self._project_roles.setdefault(str(project_id), set()).add(role)
        return self._project_roles

    def active_roles(self) -> list[str]:
        roles: list[str] = []
        for role_set in self.org_roles.values():
            roles.extend(str(Role.from_org_role(role)) for role in role_set)
        for role_set in self.project_roles.values():
            roles.extend(str(Role.from_project_role(role)) for role in role_set)
        return list(dict.fromkeys(roles))

    # -- public API ---------------------------------------------------------

    def check(
        self,
        permission: str,
        obj: Any | None = None,
        *,
        organisation: Any | None = None,
        project: Any | None = None,
        extra_roles: set[str] | None = None,
    ) -> PermissionDecision:
        """Evaluate ``permission``, optionally scoped to ``obj``.

        ``organisation``/``project`` may be passed explicitly when the caller
        already has them, which avoids walking the object graph.
        """
        registry_roles = PERMISSIONS.get(permission)
        checks: list[str] = []
        metadata: dict[str, Any] = {}

        if registry_roles is None:
            checks.append("permission_definition_check")
            return PermissionDecision(
                permission=permission,
                reason=f'Permission "{permission}" not defined',
                checks_performed=tuple(checks),
            )

        # Which roles grant the permission is code-owned: the registry is the
        # single source, so the engine, the API and the Django groups can never
        # disagree about a grant.
        required_roles = tuple(str(role) for role in registry_roles)
        scope = scope_for_roles(required_roles)

        resolved_org = organisation if organisation is not None else resolve_organisation(obj)
        resolved_project = project if project is not None else resolve_project(obj)
        org_id = _pk(resolved_org)
        project_id = _pk(resolved_project)

        decision = PermissionDecision(
            permission=permission,
            required_roles=tuple(required_roles),
            scope=scope,
            organisation_id=org_id,
            project_id=project_id,
            metadata=metadata,
        )

        # 0a. A permission with an empty role list is public: everyone holds it,
        #     including anonymous callers — an empty list reads as "public" to API
        #     consumers.
        if not required_roles:
            checks.append("public_permission_check")
            return replace(
                decision,
                granted=True,
                granted_by="public_permission",
                reason="Permission requires no roles",
                checks_performed=tuple(checks),
            )

        # 0b. Anonymous callers only ever hold the public (role-less) permissions.
        if not getattr(self.user, "is_authenticated", False):
            checks.append("authentication_check")
            return replace(
                decision,
                reason="Authentication required",
                checks_performed=tuple(checks),
            )

        # 1. system-admin bypasses every other check.
        checks.append("system_admin_check")
        if self.user.is_system_admin or str(Role.SYSTEM_ADMIN) in (extra_roles or ()):
            return replace(
                decision,
                granted=True,
                granted_by="system_admin_role",
                reason="User has system-admin role",
                checks_performed=tuple(checks),
            )

        # 2. Public resources grant implicit viewer access.
        if permission in PUBLIC_RESOURCE_PERMISSIONS:
            checks.append("public_project_check")
            if resolved_project is not None and getattr(resolved_project, "privacy", None) == (
                Privacy.PUBLIC
            ):
                metadata["project_privacy"] = str(resolved_project.privacy)
                return replace(
                    decision,
                    granted=True,
                    granted_by="public_project_implicit_viewer",
                    reason="User has implicit viewer access to public project",
                    checks_performed=tuple(checks),
                )

        # 3. Global roles, held through their backing Django group. Organisations
        #    and projects do not exist in this scheme, so a global role grants
        #    its permissions everywhere.
        global_keys = [key for key in required_roles if _is_global_key(key)]
        if global_keys:
            checks.append("global_role_check")
            held = [key for key in global_keys if key in self.global_roles]
            if held:
                key = held[0]
                return replace(
                    decision,
                    granted=True,
                    granted_by=f"global_role:{key}",
                    reason=f'User holds the "{key}" global role',
                    checks_performed=tuple(checks),
                )

        # 4. Organisation roles.
        if any(key in ORG_ROLE_KEYS for key in required_roles):
            checks.append("org_role_check")
            grants = self._check_org_roles(required_roles, org_id=org_id)
            if grants is not None:
                return replace(
                    decision,
                    granted=True,
                    granted_by=grants["granted_by"],
                    reason=grants["reason"],
                    checks_performed=tuple(checks),
                )

        # 5. Project roles.
        attribute_checks: list[dict[str, Any]] = []
        if any(key in PROJECT_ROLE_KEYS for key in required_roles) and project_id:
            checks.append("attribute_role_check")
            grants, attribute_checks = self._check_project_roles(required_roles, project_id)
            if grants is not None:
                return replace(
                    decision,
                    granted=True,
                    granted_by=grants["granted_by"],
                    reason=grants["reason"],
                    checks_performed=tuple(checks),
                    attribute_checks=tuple(attribute_checks),
                )

        # 6. Deny.
        return replace(
            decision,
            reason=self._denial_reason(required_roles, org_id=org_id, project_id=project_id),
            checks_performed=tuple(checks),
            attribute_checks=tuple(attribute_checks),
        )

    # -- internals ----------------------------------------------------------

    def _check_org_roles(
        self, required_roles: tuple[str, ...], *, org_id: str | None
    ) -> dict[str, str] | None:
        """Return a grant description if an org role satisfies the requirement."""
        any_held: set[str] = {role for roles in self.org_roles.values() for role in roles}
        if not any_held:
            return None

        for required_role in required_roles:
            mapped = _ORG_ROLE_TO_MEMBERSHIP.get(required_role)
            if mapped is None or mapped not in any_held:
                continue

            if org_id is None:
                # List endpoints: holding the role in any organisation is enough.
                return {
                    "granted_by": f"org_role:{required_role}",
                    "reason": f'User has org role "{required_role}" (no resource specified)',
                }

            if mapped in self.org_roles.get(org_id, set()):
                return {
                    "granted_by": f"org_role:{required_role}",
                    "reason": (
                        f'User has org role "{required_role}" and resource belongs to '
                        "user's organisation"
                    ),
                }
        return None

    def _check_project_roles(
        self, required_roles: tuple[str, ...], project_id: str
    ) -> tuple[dict[str, str] | None, list[dict[str, Any]]]:
        attribute_checks: list[dict[str, Any]] = []
        held = {ProjectRole(role) for role in self.project_roles.get(project_id, set())}
        for required_role in required_roles:
            if required_role not in PROJECT_ROLE_KEYS:
                continue
            attribute_name = required_role.removeprefix("attr-")
            check: dict[str, Any] = {
                "attribute_name": attribute_name,
                "resource_id": project_id,
                "checked": True,
            }
            required_project_role = ProjectRole(attribute_name)
            if required_project_role in held:
                check["runtime_check"] = "found"
                attribute_checks.append(check)
                return (
                    {
                        "granted_by": f"attribute:{attribute_name}",
                        "reason": (
                            f'User has project-specific role "{attribute_name}" for resource '
                            f"{project_id}"
                        ),
                    },
                    attribute_checks,
                )
            check["runtime_check"] = "not_found"
            check["result"] = "not_found"
            attribute_checks.append(check)
        return None, attribute_checks

    @staticmethod
    def _denial_reason(
        required_roles: tuple[str, ...], *, org_id: str | None, project_id: str | None
    ) -> str:
        if not required_roles:
            return "Permission is not held"
        roles = ", ".join(required_roles)
        if org_id or project_id:
            return f'User does not hold any of the required roles ("{roles}") for this resource'
        return f'User does not hold any of the required roles ("{roles}")'


def _is_global_key(key: str) -> bool:
    """True for role keys that are neither an organisation nor a project role."""
    return key not in ORG_ROLE_KEYS and key not in PROJECT_ROLE_KEYS


def has_permission(user: Any, permission: str, obj: Any | None = None, **kwargs: Any) -> bool:
    """Convenience wrapper used by templates, admin hooks and management commands."""
    return PermissionEngine(user).check(permission, obj, **kwargs).granted

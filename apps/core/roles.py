"""Role catalogue and the registry -> database synchronisation.

:mod:`apps.core.permissions` owns *which permissions exist* **and** which roles
grant them — that mapping is part of the published API contract. This module
mirrors it into ordinary Django rows so the RBAC setup is visible and auditable
in the Unfold admin, and so Django's own authorisation primitives keep working:

* one ``auth.Group`` per role (name = the legacy role identifier, which matches
  the Keycloak group names the old system used);
* one ``auth.Permission`` per registry entry, attached to
  ``core.PermissionDefinition``;
* ``user.has_perm("core.create_project")`` therefore behaves exactly as a
  Django developer expects, while scoped decisions keep going through
  :class:`apps.core.rbac.PermissionEngine`.

``sync_roles`` is idempotent and is wired to ``post_migrate``, so a plain
``manage.py migrate`` always leaves the database consistent with the registry.

Grants live in the registry: there is no editable copy in the database.
``sync_roles`` therefore *enforces* — every run makes the Django groups agree
with ``apps.core.permissions.PERMISSIONS`` exactly, adding and revoking as
needed (see :func:`apply_registry_to_groups`). Custom global roles an
administrator creates keep whatever *non-registry* Django permissions someone
granted their group by hand; registry grants are never theirs to hold.

Role rows an administrator creates — custom global roles — get a group
(:func:`ensure_role_groups`), so they are assignable with the ordinary user
admin.

Django's admin does not check registry codenames at all: it asks for the
per-model ``view_project`` / ``change_organisation`` permissions Django creates
for every model. The ``system-admin`` group therefore also holds those (see
:func:`admin_model_permission_ids`), which is what makes the admin usable for a
bootstrapped, non-superuser administrator.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db.models import Count

from .enums import ORG_ROLE_TO_IDENTIFIER, PROJECT_ROLE_TO_IDENTIFIER, Role
from .permissions import PERMISSIONS, Scope, scope_for

__all__ = [
    "ROLE_CATALOGUE",
    "RoleMeta",
    "SyncReport",
    "admin_model_permission_ids",
    "apply_registry_to_groups",
    "delete_custom_role",
    "ensure_role_groups",
    "global_group_roles",
    "role_deletion_blockers",
    "role_holder_counts",
    "sync_roles",
]

#: The role that bypasses every check, as ``system-admin`` did in Keycloak.
SYSTEM_ADMIN_GROUP = str(Role.SYSTEM_ADMIN)

#: ``auth`` model permissions the system administrator needs in the admin UI:
#: editing a group is how people are moved between roles.
ADMIN_GROUP_PERMISSIONS: tuple[str, ...] = ("view_group", "change_group")

#: App labels outside ``apps.*`` whose admin pages are part of running the
#: platform. The task queue is how a failed job is inspected and re-enqueued.
ADMIN_OPERATED_APP_LABELS: tuple[str, ...] = ("django_tasks_database",)


def admin_model_permission_ids() -> set[int]:
    """Primary keys of the per-model permissions Django's admin checks.

    Every permission belonging to the platform's own apps (``apps.*``), the apps
    an administrator operates (see :data:`ADMIN_OPERATED_APP_LABELS`) and the
    ``auth.Group`` ones: the registry only mirrors the legacy *API* permissions,
    none of which the admin ever evaluates.
    """
    app_labels = [
        config.label for config in apps.get_app_configs() if config.name.startswith("apps.")
    ]
    app_labels.extend(ADMIN_OPERATED_APP_LABELS)
    ids = set(
        Permission.objects.filter(content_type__app_label__in=app_labels).values_list(
            "id", flat=True
        )
    )
    ids |= set(
        Permission.objects.filter(
            content_type__app_label="auth", codename__in=ADMIN_GROUP_PERMISSIONS
        ).values_list("id", flat=True)
    )
    return ids


@dataclass(frozen=True, slots=True)
class RoleMeta:
    key: str
    name: str
    scope: str
    description: str
    is_system: bool = False


ROLE_CATALOGUE: dict[str, RoleMeta] = {
    str(Role.SYSTEM_ADMIN): RoleMeta(
        key=str(Role.SYSTEM_ADMIN),
        name="System administrator",
        scope=Scope.GLOBAL,
        description="Unrestricted access to every organisation, project and setting.",
        is_system=True,
    ),
    str(Role.SERVICE_ACCOUNT): RoleMeta(
        key=str(Role.SERVICE_ACCOUNT),
        name="Service account",
        scope=Scope.GLOBAL,
        description=(
            "Held by the machine account a client_credentials token signs in as. "
            "Grants the client_credentials surface, not administration."
        ),
    ),
    str(Role.ORG_OWNER): RoleMeta(
        key=str(Role.ORG_OWNER),
        name="Organisation owner",
        scope=Scope.ORGANISATION,
        description="Full control of one organisation, its members and its projects.",
    ),
    str(Role.ORG_ADMIN): RoleMeta(
        key=str(Role.ORG_ADMIN),
        name="Organisation administrator",
        scope=Scope.ORGANISATION,
        description="Manages members and projects inside one organisation.",
    ),
    str(Role.ORG_CONTRIBUTOR): RoleMeta(
        key=str(Role.ORG_CONTRIBUTOR),
        name="Organisation contributor",
        scope=Scope.ORGANISATION,
        description="Can upload and manage submissions for the organisation's projects.",
    ),
    str(Role.ORG_VIEWER): RoleMeta(
        key=str(Role.ORG_VIEWER),
        name="Organisation viewer",
        scope=Scope.ORGANISATION,
        description="Read-only access to the organisation's projects and submissions.",
    ),
    str(Role.PROJECT_ADMIN): RoleMeta(
        key=str(Role.PROJECT_ADMIN),
        name="Project administrator",
        scope=Scope.PROJECT,
        description="Manages one project's members and content.",
    ),
    str(Role.PROJECT_CONTRIBUTOR): RoleMeta(
        key=str(Role.PROJECT_CONTRIBUTOR),
        name="Project contributor",
        scope=Scope.PROJECT,
        description="Uploads and manages submissions for one project.",
    ),
    str(Role.PROJECT_VIEWER): RoleMeta(
        key=str(Role.PROJECT_VIEWER),
        name="Project viewer",
        scope=Scope.PROJECT,
        description="Read-only access to one project.",
    ),
}


@dataclass
class SyncReport:
    roles_created: int = 0
    roles_updated: int = 0
    permissions_created: int = 0
    permissions_updated: int = 0
    group_permissions_assigned: int = 0
    group_permissions_revoked: int = 0

    @property
    def changed(self) -> bool:
        return bool(
            self.roles_created
            or self.roles_updated
            or self.permissions_created
            or self.permissions_updated
            or self.group_permissions_assigned
            or self.group_permissions_revoked
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "roles_created": self.roles_created,
            "roles_updated": self.roles_updated,
            "permissions_created": self.permissions_created,
            "permissions_updated": self.permissions_updated,
            "group_permissions_assigned": self.group_permissions_assigned,
            "group_permissions_revoked": self.group_permissions_revoked,
        }


def ensure_role_groups() -> dict[str, object]:
    """Return ``{role key: RoleDefinition}``, making sure every role has a group.

    Covers custom roles an administrator created in the admin: a global role is
    assigned by putting a user in its group, so the group has to exist.
    """
    RoleDefinition = apps.get_model("core", "RoleDefinition")  # noqa: N806
    roles: dict[str, object] = {}
    for role in RoleDefinition.objects.all():
        if role.group_id is None:
            group, _ = Group.objects.get_or_create(name=role.key)
            role.group = group
            role.save(update_fields=["group", "updated_at"])
        roles[role.key] = role
    return roles


def global_group_roles(user: Any) -> set[str]:
    """Role keys ``user`` holds through a Django group.

    Only roles whose definition is ``global`` count: organisation and project
    roles are granted by membership rows, so putting somebody into (say) the
    ``agari-org-admin`` group must not widen their reach beyond the organisation
    the engine scopes them to.
    """
    if not getattr(user, "is_authenticated", False):
        return set()
    RoleDefinition = apps.get_model("core", "RoleDefinition")  # noqa: N806
    group_ids = list(user.groups.values_list("pk", flat=True))
    if not group_ids:
        return set()
    return set(
        RoleDefinition.objects.filter(scope=Scope.GLOBAL, group_id__in=group_ids).values_list(
            "key", flat=True
        )
    )


def role_holder_counts() -> dict[str, int]:
    """How many assignments each role currently has.

    Org and project roles are counted from membership rows — the group is only a
    projection of those — while global roles are counted from their group, which
    *is* the assignment for them.
    """
    OrganisationMembership = apps.get_model(  # noqa: N806
        "organisations", "OrganisationMembership"
    )
    ProjectMembership = apps.get_model("projects", "ProjectMembership")  # noqa: N806
    RoleDefinition = apps.get_model("core", "RoleDefinition")  # noqa: N806

    counts: dict[str, int] = dict.fromkeys(RoleDefinition.objects.values_list("key", flat=True), 0)
    for membership_role, identifier in ORG_ROLE_TO_IDENTIFIER.items():
        counts[identifier] = OrganisationMembership.objects.filter(
            role=membership_role, deleted_at__isnull=True
        ).count()
    for membership_role, identifier in PROJECT_ROLE_TO_IDENTIFIER.items():
        counts[identifier] = ProjectMembership.objects.filter(
            role=membership_role, deleted_at__isnull=True
        ).count()
    for key, holders in (
        RoleDefinition.objects.filter(scope=Scope.GLOBAL, group__isnull=False)
        .annotate(holders=Count("group__user", distinct=True))
        .values_list("key", "holders")
    ):
        counts[key] = holders
    return counts


def role_deletion_blockers(role: Any) -> list[str]:
    """Why ``role`` cannot be deleted; empty means it can.

    Built-in roles are named by the registry, so they are untouchable, and a
    role people still hold must not disappear out from under them.
    """
    blockers: list[str] = []
    if role.key in ROLE_CATALOGUE or role.is_system:
        blockers.append(f'"{role.key}" is a built-in role.')
        return blockers

    holders = role_holder_counts().get(role.key, 0)
    if holders:
        blockers.append(f"{holders} user(s) still hold it.")
    return blockers


def delete_custom_role(role: Any) -> None:
    """Delete a custom role and its group.

    Raises :class:`ValueError` with the reasons from :func:`role_deletion_blockers`.
    """
    blockers = role_deletion_blockers(role)
    if blockers:
        raise ValueError("Cannot delete role: " + " ".join(blockers))
    group = role.group
    role.delete()
    if group is not None:
        group.delete()


def apply_registry_to_groups() -> tuple[int, int]:
    """Make every Django group's permissions agree with the registry.

    Returns ``(assigned, revoked)``. This is the bridge between the registry and
    Django's own authorisation: DRF's ``has_perm``, the admin and third-party
    apps all read ``Group.permissions``.

    Catalogue (registry) roles get *exactly* their registry grants — adding what
    is missing and revoking what the registry does not list, so a release that
    narrows a permission takes effect on the next ``migrate``. Custom roles are
    not named by the registry, so theirs are left alone apart from stale
    *registry* codenames: an operator may grant a custom group the Django
    permissions an admin job needs, but a custom role can never hold an API
    permission the engine would then disagree with.
    """
    RoleDefinition = apps.get_model("core", "RoleDefinition")  # noqa: N806
    PermissionDefinition = apps.get_model("core", "PermissionDefinition")  # noqa: N806

    permission_ids = dict(
        PermissionDefinition.objects.filter(
            name__in=PERMISSIONS, django_permission__isnull=False
        ).values_list("name", "django_permission_id")
    )
    registry_permission_ids = set(permission_ids.values())
    catalogue_keys = set(ROLE_CATALOGUE)

    # Catalogue roles: exactly their registry grants.
    assignments: dict[str, set[int]] = {key: set() for key in catalogue_keys}
    for name, roles in PERMISSIONS.items():
        django_permission_id = permission_ids.get(name)
        if django_permission_id is None:
            continue
        for role in roles:
            assignments.setdefault(str(role), set()).add(django_permission_id)

    # system-admin holds every registry permission: bootstrapped administrators
    # are not superusers and the admin interface needs to keep working. Every
    # other catalogue group holds exactly its registry grants — scoped roles are
    # enforced per organisation/project by the engine, so their Django grants
    # stay limited to the registry codenames.
    assignments.setdefault(SYSTEM_ADMIN_GROUP, set()).update(registry_permission_ids)

    assigned = revoked = 0
    for key, desired in assignments.items():
        group, _ = Group.objects.get_or_create(name=key)
        if key == SYSTEM_ADMIN_GROUP:
            desired = desired | admin_model_permission_ids()
        current = set(group.permissions.values_list("id", flat=True))
        to_add = desired - current
        to_remove = current - desired
        if to_add:
            group.permissions.add(*to_add)
            assigned += len(to_add)
        if to_remove:
            group.permissions.remove(*to_remove)
            revoked += len(to_remove)

    # Custom roles: keep whatever non-registry permissions an operator granted,
    # but never a registry codename — the engine does not know those roles, so
    # has_perm() must not claim them either.
    custom_keys = RoleDefinition.objects.exclude(key__in=catalogue_keys).values_list(
        "key", flat=True
    )
    for key in custom_keys:
        group = Group.objects.filter(name=key).first()
        if group is None:
            continue
        stale = set(group.permissions.values_list("id", flat=True)) & registry_permission_ids
        if stale:
            group.permissions.remove(*stale)
            revoked += len(stale)
    return assigned, revoked


def sync_roles() -> SyncReport:
    """Reconcile Django groups/permissions with the AGARI registry.

    Roles and permission rows are created or corrected to match the code, and
    :func:`apply_registry_to_groups` then makes every group's Django permissions
    equal the registry — grants are *enforced*, never preserved from an edit.
    """
    report = SyncReport()
    RoleDefinition = apps.get_model("core", "RoleDefinition")  # noqa: N806
    PermissionDefinition = apps.get_model("core", "PermissionDefinition")  # noqa: N806
    content_type = ContentType.objects.get_for_model(PermissionDefinition)

    # --- roles -------------------------------------------------------------
    for key, meta in ROLE_CATALOGUE.items():
        group, _ = Group.objects.get_or_create(name=key)
        role, created = RoleDefinition.objects.get_or_create(
            key=key,
            defaults={
                "name": meta.name,
                "scope": meta.scope,
                "description": meta.description,
                "is_system": meta.is_system,
                "group": group,
            },
        )
        if created:
            report.roles_created += 1
        else:
            dirty = []
            if role.name != meta.name:
                role.name = meta.name
                dirty.append("name")
            if role.scope != meta.scope:
                role.scope = meta.scope
                dirty.append("scope")
            if role.description != meta.description:
                role.description = meta.description
                dirty.append("description")
            if role.is_system != meta.is_system:
                role.is_system = meta.is_system
                dirty.append("is_system")
            if role.group_id != group.id:
                role.group = group
                dirty.append("group")
            if dirty:
                role.save(update_fields=[*dirty, "updated_at"])
                report.roles_updated += 1

    # Custom roles (and any row whose group was lost) get their group here.
    ensure_role_groups()

    # --- permissions -------------------------------------------------------
    for name in PERMISSIONS:
        django_permission, _ = Permission.objects.get_or_create(
            content_type=content_type,
            codename=name,
            defaults={"name": f"Can {name.replace('_', ' ')}"},
        )
        permission, created = PermissionDefinition.objects.get_or_create(
            name=name,
            defaults={
                "scope": scope_for(name),
                "django_permission": django_permission,
            },
        )
        if created:
            report.permissions_created += 1
        else:
            dirty = []
            if permission.scope != scope_for(name):
                permission.scope = scope_for(name)
                dirty.append("scope")
            if permission.django_permission_id != django_permission.id:
                permission.django_permission = django_permission
                dirty.append("django_permission")
            if dirty:
                permission.save(update_fields=[*dirty, "updated_at"])
                report.permissions_updated += 1

    assigned, revoked = apply_registry_to_groups()
    report.group_permissions_assigned += assigned
    report.group_permissions_revoked += revoked
    return report

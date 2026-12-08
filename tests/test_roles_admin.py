"""Custom roles in the Roles admin — and the registry as the only grant source.

There is no role matrix: which roles grant which permission is the registry in
``apps.core.permissions``, enforced by ``sync_roles`` on every migrate. What the
admin still owns is custom *global* roles — creating one, handing out its group,
deleting it when nothing depends on it. These tests pin that surface, plus the
guarantees behind dropping the matrix: no admin screen edits grants, a custom
role can never hold a registry permission the engine would then disagree with,
and ``/info/permissions`` serves the registry verbatim.
"""

from __future__ import annotations

import pytest
from django.contrib.admin.models import ADDITION, DELETION, LogEntry
from django.contrib.auth.models import Group, Permission
from django.urls import reverse

from apps.core.enums import OrgRole, ProjectRole
from apps.core.models import RoleDefinition
from apps.core.permissions import PERMISSION_NAMES, as_api_payload, scope_for
from apps.core.rbac import has_permission, roles_for
from apps.core.roles import ROLE_CATALOGUE, global_group_roles, role_holder_counts, sync_roles
from tests.conftest import add_org_member, add_project_member

pytestmark = pytest.mark.django_db

ADD_URL = reverse("admin:core_roledefinition_add")


def custom_role(key: str = "data-steward") -> Group:
    """A custom global role with its group, as ``CustomRoleForm`` creates one."""
    role = RoleDefinition.objects.create(key=key, name="Data steward")
    group, _ = Group.objects.get_or_create(name=key)
    role.group = group
    role.save(update_fields=["group", "updated_at"])
    return group


def delete_url(role: RoleDefinition) -> str:
    return reverse("admin:core_roledefinition_delete", args=[role.pk])


# ---------------------------------------------------------------------------
# grants live in the registry, never in an admin screen
# ---------------------------------------------------------------------------


def test_the_permission_admin_offers_no_grant_editor(client, system_admin, roles_synced):
    """Grants are the registry; the change form must not pretend otherwise."""
    from apps.core.models import PermissionDefinition

    client.force_login(system_admin)
    permission = PermissionDefinition.objects.get(name="manage_org_settings")

    body = client.get(
        reverse("admin:core_permissiondefinition_change", args=[permission.pk])
    ).content.decode()

    assert 'name="roles"' not in body


# ---------------------------------------------------------------------------
# adding a custom role
# ---------------------------------------------------------------------------


def test_a_custom_role_can_be_added_from_the_roles_changelist(client, system_admin, roles_synced):
    client.force_login(system_admin)

    response = client.post(ADD_URL, {"key": "data-steward", "name": "Data steward"})

    assert response.status_code == 302
    assert RoleDefinition.objects.filter(key="data-steward").exists()
    assert Group.objects.filter(name="data-steward").exists()
    assert LogEntry.objects.filter(action_flag=ADDITION).exists()


def test_a_custom_role_cannot_redefine_a_builtin_role(client, system_admin, roles_synced):
    client.force_login(system_admin)

    response = client.post(ADD_URL, {"key": "agari-org-owner", "name": "Nope"})

    assert response.status_code == 200  # form error, not created
    assert RoleDefinition.objects.get(key="agari-org-owner").name != "Nope"


@pytest.mark.parametrize("key", ["Data Steward", "1steward", "data_steward", "data--steward", ""])
def test_role_keys_have_to_be_api_safe(client, system_admin, roles_synced, key):
    client.force_login(system_admin)

    response = client.post(ADD_URL, {"key": key, "name": "Nope"})

    assert response.status_code == 200
    assert set(RoleDefinition.objects.values_list("key", flat=True)) == set(ROLE_CATALOGUE)


# ---------------------------------------------------------------------------
# deleting a custom role
# ---------------------------------------------------------------------------


def test_a_held_custom_role_cannot_be_deleted(client, system_admin, roles_synced, user_factory):
    group = custom_role()
    group.user_set.add(user_factory("holder@example.org"))
    role = RoleDefinition.objects.get(key="data-steward")
    client.force_login(system_admin)

    confirmation = client.get(delete_url(role))
    assert confirmation.status_code == 200
    assert "still hold it" in confirmation.content.decode()

    response = client.post(delete_url(role), {"post": "yes"})

    assert response.status_code == 200  # refused, back on the confirmation page
    assert RoleDefinition.objects.filter(key="data-steward").exists()
    assert Group.objects.filter(name="data-steward").exists()


def test_builtin_roles_cannot_be_deleted(client, system_admin, roles_synced):
    role = RoleDefinition.objects.get(key="agari-org-owner")
    client.force_login(system_admin)

    confirmation = client.get(delete_url(role))
    assert confirmation.status_code == 200
    assert "built-in role" in confirmation.content.decode()

    client.post(delete_url(role), {"post": "yes"})

    assert RoleDefinition.objects.filter(key="agari-org-owner").exists()


def test_a_custom_role_can_be_deleted_once_nothing_depends_on_it(
    client, system_admin, roles_synced
):
    custom_role()
    role = RoleDefinition.objects.get(key="data-steward")
    client.force_login(system_admin)

    response = client.post(delete_url(role), {"post": "yes"})

    assert response.status_code == 302
    assert not RoleDefinition.objects.filter(key="data-steward").exists()
    assert not Group.objects.filter(name="data-steward").exists()
    assert LogEntry.objects.filter(action_flag=DELETION).exists()


# ---------------------------------------------------------------------------
# what a custom role does and does not grant
# ---------------------------------------------------------------------------


def test_a_custom_role_reaches_whoami_roles_but_grants_nothing(
    roles_synced, user_factory, organisation
):
    """The group shows up in ``/info/whoami``; the engine never consults it."""
    group = custom_role()
    user = user_factory("steward@example.org")
    group.user_set.add(user)

    assert "data-steward" in roles_for(user)
    assert has_permission(user, "create_org") is False
    assert has_permission(user, "manage_org_settings", organisation) is False


def test_a_scoped_group_does_not_grant_anything(
    client, system_admin, roles_synced, user_factory, organisation
):
    """Only *global* roles are handed out by group membership."""
    stranger = user_factory("stranger@example.org")
    Group.objects.get(name="agari-org-owner").user_set.add(stranger)

    assert global_group_roles(stranger) == set()
    assert has_permission(stranger, "create_org") is False
    assert has_permission(stranger, "create_org", organisation) is False
    assert "agari-org-owner" not in roles_for(stranger)


def test_a_custom_role_never_holds_a_registry_permission(roles_synced, user_factory):
    """Even a hand-granted registry codename is revoked: the engine would deny it."""
    group = custom_role()
    create_org = Permission.objects.get(content_type__app_label="core", codename="create_org")
    group.permissions.add(create_org)
    user = user_factory("steward@example.org")
    group.user_set.add(user)

    sync_roles()

    assert not group.permissions.filter(codename="create_org").exists()
    # A fresh instance: ``has_perm`` caches on the user object it was called on.
    fresh = type(user).objects.get(pk=user.pk)
    assert fresh.has_perm("core.create_org") is False


def test_sync_keeps_a_custom_groups_own_admin_permissions(roles_synced):
    """A custom group keeps the *non-registry* permissions an operator granted."""
    group = custom_role()
    view_project = Permission.objects.get(
        content_type__app_label="projects", codename="view_project"
    )
    group.permissions.add(view_project)

    sync_roles()

    assert group.permissions.filter(codename="view_project").exists()


# ---------------------------------------------------------------------------
# sync enforces the registry
# ---------------------------------------------------------------------------


def test_sync_roles_enforces_the_registry_on_catalogue_groups(roles_synced):
    """A catalogue group ends up with exactly its registry grants — no more, no less."""
    owner = Group.objects.get(name="agari-org-owner")
    owner.permissions.add(  # an extra grant, not in the registry
        Permission.objects.get(content_type__app_label="core", codename="delete_org")
    )
    owner.permissions.remove(  # a missing grant the registry does give
        Permission.objects.get(content_type__app_label="core", codename="manage_org_settings")
    )

    report = sync_roles()

    held = set(owner.permissions.values_list("codename", flat=True))
    assert "delete_org" not in held
    assert "manage_org_settings" in held
    assert report.group_permissions_revoked >= 1
    assert report.group_permissions_assigned >= 1


def test_the_permissions_endpoint_is_the_registry(api, authenticate, system_admin):
    """No database state can reshape ``GET /info/permissions`` — it is the code."""
    authenticate(system_admin)

    payload = api.get("/info/permissions").json()

    assert payload == as_api_payload()
    assert list(payload) == list(PERMISSION_NAMES)


def test_permission_meta_scopes_come_from_the_registry(api, authenticate, system_admin):
    authenticate(system_admin)

    scopes = api.get("/info/permissions/meta").json()["scopes"]

    assert scopes == {name: str(scope_for(name)) for name in PERMISSION_NAMES}


# ---------------------------------------------------------------------------
# holder counts (what the Roles changelist shows)
# ---------------------------------------------------------------------------


def test_holder_counts_count_group_members(roles_synced, user_factory):
    """A custom role's holders are the members of its group."""
    group = custom_role()
    group.user_set.add(user_factory("one@example.org"), user_factory("two@example.org"))

    assert role_holder_counts()["data-steward"] == 2
    holder = Group.objects.get(name="data-steward").user_set.first()
    assert global_group_roles(holder) == {"data-steward"}


def test_holder_counts_count_membership_rows(roles_synced, organisation, project, plain_user):
    add_org_member(organisation, plain_user, OrgRole.OWNER)
    add_project_member(project, plain_user, ProjectRole.ADMIN)

    counts = role_holder_counts()

    assert counts["agari-org-owner"] == 1
    assert counts["attr-project-admin"] == 1


def test_custom_roles_can_be_deleted_in_bulk(client, system_admin, roles_synced):
    custom_role("first-role")
    custom_role("second-role")
    ids = list(
        RoleDefinition.objects.filter(key__in=["first-role", "second-role"]).values_list(
            "pk", flat=True
        )
    )
    client.force_login(system_admin)

    response = client.post(
        reverse("admin:core_roledefinition_changelist"),
        {"action": "delete_selected", "_selected_action": ids, "post": "yes"},
    )

    assert response.status_code == 302
    assert not RoleDefinition.objects.filter(pk__in=ids).exists()
    assert not Group.objects.filter(name__in=["first-role", "second-role"]).exists()

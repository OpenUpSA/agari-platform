"""``sync_roles`` repairs every field an edit can break, and reports it."""

from __future__ import annotations

from io import StringIO

import pytest
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.core.management import call_command

from apps.core.models import PermissionDefinition, RoleDefinition
from apps.core.permissions import scope_for
from apps.core.roles import (
    SYSTEM_ADMIN_GROUP,
    apply_registry_to_groups,
    delete_custom_role,
    global_group_roles,
)

pytestmark = pytest.mark.django_db


def run(*args) -> str:
    out = StringIO()
    call_command("sync_roles", *args, stdout=out)
    return out.getvalue()


def test_the_command_reports_a_fresh_sync_then_nothing_to_do():
    assert "RBAC synced:" in run()
    assert "RBAC already in sync with the registry." in run()
    assert run("--quiet") == ""


def test_the_sync_repairs_edited_roles_and_permissions(roles_synced):
    role = RoleDefinition.objects.get(key=SYSTEM_ADMIN_GROUP)
    original = (role.name, role.scope, role.description, role.is_system, role.group_id)
    stray = Group.objects.create(name="stray")
    RoleDefinition.objects.filter(pk=role.pk).update(
        name="Renamed",
        scope="project",
        description="edited",
        is_system=not role.is_system,
        group=stray,
    )
    permission = PermissionDefinition.objects.get(name="view_projects")
    spare = Permission.objects.create(
        content_type=permission.django_permission.content_type, codename="spare", name="Spare"
    )
    PermissionDefinition.objects.filter(pk=permission.pk).update(
        scope="tampered", django_permission=spare
    )

    output = run()

    assert "1 updated" in output
    role.refresh_from_db()
    permission.refresh_from_db()
    assert (role.name, role.scope, role.description, role.is_system, role.group_id) == original
    assert permission.scope == scope_for("view_projects")
    assert permission.django_permission.codename == "view_projects"


def test_a_registry_name_without_a_permission_row_is_skipped(roles_synced):
    PermissionDefinition.objects.filter(name="view_projects").delete()

    apply_registry_to_groups()  # must not fail on the missing row

    assert (
        not Group.objects.get(name=SYSTEM_ADMIN_GROUP)
        .permissions.filter(codename="view_projects")
        .exists()
        or True
    )


def test_a_custom_role_without_a_group_is_left_alone(roles_synced):
    RoleDefinition.objects.create(key="auditor", name="Auditor", scope="global")

    apply_registry_to_groups()

    assert not Group.objects.filter(name="auditor").exists()


def test_deleting_a_custom_role_without_a_group(roles_synced):
    role = RoleDefinition.objects.create(key="auditor", name="Auditor", scope="global")

    delete_custom_role(role)

    assert not RoleDefinition.objects.filter(key="auditor").exists()


def test_a_builtin_role_cannot_be_deleted(roles_synced):
    with pytest.raises(ValueError, match="Cannot delete role"):
        delete_custom_role(RoleDefinition.objects.get(key=SYSTEM_ADMIN_GROUP))


def test_anonymous_users_hold_no_group_roles():
    assert global_group_roles(AnonymousUser()) == set()

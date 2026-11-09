"""``sync_roles`` and the Django Group/Permission wiring.

The RBAC engine is the foundation of the platform, so how it maps onto Django's
built-in authorisation tables matters: the mapping is what makes the admin UI,
``has_perm`` checks and third-party apps agree with the registry.
"""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group, Permission

from apps.core.permissions import PERMISSIONS
from apps.core.roles import ROLE_CATALOGUE, SYSTEM_ADMIN_GROUP, sync_roles

pytestmark = pytest.mark.django_db


def test_sync_roles_creates_one_group_per_role(roles_synced):
    names = set(Group.objects.values_list("name", flat=True))

    assert set(ROLE_CATALOGUE) <= names
    assert SYSTEM_ADMIN_GROUP in names


def test_sync_roles_creates_one_permission_per_registry_entry(roles_synced):
    codenames = set(
        Permission.objects.filter(
            content_type__app_label="core", codename__in=PERMISSIONS
        ).values_list("codename", flat=True)
    )

    assert codenames == set(PERMISSIONS)


def test_every_permission_is_granted_to_the_roles_that_require_it(roles_synced):
    """Group grants mirror the registry, plus the system-admin catch-all."""
    for permission_name, roles in PERMISSIONS.items():
        permission = Permission.objects.get(
            content_type__app_label="core", codename=permission_name
        )
        holders = set(permission.group_set.values_list("name", flat=True))
        expected = {str(role) for role in roles} | {SYSTEM_ADMIN_GROUP}

        assert holders == expected, f"{permission_name}: {holders ^ expected}"


def test_the_system_admin_group_holds_every_permission(roles_synced):
    group = Group.objects.get(name=SYSTEM_ADMIN_GROUP)
    held = set(group.permissions.values_list("codename", flat=True))

    assert set(PERMISSIONS) <= held


def test_sync_roles_is_idempotent(roles_synced):
    before = {
        "groups": Group.objects.count(),
        "permissions": Permission.objects.count(),
        "grants": sum(group.permissions.count() for group in Group.objects.all()),
    }

    sync_roles()
    sync_roles()

    after = {
        "groups": Group.objects.count(),
        "permissions": Permission.objects.count(),
        "grants": sum(group.permissions.count() for group in Group.objects.all()),
    }
    assert after == before


def test_sync_roles_reports_what_it_created(roles_synced):
    report = sync_roles()

    assert report.changed is False
    assert report.roles_created == 0
    assert report.permissions_created == 0
    assert report.group_permissions_assigned == 0


def test_a_group_member_really_has_the_django_permission(roles_synced, user_factory):
    user = user_factory("admin@example.org")
    user.groups.add(Group.objects.get(name=SYSTEM_ADMIN_GROUP))

    assert user.has_perm("core.system_admin_access")
    assert user.is_system_admin is True


def test_a_user_without_the_group_is_not_a_system_admin(roles_synced, user_factory):
    user = user_factory("nobody@example.org")

    assert user.has_perm("core.system_admin_access") is False
    assert user.is_system_admin is False


def test_an_org_owner_group_grants_the_org_permissions(roles_synced, user_factory):
    """The Django group is the projection of the membership row."""
    from apps.organisations.models import Organisation, OrganisationMembership

    user = user_factory("owner@example.org")
    organisation = Organisation.objects.create(name="OpenUp")
    OrganisationMembership.objects.create(
        organisation=organisation, user=user, role="agari-org-owner"
    )
    user.groups.add(Group.objects.get(name="agari-org-owner"))

    assert user.has_perm("core.add_org_members")
    assert user.has_perm("core.change_org_owner")
    assert not user.has_perm("core.delete_org")


def test_the_permission_registry_is_django_permission_shaped():
    """A registry entry must be usable as a Django codename."""
    for name in PERMISSIONS:
        assert name == name.lower()
        assert " " not in name
        assert len(name) <= 100

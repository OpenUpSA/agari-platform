"""RBAC engine behaviour, asserted against the legacy algorithm.

``agari-folio/auth.py:user_has_permission`` is the reference. These tests pin
the decisions the React client already depends on: who may see a project, who
may upload, what the deny payload looks like, and the documented deviations.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.core.enums import OrgRole, Privacy, ProjectRole
from apps.core.rbac import (
    PermissionEngine,
    accessible_project_ids,
    has_permission,
    roles_for,
    user_attributes,
)
from apps.organisations.models import Organisation
from apps.projects.models import Project
from tests.conftest import add_org_member, add_project_member

User = get_user_model()

pytestmark = pytest.mark.django_db


class Anonymous:
    """A request.user that is not signed in."""

    is_authenticated = False
    is_system_admin = False
    pk = None


# ---------------------------------------------------------------------------
# Anonymous callers
# ---------------------------------------------------------------------------
def test_anonymous_holds_public_permissions():
    decision = PermissionEngine(Anonymous()).check("view_projects")

    assert decision.granted
    assert decision.granted_by == "public_permission"


def test_anonymous_is_denied_everything_else():
    decision = PermissionEngine(Anonymous()).check("view_studies")

    assert not decision.granted
    assert decision.reason == "Authentication required"


def test_anonymous_cannot_use_the_public_project_shortcut(project):
    """The public-project shortcut sits behind the authentication check."""
    project.privacy = Privacy.PUBLIC
    project.save(update_fields=["privacy"])

    assert not PermissionEngine(Anonymous()).check("view_project_submissions", project)


def test_undefined_permission_is_denied_with_a_specific_reason(plain_user):
    decision = PermissionEngine(plain_user).check("does_not_exist")

    assert not decision.granted
    assert decision.reason == 'Permission "does_not_exist" not defined'


# ---------------------------------------------------------------------------
# system-admin
# ---------------------------------------------------------------------------
def test_system_admin_bypasses_every_scoped_check(system_admin, project):
    decision = PermissionEngine(system_admin).check("delete_projects", project)

    assert decision.granted
    assert decision.granted_by == "system_admin_role"
    assert decision.checks_performed[0] == "system_admin_check"


def test_system_admin_flag_satisfies_global_permissions(system_admin):
    assert has_permission(system_admin, "create_org")
    assert has_permission(system_admin, "system_admin_access")


def test_plain_user_fails_global_admin_permissions(plain_user):
    assert not has_permission(plain_user, "create_org")


# ---------------------------------------------------------------------------
# Public projects
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_any_authenticated_user_can_view_public_project_submissions(plain_user, project):
    project.privacy = Privacy.PUBLIC
    project.save(update_fields=["privacy"])

    decision = PermissionEngine(plain_user).check("view_project_submissions", project)

    assert decision.granted
    assert decision.granted_by == "public_project_implicit_viewer"
    assert decision.metadata["project_privacy"] == "public"


@pytest.mark.parametrize("permission", ["upload_submission", "download_isolates"])
def test_public_project_shortcut_only_applies_to_viewing_submissions(
    plain_user, project, permission
):
    project.privacy = Privacy.PUBLIC
    project.save(update_fields=["privacy"])

    assert not has_permission(plain_user, permission, project)


@pytest.mark.critical
def test_private_project_hides_submissions_from_strangers(plain_user, project):
    assert not has_permission(plain_user, "view_project_submissions", project)


# ---------------------------------------------------------------------------
# Organisation roles
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("org_role", "permission", "expected"),
    [
        (OrgRole.OWNER, "manage_org_settings", True),
        (OrgRole.ADMIN, "manage_org_settings", True),
        (OrgRole.VIEWER, "manage_org_settings", False),
        (OrgRole.VIEWER, "view_org_members", False),
        (OrgRole.VIEWER, "view_studies", True),
        (OrgRole.CONTRIBUTOR, "view_studies", True),
        (OrgRole.CONTRIBUTOR, "create_project", False),
        # org-partial is retained for API compatibility and grants nothing.
        (OrgRole.PARTIAL, "view_studies", False),
    ],
)
@pytest.mark.critical
def test_org_role_grants(organisation, project, user_factory, org_role, permission, expected):
    member = user_factory(f"{org_role}@example.org")
    add_org_member(organisation, member, org_role)

    decision = PermissionEngine(member).check(
        permission, organisation=organisation, project=project
    )

    assert decision.granted is expected


@pytest.mark.critical
def test_org_role_only_counts_inside_its_own_organisation(organisation, project, user_factory):
    other = Organisation.objects.create(name="Elsewhere")
    member = user_factory("elsewhere@example.org")
    add_org_member(other, member, OrgRole.OWNER)

    assert has_permission(member, "view_org_members", organisation=other)
    assert not has_permission(member, "view_org_members", organisation=organisation)
    # An owner of another organisation gains nothing on this project.
    assert not has_permission(member, "upload_submission", project)


@pytest.mark.critical
def test_soft_deleted_org_membership_grants_nothing(organisation, user_factory):
    member = user_factory("removed@example.org")
    membership = add_org_member(organisation, member, OrgRole.OWNER)
    membership.deleted_at = timezone.now()
    membership.save(update_fields=["deleted_at"])

    assert not has_permission(member, "view_org_members", organisation=organisation)


def test_org_role_without_a_resource_matches_any_organisation(organisation, user_factory):
    """List endpoints pass no project: holding the role anywhere is enough."""
    member = user_factory("org-viewer@example.org")
    add_org_member(organisation, member, OrgRole.VIEWER)

    decision = PermissionEngine(member).check("view_studies")

    assert decision.granted
    assert decision.granted_by == "org_role:agari-org-viewer"


# ---------------------------------------------------------------------------
# Project roles
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("project_role", "permission", "expected"),
    [
        (ProjectRole.ADMIN, "manage_project_users", True),
        (ProjectRole.ADMIN, "upload_submission", True),
        (ProjectRole.ADMIN, "publish_submission", True),
        (ProjectRole.CONTRIBUTOR, "manage_project_users", False),
        (ProjectRole.CONTRIBUTOR, "upload_submission", True),
        (ProjectRole.CONTRIBUTOR, "publish_submission", True),
        (ProjectRole.VIEWER, "view_project_submissions", True),
        (ProjectRole.VIEWER, "upload_submission", False),
        (ProjectRole.VIEWER, "publish_submission", False),
    ],
)
@pytest.mark.critical
def test_project_membership_grants(project, user_factory, project_role, permission, expected):
    member = user_factory(f"{project_role}@example.org")
    add_project_member(project, member, project_role)

    assert has_permission(member, permission, project) is expected


def test_project_role_only_counts_inside_its_own_project(project, pathogen, user_factory):
    other = Project.objects.create(
        name="Other project", organisation=project.organisation, pathogen=pathogen
    )
    member = user_factory("other-member@example.org")
    add_project_member(other, member, ProjectRole.ADMIN)

    assert has_permission(member, "upload_submission", other)
    assert not has_permission(member, "upload_submission", project)


@pytest.mark.critical
def test_soft_deleted_project_membership_grants_nothing(project, user_factory):
    member = user_factory("ex-member@example.org")
    membership = add_project_member(project, member, ProjectRole.ADMIN)
    membership.deleted_at = timezone.now()
    membership.save(update_fields=["deleted_at"])

    assert not has_permission(member, "upload_submission", project)


def test_project_scoped_permission_without_a_project_is_denied(project_admin):
    """No project in scope means a project-scoped permission cannot be granted."""
    assert not has_permission(project_admin, "upload_submission")


def test_nested_objects_resolve_their_project(project, project_admin):
    """The engine walks ``submission.project`` etc., so views can pass the row."""

    class Container:
        def __init__(self, project):
            self.project = project

    decision = PermissionEngine(project_admin).check("upload_submission", Container(project))

    assert decision.granted
    assert decision.project_id == str(project.pk)


# ---------------------------------------------------------------------------
# Decision payload (the shape ``/info/permissions/check`` returns)
# ---------------------------------------------------------------------------
def test_denial_carries_scope_and_required_roles(plain_user, organisation, project):
    decision = PermissionEngine(plain_user).check("upload_submission", project)

    assert not decision.granted
    assert decision.organisation_id == str(organisation.pk)
    assert decision.project_id == str(project.pk)

    details = decision.as_details()
    assert details["permission_checked"] == "upload_submission"
    assert details["access_granted_by"] is None
    assert "system-admin" in details["required_roles"]
    assert "attribute_role_check" in details["checks_performed"]


def test_denial_records_the_project_role_attributes_that_were_tried(plain_user, project):
    decision = PermissionEngine(plain_user).check("upload_submission", project)

    attribute_names = [check["attribute_name"] for check in decision.attribute_checks]
    assert "project-admin" in attribute_names
    assert all(check["runtime_check"] == "not_found" for check in decision.attribute_checks)


def test_grant_records_the_attribute_that_matched(project, project_admin):
    decision = PermissionEngine(project_admin).check("upload_submission", project)

    assert decision.granted_by == "attribute:project-admin"
    assert decision.attribute_checks[0]["runtime_check"] == "found"


def test_denial_reason_is_the_legacy_wording(plain_user, project):
    decision = PermissionEngine(plain_user).check("upload_submission", project)

    assert decision.reason.startswith("User does not hold any of the required roles")
    assert "for this resource" in decision.reason


def test_typo_permission_names_are_not_silently_accepted(plain_user, project):
    """``edit_project`` (singular) was a docstring typo in the legacy API."""
    decision = PermissionEngine(plain_user).check("edit_project", project)

    assert not decision.granted
    assert decision.reason == 'Permission "edit_project" not defined'


# ---------------------------------------------------------------------------
# Role lists and attributes (the /info/whoami contract)
# ---------------------------------------------------------------------------
def test_roles_for_returns_legacy_identifiers(organisation, project, org_owner):
    add_project_member(project, org_owner, ProjectRole.ADMIN)

    roles = roles_for(org_owner, organisation, project)

    assert roles == ["agari-org-owner", "attr-project-admin"]


def test_roles_for_is_registry_ordered(organisation, user_factory):
    user = user_factory("multi@example.org")
    add_org_member(organisation, user, OrgRole.VIEWER)
    project = Project.objects.create(name="Member project", organisation=organisation)
    add_project_member(project, user, ProjectRole.ADMIN)

    assert roles_for(user) == ["agari-org-viewer", "attr-project-admin"]


@pytest.mark.critical
def test_roles_for_is_empty_for_a_stranger(plain_user, organisation, project):
    assert roles_for(plain_user, organisation, project) == []


def test_system_admin_is_reported_as_a_role(system_admin):
    assert roles_for(system_admin) == ["system-admin"]


def test_user_attributes_use_the_legacy_attribute_names(project, project_admin):
    attributes = user_attributes(project_admin)

    assert attributes["project-admin"] == [str(project.pk)]
    assert attributes["project-contributor"] == []
    assert attributes["project-viewer"] == []


def test_user_attributes_are_empty_for_a_stranger(plain_user):
    assert user_attributes(plain_user) == {
        "project-admin": [],
        "project-contributor": [],
        "project-viewer": [],
    }


# ---------------------------------------------------------------------------
# The search visibility list
# ---------------------------------------------------------------------------
def test_accessible_project_ids_includes_org_projects(organisation, project, org_owner):
    assert accessible_project_ids(org_owner) == [str(project.pk)]


def test_accessible_project_ids_includes_direct_memberships(project, project_admin):
    assert accessible_project_ids(project_admin) == [str(project.pk)]


@pytest.mark.critical
def test_accessible_project_ids_is_empty_for_a_stranger(plain_user, project):
    # Public projects are *not* listed here: the search filter adds the open
    # visibilities separately, so the two mechanisms stay independent.
    assert accessible_project_ids(plain_user) == []


def test_accessible_project_ids_covers_every_project_for_system_admin(
    system_admin, organisation, pathogen
):
    first = Project.objects.create(name="One", organisation=organisation, pathogen=pathogen)
    second = Project.objects.create(name="Two", organisation=organisation, pathogen=pathogen)

    assert set(accessible_project_ids(system_admin)) == {str(first.pk), str(second.pk)}


def test_accessible_project_ids_ignores_soft_deleted_projects(organisation, project, org_owner):
    project.deleted_at = timezone.now()
    project.save(update_fields=["deleted_at"])

    assert accessible_project_ids(org_owner) == []

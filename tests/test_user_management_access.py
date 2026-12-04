"""Acting on someone else's account needs authority over *that* account.

Regression tests for two review findings:

* any member of an organisation (even a viewer) could ``PUT /users/<id>`` on
  another member and change their email — then request a sign-in link to the
  new address and become them;
* the user-management checks ran without an organisation, so an owner/admin
  of *any* organisation could view, disable, re-enable or permanently delete
  any account on the platform, the system administrator's included.
"""

from __future__ import annotations

import pytest

from apps.accounts.models import User
from apps.core.enums import OrgRole, ProjectRole
from apps.organisations.models import Organisation, OrganisationMembership
from tests.conftest import add_org_member, add_project_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def other_org(db) -> Organisation:
    return Organisation.objects.create(name="Elsewhere", abbreviation="EW")


@pytest.fixture
def member(organisation, user_factory) -> User:
    user = user_factory("member@example.org", name="Mem")
    add_org_member(organisation, user, OrgRole.VIEWER)
    return user


@pytest.fixture
def org_admin(organisation, user_factory) -> User:
    user = user_factory("org-admin@example.org")
    add_org_member(organisation, user, OrgRole.ADMIN)
    return user


@pytest.fixture
def foreign_admin(other_org, user_factory) -> User:
    """Owner/admin of an organisation the target has nothing to do with."""
    user = user_factory("foreign-admin@example.org")
    add_org_member(other_org, user, OrgRole.ADMIN)
    return user


def _refresh(user: User) -> User:
    return User.all_objects.get(pk=user.pk)


# ---------------------------------------------------------------------------
# 2. a fellow member cannot take over an account
# ---------------------------------------------------------------------------


def test_a_fellow_viewer_cannot_change_another_members_email(
    api, authenticate, organisation, member, user_factory
):
    attacker = user_factory("viewer@example.org")
    add_org_member(organisation, attacker, OrgRole.VIEWER)
    authenticate(attacker)

    response = api.put(f"/users/{member.pk}", {"email": "attacker-inbox@example.org"})

    assert response.status_code == 403
    assert _refresh(member).email == "member@example.org"


@pytest.mark.parametrize(
    "field,value",
    [("is_staff", True), ("attributes", {"groups": ["system-admin"]}), ("is_active", False)],
)
def test_a_fellow_viewer_cannot_change_privileged_fields(
    api, authenticate, organisation, member, user_factory, field, value
):
    attacker = user_factory("viewer@example.org")
    add_org_member(organisation, attacker, OrgRole.VIEWER)
    authenticate(attacker)

    assert api.put(f"/users/{member.pk}", {field: value}).status_code == 403


def test_an_org_admin_may_fix_a_members_name(api, authenticate, member, org_admin):
    authenticate(org_admin)

    response = api.put(f"/users/{member.pk}", {"name": "Member", "surname": "One"})

    assert response.status_code == 200
    assert _refresh(member).surname == "One"


@pytest.mark.parametrize(
    "field,value",
    [
        ("email", "admin-inbox@example.org"),
        ("is_staff", True),
        ("attributes", {"project-admin": ["x"]}),
        ("primary_organisation", None),
    ],
)
def test_even_an_org_admin_cannot_change_another_members_email_or_flags(
    api, authenticate, member, org_admin, field, value
):
    authenticate(org_admin)

    response = api.put(f"/users/{member.pk}", {field: value})

    assert response.status_code == 403
    assert field in response.json()["error"]
    assert _refresh(member).email == "member@example.org"


def test_a_system_admin_may_change_someones_email(api, authenticate, system_admin, member):
    authenticate(system_admin)

    response = api.put(f"/users/{member.pk}", {"email": "new-address@example.org"})

    assert response.status_code == 200
    assert _refresh(member).email == "new-address@example.org"


def test_people_still_edit_their_own_profile(api, authenticate, member):
    authenticate(member)

    assert api.put(f"/users/{member.pk}", {"bio": "hello"}).status_code == 200


# ---------------------------------------------------------------------------
# 3. an admin elsewhere has no say over this account
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/users/{id}"),
        ("get", "/users/{id}/roles"),
        ("put", "/users/{id}"),
        ("delete", "/users/{id}"),
        ("post", "/users/{id}"),
        ("delete", "/users/{id}/hard-delete"),
    ],
)
def test_an_admin_of_another_organisation_cannot_touch_the_account(
    api, authenticate, member, foreign_admin, method, path
):
    member.is_active = method != "post"  # the enable call needs a disabled target
    member.save(update_fields=["is_active"])
    authenticate(foreign_admin)

    response = getattr(api, method)(path.format(id=member.pk), {"name": "x"})

    assert response.status_code == 403
    member = _refresh(member)
    assert member.is_active is (method != "post")
    assert member.name == "Mem"


@pytest.mark.parametrize("path", ["/users/{id}", "/users/{id}/hard-delete"])
def test_no_org_admin_can_disable_or_delete_the_system_admin(
    api, authenticate, organisation, org_owner, system_admin, path
):
    # Even when the system admin is a member of the owner's organisation.
    add_org_member(organisation, system_admin, OrgRole.VIEWER)
    authenticate(org_owner)

    response = api.delete(path.format(id=system_admin.pk))

    assert response.status_code == 403
    assert _refresh(system_admin).is_active is True


def test_an_org_admin_cannot_view_the_system_admin_outside_their_org(
    api, authenticate, org_admin, system_admin
):
    authenticate(org_admin)

    assert api.get(f"/users/{system_admin.pk}").status_code == 403
    assert api.get(f"/users/{system_admin.pk}/roles").status_code == 403


def test_a_member_of_two_organisations_needs_both_admins(
    api, authenticate, member, org_admin, other_org
):
    add_org_member(other_org, member, OrgRole.VIEWER)
    authenticate(org_admin)

    assert api.get(f"/users/{member.pk}").status_code == 200  # viewing needs one
    assert api.delete(f"/users/{member.pk}").status_code == 403
    assert _refresh(member).is_active is True


def test_an_admin_cannot_disable_the_owner(api, authenticate, org_owner, org_admin):
    authenticate(org_admin)

    assert api.delete(f"/users/{org_owner.pk}").status_code == 403
    assert _refresh(org_owner).is_active is True


def test_only_a_system_admin_manages_an_account_with_no_organisation(
    api, authenticate, org_owner, user_factory, system_admin
):
    loner = user_factory("loner@example.org")

    authenticate(org_owner)
    assert api.delete(f"/users/{loner.pk}").status_code == 403

    authenticate(system_admin)
    assert api.delete(f"/users/{loner.pk}").status_code == 200


def test_a_project_member_belongs_to_the_projects_organisation(
    api, authenticate, project, user_factory, org_admin, foreign_admin
):
    contributor = user_factory("project-only@example.org")
    add_project_member(project, contributor, ProjectRole.CONTRIBUTOR)

    authenticate(foreign_admin)
    assert api.delete(f"/users/{contributor.pk}").status_code == 403

    authenticate(org_admin)
    assert api.delete(f"/users/{contributor.pk}").status_code == 200


def test_the_org_members_screen_still_works_for_its_own_admins(
    api, authenticate, member, org_owner
):
    """Disable, re-enable and delete — as the settings screen and UAT RBAC-07 do."""
    authenticate(org_owner)

    assert api.delete(f"/users/{member.pk}").status_code == 200
    assert _refresh(member).is_active is False
    assert api.post(f"/users/{member.pk}").status_code == 200
    assert _refresh(member).is_active is True
    assert api.get(f"/users/{member.pk}/roles").status_code == 200
    assert api.delete(f"/users/{member.pk}/hard-delete").status_code == 200
    assert not User.all_objects.filter(pk=member.pk).exists()


def test_a_membership_lookup_is_scoped_to_its_organisation(
    api, authenticate, organisation, member, foreign_admin, org_admin
):
    path = f"/organisations/{organisation.pk}/members/{member.pk}"

    authenticate(foreign_admin)
    assert api.get(path).status_code == 403

    authenticate(org_admin)
    assert api.get(path).status_code == 200


# ---------------------------------------------------------------------------
# organisation ownership
# ---------------------------------------------------------------------------


def test_an_admin_cannot_make_themselves_owner(
    api, authenticate, organisation, org_owner, org_admin
):
    authenticate(org_admin)

    response = api.post(
        f"/organisations/{organisation.pk}/members",
        {"user_id": str(org_admin.pk), "role": OrgRole.OWNER.value, "force_role": True},
    )

    assert response.status_code == 403
    organisation.refresh_from_db()
    assert organisation.owner_id == org_owner.pk
    assert OrganisationMembership.objects.get(user=org_owner).role == OrgRole.OWNER


def test_an_admin_cannot_demote_the_owner(api, authenticate, organisation, org_owner, org_admin):
    authenticate(org_admin)

    response = api.post(
        f"/organisations/{organisation.pk}/members",
        {"user_id": str(org_owner.pk), "role": OrgRole.VIEWER.value, "force_role": True},
    )

    assert response.status_code == 403
    assert OrganisationMembership.objects.get(user=org_owner).role == OrgRole.OWNER


def test_an_admin_cannot_remove_the_owner(api, authenticate, organisation, org_owner, org_admin):
    authenticate(org_admin)

    response = api.delete("/organisations/members", {"user_id": str(org_owner.pk)})

    assert response.status_code == 403
    assert OrganisationMembership.objects.filter(user=org_owner, deleted_at__isnull=True).exists()


def test_an_admin_still_changes_ordinary_roles(api, authenticate, organisation, member, org_admin):
    authenticate(org_admin)

    response = api.post(
        f"/organisations/{organisation.pk}/members",
        {"user_id": str(member.pk), "role": OrgRole.CONTRIBUTOR.value, "force_role": True},
    )

    assert response.status_code == 200
    assert OrganisationMembership.objects.get(user=member).role == OrgRole.CONTRIBUTOR


def test_removal_honours_organisation_id(
    api, authenticate, organisation, other_org, member, org_admin
):
    add_org_member(other_org, member, OrgRole.VIEWER)
    authenticate(org_admin)

    response = api.delete(
        "/organisations/members",
        {"user_id": str(member.pk), "organisation_id": str(organisation.pk)},
    )

    assert response.status_code == 200
    live = OrganisationMembership.objects.filter(user=member, deleted_at__isnull=True)
    assert list(live.values_list("organisation_id", flat=True)) == [other_org.pk]


# ---------------------------------------------------------------------------
# project creation and token claims
# ---------------------------------------------------------------------------


def test_a_project_lands_where_the_creator_may_create_it(
    api, authenticate, organisation, other_org, user_factory, pathogen
):
    from apps.projects.models import Project

    creator = user_factory("creator-admin@example.org")
    add_org_member(organisation, creator, OrgRole.ADMIN)
    add_org_member(other_org, creator, OrgRole.VIEWER)
    creator.primary_organisation = other_org
    creator.save(update_fields=["primary_organisation"])
    authenticate(creator)

    response = api.post("/projects/", {"name": "Placed", "pathogen_id": str(pathogen.pk)})

    assert response.status_code == 201
    assert Project.objects.get(name="Placed").organisation_id == organisation.pk


def test_stored_attributes_cannot_forge_token_claims(member):
    from apps.accounts.tokens import build_user_claims

    member.attributes = {
        "groups": ["system-admin"],
        "email": "forged@example.org",
        "project-admin": ["forged"],
        "exp": 9999999999,
        "token_type": "refresh",
        "sub": "someone-else",
        "favourite_colour": "teal",
    }
    member.save(update_fields=["attributes"])

    claims = build_user_claims(member)

    assert claims["groups"] == []
    assert claims["email"] == member.email
    assert claims["project-admin"] == []
    assert claims["sub"] == str(member.pk)
    assert "exp" not in claims and "token_type" not in claims
    assert claims["favourite_colour"] == "teal"  # harmless extras still pass through

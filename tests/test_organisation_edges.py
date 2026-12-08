"""Organisation endpoints: validation, missing rows and ownership edges."""

from __future__ import annotations

import uuid

import pytest

from apps.core.enums import OrgRole
from apps.organisations.models import Organisation, OrganisationMembership
from tests.conftest import add_org_member

pytestmark = pytest.mark.django_db

MISSING = uuid.uuid4()


def test_an_organisation_is_readable_by_anyone_and_missing_ones_are_404s(api, organisation):
    assert api.get(f"/organisations/{organisation.pk}").json()["name"] == organisation.name
    assert api.get(f"/organisations/{MISSING}").status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "body", "code"),
    [
        ("put", "/organisations/{org}", {}, 400),
        ("put", "/organisations/{missing}", {"about": "x"}, 404),
        ("put", "/organisations/{org}", {"name": ""}, 400),
        ("put", "/organisations/{org}", {"sharing_policy": "everyone"}, 400),
        ("put", "/organisations/{org}", {"name": "Taken"}, 409),
        ("delete", "/organisations/{missing}", None, 404),
        ("post", "/organisations/{org}/members", {}, 400),
        (
            "post",
            "/organisations/{org}/members",
            {"user_id": str(MISSING), "role": "org-viewer"},
            400,
        ),
        ("delete", "/organisations/members", {"organisation_id": "x"}, 400),
        ("post", "/organisations/{org}/owner", {}, 400),
        ("get", "/organisations/{org}/members/{missing}", None, 404),
    ],
)
def test_organisation_requests_are_validated(
    api, authenticate, system_admin, organisation, method, path, body, code
):
    Organisation.objects.create(name="Taken", abbreviation="TK")
    authenticate(system_admin)
    url = path.format(org=organisation.pk, missing=MISSING)

    response = (
        getattr(api, method)(url, body, format="json")
        if body is not None
        else getattr(api, method)(url)
    )

    assert response.status_code == code, response.json()


def test_an_owner_change_needs_users_that_exist(
    api, authenticate, system_admin, org_owner, organisation
):
    authenticate(system_admin)

    response = api.post(
        f"/organisations/{organisation.pk}/owner",
        {"current_owner_id": str(org_owner.pk), "new_owner_id": str(MISSING)},
        format="json",
    )

    assert response.status_code == 400
    assert response.json()["error"] == f"User {MISSING} not found"


def test_the_owner_cannot_be_offered_their_own_organisation(
    api, authenticate, system_admin, org_owner, organisation, plain_user
):
    authenticate(system_admin)

    response = api.post(
        f"/organisations/{organisation.pk}/owner",
        {"current_owner_id": str(plain_user.pk), "new_owner_id": str(org_owner.pk)},
        format="json",
    )

    assert response.json() == {"error": "That user is already the owner of this organisation."}


def test_removing_a_member_of_several_organisations_needs_the_organisation(
    api, authenticate, organisation, org_owner, plain_user
):
    other = Organisation.objects.create(name="Other", abbreviation="OT")
    add_org_member(organisation, plain_user, OrgRole.VIEWER)
    add_org_member(other, plain_user, OrgRole.VIEWER)
    add_org_member(other, org_owner, OrgRole.ADMIN)
    authenticate(org_owner)

    response = api.delete("/organisations/members", {"user_id": str(plain_user.pk)}, format="json")

    assert response.status_code == 400
    assert "several organisations" in response.json()["error"]


def test_making_someone_owner_demotes_the_previous_owner(organisation, org_owner, plain_user):
    from apps.organisations.services import add_org_member as add

    add(organisation, plain_user, OrgRole.OWNER)

    roles = dict(
        OrganisationMembership.objects.filter(
            organisation=organisation, deleted_at__isnull=True
        ).values_list("user__email", "role")
    )
    assert roles[plain_user.email] == OrgRole.OWNER
    assert roles[org_owner.email] == OrgRole.ADMIN

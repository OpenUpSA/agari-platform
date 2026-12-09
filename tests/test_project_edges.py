"""Project endpoints: validation, missing rows and the organisation choice."""

from __future__ import annotations

import uuid

import pytest

from apps.core.enums import OrgRole, ProjectRole
from apps.projects.models import Project, ProjectMembership
from tests.conftest import add_org_member, add_project_member

pytestmark = pytest.mark.django_db

MISSING = uuid.uuid4()


def test_a_pathogen_filter_narrows_the_list(api, authenticate, system_admin, project, pathogen):
    authenticate(system_admin)

    hits = api.get("/projects/", {"pathogen_id": str(pathogen.pk)}).json()
    misses = api.get("/projects/", {"organisation_id": str(uuid.uuid4())}).json()

    assert str(project.pk) in str(hits)
    assert str(project.pk) not in str(misses)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"description": "no name"}, "Project name is required"),
        ({"name": "P"}, "Associated pathogen_id is required"),
        ({"name": "P", "pathogen_id": str(MISSING)}, f'Pathogen with id "{MISSING}" not found'),
    ],
)
def test_creating_a_project_validates_its_body(
    api, authenticate, org_owner, pathogen, body, message
):
    authenticate(org_owner)

    response = api.post("/projects/", body, format="json")

    assert response.status_code == 400
    assert response.json()["error"] == message


def test_creating_a_project_validates_the_privacy(api, authenticate, org_owner, pathogen):
    authenticate(org_owner)

    response = api.post(
        "/projects/",
        {"name": "P", "pathogen_id": str(pathogen.pk), "privacy": "secret"},
        format="json",
    )

    assert response.status_code == 400


def test_a_project_lands_in_an_organisation_where_the_role_is_held(
    api, authenticate, organisation, pathogen, user_factory
):
    from apps.organisations.models import Organisation

    elsewhere = Organisation.objects.create(name="Elsewhere", abbreviation="EW")
    user = user_factory("two-orgs@example.org")
    add_org_member(organisation, user, OrgRole.VIEWER)  # primary, but cannot create
    add_org_member(elsewhere, user, OrgRole.ADMIN)
    user.primary_organisation = organisation
    user.save()
    authenticate(user)

    response = api.post("/projects/", {"name": "P", "pathogen_id": str(pathogen.pk)}, format="json")

    assert response.status_code == 201, response.json()
    assert Project.objects.get(name="P").organisation == elsewhere


def test_a_viewer_everywhere_is_refused_in_their_own_organisation(
    api, authenticate, organisation, pathogen, user_factory
):
    user = user_factory("viewer-only@example.org")
    add_org_member(organisation, user, OrgRole.VIEWER)
    authenticate(user)

    response = api.post("/projects/", {"name": "P", "pathogen_id": str(pathogen.pk)}, format="json")

    assert response.status_code == 403


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"name": ""}, "Project name cannot be empty"),
        ({"pathogen_id": str(MISSING)}, f'Pathogen with id "{MISSING}" not found'),
        ({"privacy": "secret"}, "privacy must be one of: public, private, semi-private"),
        ({"unknown": 1}, "No valid fields provided for update"),
    ],
)
def test_updating_a_project_validates_its_body(
    api, authenticate, system_admin, project, body, message
):
    authenticate(system_admin)

    response = api.put(f"/projects/{project.pk}", body, format="json")

    assert response.status_code == 400
    assert response.json()["error"] == message


def test_updating_a_project_without_changing_its_privacy_logs_nothing(
    api, authenticate, system_admin, project, pathogen
):
    from apps.activity.models import ActivityLog

    authenticate(system_admin)

    response = api.put(
        f"/projects/{project.pk}",
        {"privacy": project.privacy, "description": None, "pathogen_id": str(pathogen.pk)},
        format="json",
    )

    assert response.status_code == 200
    assert not ActivityLog.objects.filter(log_type="project_privacy").exists()


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("put", "/projects/{missing}", {"name": "x"}),
        ("delete", "/projects/{missing}", None),
        ("delete", "/projects/{missing}?hard=true", None),
        ("get", "/projects/{deleted}/users", None),
        ("post", "/projects/{deleted}/users", {"user_id": "x"}),
        ("delete", "/projects/{deleted}/users/{missing}", None),
        ("get", "/projects/{deleted}/members/{missing}", None),
        ("get", "/projects/{project}/members/{missing}", None),
    ],
)
def test_missing_projects_and_members_are_404s(
    api, authenticate, system_admin, project, organisation, pathogen, method, path, body
):
    deleted = Project.objects.create(name="Gone", organisation=organisation, pathogen=pathogen)
    deleted.delete()
    authenticate(system_admin)
    url = path.format(missing=MISSING, deleted=deleted.pk, project=project.pk)

    response = getattr(api, method)(url, body, format="json") if body else getattr(api, method)(url)

    assert response.status_code == 404, response.json()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"role": "project-admin"}, "user_id and valid role"),
        ({"user_id": "x", "role": "boss"}, "user_id and valid role"),
        ({"user_id": "x", "role": "project-viewer"}, "redirect_uri is required"),
    ],
)
def test_adding_a_project_user_validates_its_body(
    api, authenticate, system_admin, project, body, message
):
    authenticate(system_admin)

    response = api.post(f"/projects/{project.pk}/users", body, format="json")

    assert response.status_code == 400
    assert message in response.json()["error"]


def test_adding_a_project_user_needs_a_body_and_a_real_user(
    api, authenticate, system_admin, project
):
    authenticate(system_admin)
    url = f"/projects/{project.pk}/users"

    assert api.post(url, {}, format="json").status_code == 400
    response = api.post(
        url,
        {"user_id": str(MISSING), "role": "project-viewer", "redirect_uri": "https://x"},
        format="json",
    )
    assert response.status_code == 404


def test_force_role_changes_an_existing_role(api, authenticate, system_admin, project, plain_user):
    add_project_member(project, plain_user, ProjectRole.VIEWER)
    authenticate(system_admin)

    response = api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(plain_user.pk),
            "role": "project-contributor",
            "redirect_uri": "https://x",
            "force_role": True,
        },
        format="json",
    )

    assert response.status_code == 200
    membership = ProjectMembership.objects.get(project=project, user=plain_user, deleted_at=None)
    assert membership.role == ProjectRole.CONTRIBUTOR


def test_an_unknown_project_role_is_refused():
    from apps.projects.services import add_project_member as add

    with pytest.raises(ValueError, match="Unknown project role"):
        add(None, None, "boss")


def test_removing_someone_who_is_not_a_member(api, authenticate, system_admin, project, plain_user):
    authenticate(system_admin)

    response = api.delete(f"/projects/{project.pk}/users/{plain_user.pk}")

    assert response.json() == {"message": "User was not associated with the project"}


def test_malformed_ids_are_400s_not_500s(api, authenticate, org_owner, system_admin, project):
    authenticate(org_owner)
    created = api.post("/projects/", {"name": "P", "pathogen_id": "abc"}, format="json")
    authenticate(system_admin)
    updated = api.put(f"/projects/{project.pk}", {"pathogen_id": "abc"}, format="json")
    listed = api.get("/projects/", {"organisation_id": "abc"})
    listed_by_pathogen = api.get("/projects/", {"pathogen_id": "abc"})

    assert created.json() == {"error": 'Pathogen with id "abc" not found'}
    assert updated.json() == {"error": 'Pathogen with id "abc" not found'}
    assert listed.json() == {"error": "Invalid organisation_id format: abc. Must be a valid UUID."}
    assert listed_by_pathogen.status_code == 400


def test_an_empty_update_and_a_rename(api, authenticate, system_admin, project):
    authenticate(system_admin)

    assert api.put(f"/projects/{project.pk}", {}, format="json").status_code == 400
    renamed = api.put(f"/projects/{project.pk}", {"name": "Renamed"}, format="json")
    assert renamed.json()["project"]["name"] == "Renamed"


def test_a_system_admin_without_an_organisation_cannot_create_a_project(
    api, authenticate, system_admin, pathogen
):
    authenticate(system_admin)

    response = api.post("/projects/", {"name": "P", "pathogen_id": str(pathogen.pk)}, format="json")

    assert response.json() == {"error": "User does not belong to any organization"}


def test_a_hard_delete_removes_the_row(api, authenticate, system_admin, project):
    authenticate(system_admin)

    response = api.delete(f"/projects/{project.pk}?hard=true")

    assert response.json()["delete_type"] == "hard"
    assert not Project.all_objects.filter(pk=project.pk).exists()


def test_organisation_members_appear_in_the_project_role_buckets(
    api, authenticate, system_admin, project, user_factory
):
    org_admin = user_factory("bucket-admin@example.org")
    add_org_member(project.organisation, org_admin, OrgRole.ADMIN)
    partial = user_factory("bucket-partial@example.org")
    add_org_member(project.organisation, partial, OrgRole.PARTIAL)  # implies nothing
    authenticate(system_admin)

    payload = api.get(f"/projects/{project.pk}/users").json()

    admins = {user["email"] for user in payload["project_admins"]}
    assert "bucket-admin@example.org" in admins
    assert "bucket-partial@example.org" not in str(payload)


def test_without_a_granting_organisation_the_primary_one_is_offered(organisation, user_factory):
    from apps.projects.views import _organisation_for_new_project

    user = user_factory("no-grant@example.org")
    add_org_member(organisation, user, OrgRole.VIEWER)

    # The caller's permission check then refuses it.
    assert _organisation_for_new_project(user) == organisation


def test_adding_a_member_with_the_role_they_hold_changes_nothing(project, plain_user):
    from apps.projects.services import add_project_member as add

    first = add(project, plain_user, ProjectRole.VIEWER)
    again = add(project, plain_user, ProjectRole.VIEWER)

    assert again.pk == first.pk and again.role == ProjectRole.VIEWER

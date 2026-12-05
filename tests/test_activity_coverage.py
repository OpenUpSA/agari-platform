"""The activity log records what the UAT guide expects it to.

PROJ-01/PROJ-04/PROF-04 (project created and deleted, in the organisation log),
RBAC-03/SUBM-08 (publish and unpublish, against the project and the acting
user), SUBM-09 (submission deleted) and PROF-03/PROF-04 (members added and
removed).
"""

from __future__ import annotations

import json
import uuid

import pytest

from apps.activity.models import ActivityLog
from apps.core.enums import IsolateStatus, OrgRole, ProjectRole, SubmissionStatus
from apps.submissions.models import Isolate, Submission
from tests.conftest import add_org_member

pytestmark = pytest.mark.django_db


def _entries(resource_id, log_type) -> list[dict]:
    return [
        json.loads(row.log_entry)
        for row in ActivityLog.objects.filter(resource_id=resource_id, log_type=log_type)
    ]


def test_creating_and_deleting_a_project_is_in_the_organisation_log(
    api, authenticate, org_owner, organisation, pathogen
):
    authenticate(org_owner)
    created = api.post("/projects/", {"name": "Disposable", "pathogen_id": str(pathogen.pk)})
    assert created.status_code == 201
    project_id = created.json()["project"]["id"]

    assert api.delete(f"/projects/{project_id}").status_code == 200

    (made,) = _entries(organisation.pk, "project_created")
    (gone,) = _entries(organisation.pk, "project_deleted")
    for entry in (made, gone):
        assert entry["project_name"] == "Disposable"
        assert entry["action_email"] == org_owner.email


def test_a_privacy_change_is_logged_on_the_project(api, authenticate, org_owner, project):
    authenticate(org_owner)

    assert api.put(f"/projects/{project.pk}", {"privacy": "public"}).status_code == 200

    (entry,) = _entries(project.pk, "project_privacy")
    assert entry["new_privacy"] == "public"


def test_publish_and_unpublish_are_logged_against_the_project_and_user(
    api, authenticate, project, project_admin
):
    submission = Submission.objects.create(
        project=project, submission_name="Batch", status=SubmissionStatus.VALIDATED
    )
    Isolate.objects.create(
        submission=submission,
        tsv_row=1,
        isolate_id="I-1",
        isolate_data={"isolate_id": "I-1"},
        object_id=uuid.uuid4(),
        status=IsolateStatus.VALIDATED,
    )
    authenticate(project_admin)
    base = f"/projects/{project.pk}/submissions/{submission.pk}"

    assert api.post(f"{base}/publish2").status_code == 200
    assert api.post(f"{base}/unpublish2").status_code == 200

    for log_type in ("submission_published", "submission_unpublished"):
        (on_project,) = _entries(project.pk, log_type)
        (on_submission,) = _entries(submission.pk, log_type)
        assert on_project == on_submission
        assert on_project["action_email"] == project_admin.email
        assert on_project["submission_name"] == "Batch"


def test_deleting_a_submission_is_logged_on_the_project(api, authenticate, project, project_admin):
    submission = Submission.objects.create(project=project, submission_name="Doomed")
    authenticate(project_admin)

    assert api.delete(f"/projects/{project.pk}/submissions2/{submission.pk}").status_code == 200

    (entry,) = _entries(project.pk, "submission_deleted")
    assert entry["submission_name"] == "Doomed"
    assert entry["action_email"] == project_admin.email


def test_project_member_changes_are_logged(api, authenticate, project, project_admin, user_factory):
    newcomer = user_factory("newcomer@example.org")
    authenticate(project_admin)

    added = api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(newcomer.pk),
            "role": ProjectRole.VIEWER.value,
            "force_role": True,
            "redirect_uri": "http://localhost:5173",
        },
    )
    assert added.status_code == 200
    assert api.delete(f"/projects/{project.pk}/users/{newcomer.pk}").status_code == 200

    assert _entries(project.pk, "user_added")[0]["email"] == newcomer.email
    assert _entries(project.pk, "project_user_deleted")[0]["email"] == newcomer.email


def test_organisation_member_changes_are_logged(
    api, authenticate, organisation, org_owner, user_factory
):
    member = user_factory("org-newcomer@example.org")
    authenticate(org_owner)

    added = api.post(
        f"/organisations/{organisation.pk}/members",
        {"user_id": str(member.pk), "role": OrgRole.VIEWER.value, "force_role": True},
    )
    assert added.status_code == 200
    removed = api.delete(
        "/organisations/members",
        {"user_id": str(member.pk), "organisation_id": str(organisation.pk)},
    )
    assert removed.status_code == 200

    assert _entries(organisation.pk, "org_user_added")[0]["email"] == member.email
    assert _entries(organisation.pk, "org_user_removed")[0]["email"] == member.email


def test_add_org_member_helper_is_unchanged(organisation, user_factory):
    """Direct service calls (seeding) stay silent: only API actions are logged."""
    add_org_member(organisation, user_factory("seeded@example.org"), OrgRole.VIEWER)

    assert not ActivityLog.objects.filter(resource_id=organisation.pk).exists()

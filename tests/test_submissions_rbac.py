"""Submission RBAC matrices: deletion, unpublishing, draft visibility, semi-private.

Ported from the legacy Flask suite (``agari-folio/test/test_submissions_rbac.py``),
whose scenarios were the contract for submission authorisation. Draft
visibility follows the UAT RBAC matrix: contributors see and act on their own
drafts, viewers see none, project admins and org owners/admins see all.

Everything else mirrors the old expectations: strangers on a private or
semi-private project see nothing, viewers may read but never write, and only
people who may run the project may delete or unpublish a submission.
"""

from __future__ import annotations

import pytest

from apps.core.enums import IsolateStatus, Privacy, SubmissionStatus
from apps.submissions.models import Isolate, Submission
from tests.conftest import add_project_member

pytestmark = pytest.mark.django_db


def _names(response) -> list[str]:
    return [row["submission_name"] for row in response.data["submissions"]]


def _make_published(submission: Submission, count: int = 2) -> Submission:
    """Force ``submission`` to *published* with ``count`` published isolates.

    The legacy suite did the same with a raw ``UPDATE``: these tests are about
    who may act on the row, not about the validation pipeline that normally
    gets it there.
    """
    submission.status = SubmissionStatus.PUBLISHED
    submission.save(update_fields=["status", "updated_at"])
    for row in range(1, count + 1):
        Isolate.objects.create(
            submission=submission,
            tsv_row=row,
            isolate_id=f"ISO-{row}",
            isolate_data={"isolate_id": f"ISO-{row}"},
            status=IsolateStatus.PUBLISHED,
        )
    return submission


@pytest.fixture
def contributor(project, user_factory):
    """A project contributor: may upload and validate, but not manage members."""
    user = user_factory("contributor@example.org")
    add_project_member(project, user, "project-contributor")
    return user


@pytest.fixture
def base(project):
    """List/detail routes."""
    return f"/projects/{project.pk}/submissions"


@pytest.fixture
def writes(project):
    """Upload/validate/publish/isolate routes — the legacy ``submissions`` spelling."""
    return f"/projects/{project.pk}/submissions"


@pytest.fixture
def submission(api, authenticate, contributor, base) -> Submission:
    authenticate(contributor)
    response = api.post(
        base,
        {"submission_name": "Batch 1", "user_id": str(contributor.pk)},
        format="json",
    )
    assert response.status_code == 201, response.data
    return Submission.objects.get(pk=response.data["submission"]["id"])


@pytest.fixture
def other_contributor(project, user_factory):
    """A second contributor on the same project — the 'someone else' in the matrix."""
    user = user_factory("colleague@example.org")
    add_project_member(project, user, "project-contributor")
    return user


@pytest.fixture
def other_submission(api, authenticate, other_contributor, base) -> Submission:
    authenticate(other_contributor)
    response = api.post(
        base,
        {"submission_name": "Colleague batch", "user_id": str(other_contributor.pk)},
        format="json",
    )
    assert response.status_code == 201, response.data
    return Submission.objects.get(pk=response.data["submission"]["id"])


@pytest.fixture
def viewer(project, user_factory):
    user = user_factory("viewer@example.org")
    add_project_member(project, user, "project-viewer")
    return user


# ---------------------------------------------------------------------------
# Draft visibility
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_a_contributor_sees_only_their_own_drafts(
    api, authenticate, contributor, base, submission, other_submission
):
    """UAT RBAC matrix: a Contributor views their own drafts, not other people's."""
    authenticate(contributor)

    response = api.get(base)

    assert response.status_code == 200
    assert _names(response) == ["Batch 1"]
    assert api.get(f"{base}/{other_submission.pk}").status_code == 404


@pytest.mark.critical
def test_a_contributor_cannot_touch_someone_elses_draft(
    api, authenticate, contributor, base, writes, other_submission
):
    """Publishing, renaming, validating or deleting another contributor's draft."""
    authenticate(contributor)
    pk = other_submission.pk

    assert api.post(f"{writes}/{pk}/publish").status_code == 404
    assert api.put(f"{base}/{pk}", {"submission_name": "x"}, format="json").status_code == 404
    assert api.post(f"{writes}/{pk}/validate").status_code == 404
    assert api.delete(f"{base}/{pk}").status_code == 404
    assert Submission.objects.filter(pk=pk, submission_name="Colleague batch").exists()


@pytest.mark.critical
def test_a_viewer_sees_no_drafts(api, authenticate, viewer, base, writes, submission):
    """UAT RBAC matrix: a Viewer sees published data only."""
    authenticate(viewer)

    listing = api.get(base)
    assert listing.status_code == 200
    assert _names(listing) == []
    assert api.get(f"{base}/{submission.pk}").status_code == 404
    assert api.get(f"{writes}/{submission.pk}/isolates").status_code == 404


@pytest.mark.critical
def test_a_viewer_sees_published_submissions(api, authenticate, viewer, base, submission):
    _make_published(submission)
    authenticate(viewer)

    assert _names(api.get(base)) == ["Batch 1"]
    assert api.get(f"{base}/{submission.pk}").status_code == 200


@pytest.mark.critical
def test_a_project_admin_sees_and_publishes_any_draft(
    api, authenticate, project_admin, base, other_submission
):
    authenticate(project_admin)

    assert _names(api.get(base)) == ["Colleague batch"]
    assert api.get(f"{base}/{other_submission.pk}").status_code == 200


@pytest.mark.critical
def test_an_org_contributor_lists_their_own_submissions(
    api, authenticate, organisation, base, user_factory, submission
):
    from apps.core.enums import OrgRole
    from tests.conftest import add_org_member

    org_contributor = user_factory("org-contributor@example.org")
    add_org_member(organisation, org_contributor, OrgRole.CONTRIBUTOR)
    authenticate(org_contributor)
    created = api.post(base, {"submission_name": "Org batch"}, format="json")
    assert created.status_code == 201

    listing = api.get(base)

    assert listing.status_code == 200
    assert _names(listing) == ["Org batch"], "their own draft, not the contributor's"


@pytest.mark.critical
def test_an_org_manager_sees_drafts_of_an_org_project(
    api, authenticate, org_owner, base, submission
):
    """Org owners/admins may edit any project of their org, so they see drafts."""
    authenticate(org_owner)

    response = api.get(base)

    assert response.status_code == 200
    assert _names(response) == ["Batch 1"]


@pytest.mark.critical
def test_a_stranger_sees_nothing_on_a_private_project(
    api, authenticate, plain_user, base, submission
):
    authenticate(plain_user)

    listing = api.get(base)
    assert listing.status_code == 403
    assert listing.data["error"] == "Permission denied"

    detail = api.get(f"{base}/{submission.pk}")
    assert detail.status_code == 403


@pytest.mark.critical
def test_a_public_project_shares_published_work_but_keeps_drafts_private(
    api, authenticate, contributor, plain_user, project, base, submission
):
    """External users get the implicit viewer role — published rows only."""
    project.privacy = Privacy.PUBLIC
    project.save(update_fields=["privacy"])
    submission.status = SubmissionStatus.PUBLISHED
    submission.save(update_fields=["status", "updated_at"])

    authenticate(contributor)
    created = api.post(
        base, {"submission_name": "Hidden draft", "user_id": str(contributor.pk)}, format="json"
    )
    assert created.status_code == 201

    authenticate(plain_user)
    response = api.get(base)

    assert response.status_code == 200
    assert _names(response) == ["Batch 1"]


# ---------------------------------------------------------------------------
# DELETE
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_a_contributor_can_delete_their_own_draft(
    api, authenticate, contributor, base, submission, search
):
    authenticate(contributor)

    response = api.delete(f"{base}/{submission.pk}")

    assert response.status_code == 200
    assert "deleted successfully" in response.data["message"]
    assert not Submission.objects.filter(pk=submission.pk).exists()


@pytest.mark.critical
def test_a_contributor_cannot_delete_a_colleagues_draft(
    api, authenticate, contributor, base, other_submission, search
):
    authenticate(contributor)

    response = api.delete(f"{base}/{other_submission.pk}")

    # Legacy answered 404 rather than 403 so the API never leaked existence.
    assert response.status_code == 404
    assert response.data == {"error": "Submission not found"}
    assert Submission.objects.filter(pk=other_submission.pk).exists()


@pytest.mark.critical
def test_a_project_admin_can_delete_any_draft(
    api, authenticate, project_admin, base, submission, search
):
    authenticate(project_admin)

    response = api.delete(f"{base}/{submission.pk}")

    assert response.status_code == 200
    assert not Submission.objects.filter(pk=submission.pk).exists()


@pytest.mark.critical
def test_a_viewer_cannot_delete_a_draft(api, authenticate, viewer, base, submission):
    authenticate(viewer)

    response = api.delete(f"{base}/{submission.pk}")

    assert response.status_code == 403
    assert response.data["error"] == "Permission denied"
    assert Submission.objects.filter(pk=submission.pk).exists()


def test_a_stranger_cannot_delete_from_a_private_project(
    api, authenticate, plain_user, base, submission
):
    authenticate(plain_user)

    response = api.delete(f"{base}/{submission.pk}")

    assert response.status_code == 403
    assert Submission.objects.filter(pk=submission.pk).exists()


# ---------------------------------------------------------------------------
# unpublish
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_a_contributor_can_unpublish_their_submission(
    api, authenticate, contributor, writes, submission, search
):
    _make_published(submission)
    authenticate(contributor)

    response = api.post(f"{writes}/{submission.pk}/unpublish")

    assert response.status_code == 200
    assert "2 isolates reverted" in response.data["message"]
    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.VALIDATED
    assert not Isolate.objects.filter(
        submission=submission, status=IsolateStatus.PUBLISHED
    ).exists()


def test_a_project_admin_can_unpublish_any_submission(
    api, authenticate, project_admin, writes, other_submission, search
):
    _make_published(other_submission)
    authenticate(project_admin)

    response = api.post(f"{writes}/{other_submission.pk}/unpublish")

    assert response.status_code == 200
    assert "2 isolates reverted" in response.data["message"]


@pytest.mark.critical
def test_a_viewer_cannot_unpublish(api, authenticate, viewer, writes, submission, search):
    _make_published(submission)
    authenticate(viewer)

    response = api.post(f"{writes}/{submission.pk}/unpublish")

    assert response.status_code == 403
    assert response.data["error"] == "Permission denied"
    assert Isolate.objects.filter(submission=submission, status=IsolateStatus.PUBLISHED).exists()


def test_a_stranger_cannot_unpublish(api, authenticate, plain_user, writes, submission, search):
    _make_published(submission)
    authenticate(plain_user)

    response = api.post(f"{writes}/{submission.pk}/unpublish")

    assert response.status_code == 403
    assert Isolate.objects.filter(submission=submission, status=IsolateStatus.PUBLISHED).exists()


@pytest.mark.critical
def test_a_contributor_cannot_unpublish_a_colleagues_submission(
    api, authenticate, contributor, writes, other_submission, search
):
    """Legacy ownership rule: only your own rows — or an admin's — unpublish."""
    _make_published(other_submission)
    authenticate(contributor)

    response = api.post(f"{writes}/{other_submission.pk}/unpublish")

    # 404 rather than 403: never confirm a colleague's submission exists.
    assert response.status_code == 404
    assert response.data == {"error": "Submission not found"}
    assert Isolate.objects.filter(
        submission=other_submission, status=IsolateStatus.PUBLISHED
    ).exists()


# ---------------------------------------------------------------------------
# Semi-private projects
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_a_semi_private_project_hides_submissions_from_strangers(
    api, authenticate, plain_user, project, base, submission
):
    """Semi-private listing lives in the project directory, not the data."""
    project.privacy = Privacy.SEMI_PRIVATE
    project.save(update_fields=["privacy"])
    authenticate(plain_user)

    response = api.get(base)

    assert response.status_code == 403
    assert response.data["error"] == "Permission denied"


@pytest.mark.critical
def test_members_use_a_semi_private_project_exactly_like_a_private_one(
    api, authenticate, contributor, project, base, submission
):
    project.privacy = Privacy.SEMI_PRIVATE
    project.save(update_fields=["privacy"])
    authenticate(contributor)

    listing = api.get(base)
    assert listing.status_code == 200
    assert _names(listing) == ["Batch 1"]

    detail = api.get(f"{base}/{submission.pk}")
    assert detail.status_code == 200


@pytest.mark.critical
def test_a_semi_private_project_is_for_members_only(
    api, authenticate, project, plain_user, project_admin
):
    """UAT RBAC-05/06: semi-private project pages are limited to members; the
    aggregated data reaches everyone through the dashboard instead."""
    project.privacy = Privacy.SEMI_PRIVATE
    project.save(update_fields=["privacy"])

    def listed() -> bool:
        payload = api.get("/projects/").json()
        return any(item["id"] == str(project.pk) for item in payload["projects"])

    assert not listed(), "anonymous"
    authenticate(plain_user)
    assert not listed(), "signed in, no role"
    assert api.get(f"/projects/{project.pk}").status_code in (403, 404)
    authenticate(project_admin)
    assert listed(), "member"

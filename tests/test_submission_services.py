"""Branches of ``apps.submissions.services`` the API tests do not reach."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser

from apps.accounts.admin import UserCreationForm
from apps.core.enums import IsolateStatus, OrgRole, SubmissionStatus
from apps.pathogens.models import Pathogen
from apps.submissions import services
from apps.submissions.models import Isolate, Submission, SubmissionFile
from apps.submissions.tsv import TsvParseError
from tests.conftest import add_org_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def submission(project, plain_user):
    return Submission.objects.create(project=project, submission_name="S", user=plain_user)


@pytest.mark.critical
def test_anonymous_callers_see_no_drafts_and_may_not_upload(project):
    assert services.sees_all_drafts(project, AnonymousUser()) is False
    assert services.may_upload(project, AnonymousUser()) is False


def test_system_admins_and_org_managers_see_all_drafts(project, system_admin, user_factory):
    org_admin = user_factory("org-admin@example.org")
    add_org_member(project.organisation, org_admin, OrgRole.ADMIN)
    viewer = user_factory("org-viewer@example.org")
    add_org_member(project.organisation, viewer, OrgRole.VIEWER)

    assert services.sees_all_drafts(project, system_admin)
    assert services.sees_all_drafts(project, org_admin)
    assert not services.sees_all_drafts(project, viewer)


@pytest.mark.critical
def test_readers_who_cannot_edit_see_published_isolates_only(submission, user_factory):
    Isolate.objects.create(submission=submission, isolate_id="A", status=IsolateStatus.PUBLISHED)
    Isolate.objects.create(submission=submission, isolate_id="B", status=IsolateStatus.VALIDATED)
    submission.status = SubmissionStatus.PUBLISHED
    submission.save()

    reader = user_factory("reader@example.org")
    visible = services.visible_isolates(submission, reader)

    assert list(visible.values_list("isolate_id", flat=True)) == ["A"]


def test_a_file_summary_names_its_isolate(submission):
    isolate = Isolate.objects.create(submission=submission, isolate_id="A")
    part = SubmissionFile.objects.create(
        submission=submission, isolate=isolate, filename="A.fa", file_type="fasta"
    )

    assert services.file_summary(part)["isolate_id"] == str(isolate.pk)


@pytest.mark.critical
def test_parse_tsv_reports_a_pathogen_without_a_schema(submission):
    Pathogen.objects.filter(pk=submission.project.pathogen_id).update(schema=None)
    submission.project.pathogen.refresh_from_db()

    with pytest.raises(TsvParseError):
        services.parse_tsv(submission, "isolate_id\nA\n")


def test_rows_without_an_isolate_id_are_kept(submission, settings):
    settings.ALLOW_DUPLICATE_ISOLATE_IDS = False

    summary = services.replace_isolates(
        submission,
        rows=[{"isolate_id": ""}, {"isolate_id": "A"}],
        split_on_fasta_headers=False,
        schema={"type": "object"},
    )

    assert summary["total_isolates"] == 2
    assert sorted(Isolate.objects.values_list("isolate_id", flat=True)) == ["", "A"]


def test_the_admin_user_form_saves_when_asked_to_commit():
    form = UserCreationForm(data={"email": "Form@Example.org", "username": "form"})
    assert form.is_valid(), form.errors

    user = form.save()

    assert user.pk and user.email == "form@example.org"

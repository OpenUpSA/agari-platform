"""Every registered admin page renders, over data that reaches its branches.

The admin is read-mostly and hand-written display methods are where it breaks
(a missing related object, an error stored as a dict rather than a list). This
opens the changelist, a search, every change page and every add page of every
registered model as a superuser.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from django.contrib import admin
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django_tasks_db.backend import DatabaseBackend
from django_tasks_db.models import DBTaskResult

from apps.activity.models import ActivityLog
from apps.core.enums import (
    ActivityType,
    FileType,
    InvitationStatus,
    InvitationType,
    IsolateStatus,
    OrgRole,
    ProjectRole,
    SubmissionStatus,
)
from apps.invites.models import Invitation, generate_token, hash_token
from apps.submissions.models import Isolate, Submission, SubmissionFile
from apps.submissions.tasks import validate_sequences
from tests.conftest import add_org_member, add_project_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin_data(project, plain_user):
    add_org_member(project.organisation, plain_user, OrgRole.VIEWER)
    add_project_member(project, plain_user, ProjectRole.CONTRIBUTOR)
    owned = Submission.objects.create(
        project=project, submission_name="Owned", user=plain_user, status=SubmissionStatus.ERROR
    )
    orphan = Submission.objects.create(project=project, submission_name="Orphan", status="odd")
    Isolate.objects.create(
        submission=owned, isolate_id="LIST", tsv_row=1, error=[{"field": "x"}, {"field": "y"}]
    )
    Isolate.objects.create(
        submission=owned, isolate_id="DICT", tsv_row=2, error={"error": "bad row"}
    )
    Isolate.objects.create(
        submission=owned,
        isolate_id="SEQ",
        tsv_row=3,
        seq_error={"seq_error": "missing header"},
        status=IsolateStatus.ERROR,
        object_id=uuid.uuid4(),
        isolate_data={"isolate_id": "SEQ"},
    )
    Isolate.objects.create(submission=orphan, isolate_id="", tsv_row=1)
    SubmissionFile.objects.create(
        submission=owned, filename="isolates.tsv", file_type=FileType.TSV, object_id=uuid.uuid4()
    )

    for entry in (
        json.dumps({"name": "short", "nested": {"long": "x" * 60}, "count": 3}),
        json.dumps(["not", "a", "dict"]),
        "free text from a legacy row",
        "",
    ):
        ActivityLog.objects.create(
            log_type=ActivityType.PROJECT_CREATED, resource_id=project.pk, log_entry=entry
        )

    invite(InvitationType.PROJECT, user=plain_user, resource_id=project.pk)
    invite(InvitationType.ORGANISATION, email="new@example.org", expired=True)
    invite(InvitationType.LOGIN, status=InvitationStatus.ACCEPTED)

    queue = DatabaseBackend("default", {"QUEUES": ["default", "submissions", "search"]})
    queue.enqueue(validate_sequences, (str(owned.pk), [], True), {})
    failed = DBTaskResult.objects.get(
        pk=queue.enqueue(validate_sequences, (str(orphan.pk), [], True), {}).id
    )
    failed.claim("test-worker")
    failed.set_failed(RuntimeError("boom"))
    return owned


def invite(kind, *, expired=False, status=InvitationStatus.PENDING, **fields) -> Invitation:
    return Invitation.objects.create(
        invitation_type=kind,
        token_hash=hash_token(generate_token()),
        status=status,
        expires_at=timezone.now() + timedelta(days=-1 if expired else 7),
        **fields,
    )


def _url(model, view: str, *args) -> str | None:
    meta = model._meta
    try:
        return reverse(f"admin:{meta.app_label}_{meta.model_name}_{view}", args=args)
    except NoReverseMatch:
        return None


@pytest.mark.parametrize(
    "model",
    sorted(admin.site._registry, key=lambda m: m._meta.label),
    ids=lambda m: m._meta.label,
)
def test_every_admin_page_renders(client, superuser, admin_data, model):
    client.force_login(superuser)
    model_admin = admin.site._registry[model]

    changelist = _url(model, "changelist")
    assert client.get(changelist).status_code == 200
    if model_admin.search_fields:
        assert client.get(changelist, {"q": "x"}).status_code == 200

    for pk in model._default_manager.values_list("pk", flat=True)[:10]:
        response = client.get(_url(model, "change", pk))
        assert response.status_code == 200, (model, pk)

    add = _url(model, "add")
    if add:
        assert client.get(add).status_code in (200, 403)


def _changelist_action(client, model, action: str, pks) -> None:
    response = client.post(
        _url(model, "changelist"),
        {"action": action, "_selected_action": [str(pk) for pk in pks]},
        follow=True,
    )
    assert response.status_code == 200
    return [str(message) for message in response.context["messages"]]


def test_invitation_actions_revoke_and_expire(client, superuser, project, plain_user):
    client.force_login(superuser)
    live = invite(InvitationType.PROJECT, user=plain_user, resource_id=project.pk)
    stale = invite(InvitationType.ORGANISATION, email="old@example.org", expired=True)
    done = invite(InvitationType.LOGIN, status=InvitationStatus.ACCEPTED)

    messages = _changelist_action(
        client, Invitation, "expire_stale_invitations", [live.pk, stale.pk]
    )
    assert "1 invitation(s) marked expired" in messages
    stale.refresh_from_db()
    assert stale.status == InvitationStatus.EXPIRED

    messages = _changelist_action(client, Invitation, "revoke_invitations", [live.pk, done.pk])
    assert "1 invitation(s) revoked" in messages
    live.refresh_from_db()
    done.refresh_from_db()
    assert (live.status, done.status) == (InvitationStatus.REVOKED, InvitationStatus.ACCEPTED)
    assert ActivityLog.objects.filter(log_type=ActivityType.INVITATION_REVOKED).count() == 1


def test_job_actions_requeue_and_delete(client, superuser, admin_data, monkeypatch):
    client.force_login(superuser)
    failed = DBTaskResult.objects.get(status="FAILED")
    ready = DBTaskResult.objects.get(status="READY")
    requeued = []
    monkeypatch.setattr("apps.jobs.admin.requeue", requeued.append)

    messages = _changelist_action(client, DBTaskResult, "requeue_jobs", [failed.pk])
    assert requeued == [failed]
    assert "1 job(s) re-enqueued" in messages

    def refuse(result):
        raise RuntimeError("queue is down")

    monkeypatch.setattr("apps.jobs.admin.requeue", refuse)
    messages = _changelist_action(client, DBTaskResult, "requeue_jobs", [failed.pk])
    assert messages == [f"Could not re-enqueue {failed.pk}: queue is down"]

    ready.claim("test-worker")  # running rows survive the clean-up
    messages = _changelist_action(
        client, DBTaskResult, "delete_finished_jobs", [failed.pk, ready.pk]
    )
    assert "1 job row(s) deleted" in messages
    assert list(DBTaskResult.objects.values_list("pk", flat=True)) == [ready.pk]


def test_the_admin_creates_a_user_without_a_password(client, superuser):
    from apps.accounts.models import User

    client.force_login(superuser)
    response = client.post(
        _url(User, "add"),
        {"email": "New.Person@Example.org", "username": "", "name": "New", "surname": "Person"},
    )

    assert response.status_code == 302, response.context and response.context["adminform"].errors
    user = User.objects.get(email="new.person@example.org")
    assert user.username == "new.person@example.org"
    assert not user.has_usable_password()

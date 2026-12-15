"""Invitation edges: organisation invite admin, stale tokens, delivery failures."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.core import mail
from django.utils import timezone

from apps.core.enums import InvitationStatus, InvitationType, OrgRole
from apps.invites import emails
from apps.invites.models import Invitation
from apps.invites.services import _new_invitation
from apps.organisations.models import OrganisationMembership
from tests.conftest import add_org_member

APP = "https://app.example.org"


def _org_invite(api, organisation, invitee, role=OrgRole.VIEWER.value):
    return api.post(
        f"/organisations/{organisation.pk}/members",
        {"user_id": str(invitee.pk), "role": role, "redirect_uri": APP},
    )


# ---------------------------------------------------------------------------
# GET/DELETE /invites/organisation/<org_id>[/<user_id>]
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_organisation_invites_are_listed_and_revoked(
    api, authenticate, org_owner, organisation, user_factory
):
    first = user_factory("first@example.org")
    second = user_factory("second@example.org")
    authenticate(org_owner)
    _org_invite(api, organisation, first)
    _org_invite(api, organisation, second)

    listed = api.get(f"/invites/organisation/{organisation.pk}").json()
    assert {invite["user_id"] for invite in listed} == {str(first.pk), str(second.pk)}

    one = api.delete(f"/invites/organisation/{organisation.pk}/{first.pk}")
    assert one.status_code == 200
    assert one.json()["user_id"] == str(first.pk)

    rest = api.delete(f"/invites/organisation/{organisation.pk}")
    assert rest.status_code == 200
    assert rest.json()["revoked"] == 1
    assert api.get(f"/invites/organisation/{organisation.pk}").json() == []


def test_revoking_a_missing_organisation_invite_is_404(api, authenticate, org_owner, organisation):
    authenticate(org_owner)

    assert api.delete(f"/invites/organisation/{organisation.pk}").status_code == 404
    missing = api.delete(f"/invites/organisation/{organisation.pk}/{uuid.uuid4()}")
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# tokens that can no longer be spent
# ---------------------------------------------------------------------------
def _project_invitation(project, user, **extra):
    return _new_invitation(
        invitation_type=InvitationType.PROJECT,
        user=user,
        email=user.email,
        resource_id=project.pk,
        role="project-viewer",
        **extra,
    )


def test_a_revoked_invite_is_gone(api, project, plain_user):
    invitation, token = _project_invitation(project, plain_user)
    invitation.revoke()

    response = api.post(f"/invites/project/{token}/accept")

    assert response.status_code == 410
    assert response.json()["error"] == "This invitation is no longer valid"


def test_an_expired_invite_is_gone_and_marked_expired(api, project, plain_user):
    invitation, token = _project_invitation(project, plain_user)
    Invitation.objects.filter(pk=invitation.pk).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )

    response = api.post(f"/invites/project/{token}/accept")

    assert response.status_code == 410
    assert response.json()["error"] == "This invitation has expired"
    invitation.refresh_from_db()
    assert invitation.status == InvitationStatus.EXPIRED


def test_an_invite_to_a_deleted_project_is_revoked(api, project, plain_user):
    invitation, token = _project_invitation(project, plain_user)
    project.delete()

    response = api.post(f"/invites/project/{token}/accept")

    assert response.status_code == 404
    invitation.refresh_from_db()
    assert invitation.status == InvitationStatus.REVOKED


def test_an_invite_to_a_deleted_organisation_is_revoked(api, organisation, plain_user):
    invitation, token = _new_invitation(
        invitation_type=InvitationType.ORGANISATION,
        user=plain_user,
        email=plain_user.email,
        resource_id=organisation.pk,
        role=OrgRole.VIEWER,
    )
    organisation.delete()

    response = api.post(f"/invites/organisation/{token}/accept")

    assert response.status_code == 404
    invitation.refresh_from_db()
    assert invitation.status == InvitationStatus.REVOKED


@pytest.mark.critical
def test_accepting_a_project_invite_keeps_an_existing_organisation_role(
    api, project, organisation, user_factory
):
    from apps.organisations.models import Organisation

    elsewhere = Organisation.objects.create(name="Elsewhere")
    invitee = user_factory("member-elsewhere@example.org")
    add_org_member(elsewhere, invitee, OrgRole.VIEWER)
    _, token = _project_invitation(project, invitee)

    assert api.post(f"/invites/project/{token}/accept").status_code == 200

    # Already in an organisation: no partial role is added for the project's.
    assert not OrganisationMembership.objects.filter(
        user=invitee, organisation=project.organisation
    ).exists()


@pytest.mark.critical
def test_accepting_an_ownership_transfer_keeps_the_old_owner_as_admin(
    api, authenticate, org_owner, organisation, user_factory
):
    successor = user_factory("successor@example.org")
    authenticate(org_owner)
    api.post(
        f"/organisations/{organisation.pk}/owner",
        {
            "current_owner_id": str(org_owner.pk),
            "new_owner_id": str(successor.pk),
            "redirect_uri": APP,
        },
    )
    token = _mailed_token("successor@example.org")
    api.force_authenticate(None)

    response = api.post(f"/invites/organisation/{token}/accept")

    assert response.status_code == 200
    roles = dict(
        OrganisationMembership.objects.filter(organisation=organisation).values_list(
            "user__email", "role"
        )
    )
    assert roles["successor@example.org"] == OrgRole.OWNER
    assert roles[org_owner.email] == OrgRole.ADMIN


def test_an_email_change_fails_if_the_address_was_taken_meanwhile(api, plain_user, user_factory):
    _, token = _new_invitation(
        invitation_type=InvitationType.EMAIL_CHANGE,
        user=plain_user,
        email=plain_user.email,
        new_email="wanted@example.org",
    )
    user_factory("wanted@example.org")

    response = api.post(f"/invites/email/{token}/confirm")

    assert response.status_code == 400
    assert response.json()["error"] == "A user with that email already exists."


def _mailed_token(to: str) -> str:
    import re

    for message in reversed(mail.outbox):
        if to in message.to:
            return re.search(r"token=([\w-]+)", message.body).group(1)
    raise AssertionError(f"nothing was mailed to {to}")


# ---------------------------------------------------------------------------
# delivery failures surface as a 500 body
# ---------------------------------------------------------------------------
@pytest.fixture
def undeliverable(monkeypatch):
    monkeypatch.setattr("apps.invites.services.send_invitation", lambda *a, **k: False)


def test_a_project_invite_that_cannot_be_mailed_is_an_error(
    api, authenticate, project_admin, project, user_factory, undeliverable
):
    invitee = user_factory("unreachable@example.org")
    authenticate(project_admin)

    response = api.post(
        f"/projects/{project.pk}/users",
        {"user_id": str(invitee.pk), "role": "project-viewer", "redirect_uri": APP},
    )

    assert response.status_code == 500
    assert response.json()["error"] == "Failed to send invitation email"


def test_an_org_invite_that_cannot_be_mailed_is_an_error(
    api, authenticate, org_owner, organisation, user_factory, undeliverable
):
    authenticate(org_owner)

    response = _org_invite(api, organisation, user_factory("unreachable@example.org"))

    assert response.status_code == 500
    assert response.json()["error"] == "Failed to send invitation email"


def test_a_magic_link_that_cannot_be_mailed_is_an_error(
    api, authenticate, system_admin, undeliverable
):
    authenticate(system_admin)

    response = api.post("/users/", {"email": "new@example.org", "redirect_uri": APP})

    assert response.status_code == 500
    assert response.json()["error"] == "Failed to create magic link."


def test_a_sign_in_link_that_cannot_be_mailed_is_an_error(api, plain_user, undeliverable):
    response = api.post("/users/sign-in-link", {"email": plain_user.email})

    assert response.status_code == 500
    assert response.json()["error"] == "Failed to send the sign-in link."


def test_an_email_change_that_cannot_be_mailed_is_an_error(
    api, authenticate, plain_user, undeliverable
):
    authenticate(plain_user)

    response = api.put("/users/email", {"new_email": "moved@example.org", "redirect_uri": APP})

    assert response.status_code == 500
    assert response.json()["error"] == "Failed to send confirmation email"


# ---------------------------------------------------------------------------
# the email itself
# ---------------------------------------------------------------------------
def test_the_logo_is_sent_inline(db):
    assert emails.send_template_mail(
        subject="Hi", template="magic_link", context={"link": APP}, to=["a@example.org"]
    )

    message = mail.outbox[-1].message()
    assert message.get_content_type() == "multipart/related"
    image = next(part for part in message.walk() if part.get_content_maintype() == "image")
    assert image["Content-ID"] == f"<{emails.LOGO_CID}>"
    assert image["Content-Disposition"].startswith("inline")


def test_a_missing_logo_degrades_to_a_text_and_html_email(db, monkeypatch, tmp_path):
    monkeypatch.setattr(emails, "_LOGO_PATH", tmp_path / "absent.png")
    emails._logo_bytes.cache_clear()
    try:
        assert emails.send_template_mail(
            subject="Hi", template="magic_link", context={"link": APP}, to=["a@example.org"]
        )
    finally:
        emails._logo_bytes.cache_clear()

    message = mail.outbox[-1].message()
    assert message.get_content_type() == "multipart/alternative"
    assert not any(part.get_content_maintype() == "image" for part in message.walk())


# ---------------------------------------------------------------------------
# siblings, unknown tokens and the rest
# ---------------------------------------------------------------------------
def test_accepting_leaves_other_peoples_invites_alone(api, project, user_factory):
    alice = user_factory("alice@example.org")
    bob = user_factory("bob@example.org")
    _, alice_token = _project_invitation(project, alice)
    _, bob_token = _project_invitation(project, bob)

    assert api.post(f"/invites/project/{alice_token}/accept").status_code == 200
    assert api.post(f"/invites/project/{bob_token}/accept").status_code == 200


@pytest.mark.critical
def test_accepting_revokes_the_invitees_other_links(api, project, plain_user):
    older, older_token = _project_invitation(project, plain_user)
    # A second live link for the same person (the issuer normally prevents it).
    newer = Invitation.objects.create(
        invitation_type=InvitationType.PROJECT,
        token_hash="f" * 64,
        user=plain_user,
        resource_id=project.pk,
        role="project-viewer",
    )

    assert api.post(f"/invites/project/{older_token}/accept").status_code == 200

    newer.refresh_from_db()
    assert newer.status == InvitationStatus.REVOKED
    assert str(older) == "project invite (pending)"


@pytest.mark.parametrize(
    "path", ["project/{t}/accept", "organisation/{t}/accept", "email/{t}/confirm"]
)
def test_an_unknown_token_is_404(api, db, path):
    response = api.post("/invites/" + path.format(t="not-a-real-token"))

    assert response.status_code == 404
    assert response.json()["error"] == "Invitation not found"


def test_an_ownership_transfer_survives_the_old_owner_being_deleted(
    api, organisation, org_owner, user_factory
):
    successor = user_factory("heir@example.org")
    _, token = _new_invitation(
        invitation_type=InvitationType.ORGANISATION,
        user=successor,
        email=successor.email,
        resource_id=organisation.pk,
        role=OrgRole.OWNER,
        metadata={"previous_owner_id": str(org_owner.pk)},
    )
    org_owner.hard_delete()

    assert api.post(f"/invites/organisation/{token}/accept").status_code == 200
    assert OrganisationMembership.objects.get(user=successor).role == OrgRole.OWNER


def test_a_magic_link_can_be_created_without_mailing_it(api, authenticate, system_admin):
    authenticate(system_admin)
    sent = len(mail.outbox)

    response = api.post(
        "/users/", {"email": "quiet@example.org", "redirect_uri": APP, "send_email": False}
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Magic link created successfully (email not sent)"
    assert len(mail.outbox) == sent


def test_mail_without_a_recipient_is_refused(db):
    assert not emails.send_template_mail(subject="Hi", template="magic_link", context={}, to=[""])


def test_mail_with_a_missing_template_is_refused(db):
    assert not emails.send_template_mail(
        subject="Hi", template="no_such_template", context={}, to=["a@example.org"]
    )


def test_mail_that_the_backend_rejects_is_refused(db, settings):
    settings.MAILERS = {"default": {"BACKEND": "tests.test_invite_edges.ExplodingBackend"}}

    assert not emails.send_template_mail(
        subject="Hi", template="magic_link", context={"link": APP}, to=["a@example.org"]
    )


class ExplodingBackend:
    def __init__(self, *args, **kwargs):
        pass

    def send_messages(self, messages):
        raise OSError("SMTP is down")

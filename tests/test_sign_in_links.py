"""Sign-in links only ever reach the owner of the mailbox.

Regression tests for an account-takeover chain: the SPA used to sign in as a
machine account using only its public client id, then ask ``POST /users/``
for a sign-in link, and the response carried the link — so anyone could type
somebody else's address and become them. Invitation and
email-change responses leaked their links the same way, and ``redirect_uri``
could point an emailed link at a foreign host.
"""

from __future__ import annotations

import html
import re
from urllib.parse import parse_qs, urlparse

import pytest
from django.core import mail
from django.core.cache import cache

from apps.accounts.throttles import SignInLinkIPThrottle, SignInLinkThrottle
from apps.core.enums import OrgRole, ProjectRole
from apps.organisations.models import Organisation
from tests.conftest import add_org_member

pytestmark = pytest.mark.django_db

LOGIN = "/protocol/openid-connect/token"
SIGN_IN_LINK = "/users/sign-in-link"
FRONTEND = "https://agari.example.org"


@pytest.fixture(autouse=True)
def _frontend(settings):
    settings.FRONTEND_URL = FRONTEND
    settings.CORS_ALLOWED_ORIGINS = [FRONTEND]
    cache.clear()  # throttle counters live in the cache
    yield
    cache.clear()


def _links_mailed_to(email: str) -> list[str]:
    links = []
    for message in mail.outbox:
        if email in message.to:
            links += [
                html.unescape(url)
                for url in re.findall(r"https?://[^\s\"'<>]+", message.body)
                if "token=" in url
            ]
    return links


def _leaks_a_token(payload: dict) -> bool:
    text = repr(payload)
    return "token=" in text or "code=" in text or "link" in payload


# ---------------------------------------------------------------------------
# the original chain
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("client_id", ["agari-frontend", "dms"])
def test_a_public_client_id_does_not_buy_a_token(api, system_admin, client_id):
    response = api.post(LOGIN, {"grant_type": "client_credentials", "client_id": client_id})

    assert response.status_code != 200
    assert "access_token" not in response.json()


def test_an_org_admin_cannot_mint_a_link_for_someone_else(
    api, authenticate, organisation, user_factory, system_admin
):
    admin = user_factory("org-admin@example.org")
    add_org_member(organisation, admin, OrgRole.ADMIN)
    authenticate(admin)

    minted = api.get("/magic-link", {"email": system_admin.email, "redirect_uri": FRONTEND})
    created = api.post("/users/", {"email": system_admin.email, "redirect_uri": FRONTEND})

    assert minted.status_code == 403
    # POST /users/ still works for org admins (it creates accounts), but the
    # link goes to the system admin's mailbox, not into the response.
    assert created.status_code == 200
    assert not _leaks_a_token(created.json())


def test_a_system_admin_may_still_use_the_magic_link_tool(api, authenticate, system_admin):
    authenticate(system_admin)

    response = api.get("/magic-link", {"email": "someone@example.org", "redirect_uri": FRONTEND})

    assert response.status_code == 200
    assert "code=" in response.json()["link"]


# ---------------------------------------------------------------------------
# POST /users/sign-in-link
# ---------------------------------------------------------------------------


@pytest.mark.critical
def test_the_login_screen_gets_a_link_by_email_only(api, user_factory):
    user = user_factory("member@example.org")

    response = api.post(SIGN_IN_LINK, {"email": "Member@Example.org"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["message"] == "Magic link sent successfully"
    assert not _leaks_a_token(payload)
    assert "user_id" not in payload
    [link] = _links_mailed_to(user.email)
    assert link.startswith(f"{FRONTEND}?")


@pytest.mark.critical
def test_the_mailed_link_signs_its_owner_in(api, user_factory):
    user = user_factory("owner-of-inbox@example.org")
    api.post(SIGN_IN_LINK, {"email": user.email})
    [link] = _links_mailed_to(user.email)
    code = parse_qs(urlparse(link).query)["code"][0]

    response = api.post(
        LOGIN, {"grant_type": "authorization_code", "client_id": "dms", "code": code}
    )

    assert response.status_code == 200
    assert response.json()["email"] == user.email


@pytest.mark.critical
def test_the_link_ignores_a_caller_supplied_redirect(api, user_factory):
    user = user_factory("redirected@example.org")

    api.post(SIGN_IN_LINK, {"email": user.email, "redirect_uri": "https://evil.example"})

    [link] = _links_mailed_to(user.email)
    assert link.startswith(f"{FRONTEND}?")


@pytest.mark.critical
def test_an_unknown_address_gets_no_account_and_no_mail(api):
    from apps.accounts.models import User

    response = api.post(SIGN_IN_LINK, {"email": "nobody@example.org"})

    assert response.status_code == 404
    assert response.json()["error"] == 'User with email "nobody@example.org" not found'
    assert not User.all_objects.filter(email="nobody@example.org").exists()
    assert mail.outbox == []


@pytest.mark.critical
def test_a_disabled_account_gets_no_link(api, user_factory):
    user_factory("disabled@example.org", is_active=False)

    response = api.post(SIGN_IN_LINK, {"email": "disabled@example.org"})

    assert response.status_code == 404
    assert mail.outbox == []


def test_an_email_is_required(api):
    assert api.post(SIGN_IN_LINK, {}).status_code == 400


@pytest.mark.critical
def test_one_inbox_cannot_be_flooded(api, user_factory, monkeypatch):
    monkeypatch.setattr(SignInLinkThrottle, "THROTTLE_RATES", {"sign_in_link": "2/hour"})
    user_factory("flooded@example.org")
    user_factory("neighbour@example.org")

    codes = [api.post(SIGN_IN_LINK, {"email": "flooded@example.org"}).status_code for _ in range(3)]
    neighbour = api.post(SIGN_IN_LINK, {"email": "neighbour@example.org"})

    assert codes == [200, 200, 429]
    assert neighbour.status_code == 200  # counted per address, not globally


def test_one_client_cannot_mail_links_to_many_addresses(api, user_factory, monkeypatch):
    monkeypatch.setattr(SignInLinkIPThrottle, "THROTTLE_RATES", {"sign_in_link_ip": "2/hour"})
    for name in ("a", "b", "c"):
        user_factory(f"{name}@example.org")

    codes = [
        api.post(
            SIGN_IN_LINK, {"email": f"{name}@example.org"}, REMOTE_ADDR="203.0.113.7"
        ).status_code
        for name in ("a", "b", "c")
    ]
    other_client = api.post(SIGN_IN_LINK, {"email": "c@example.org"}, REMOTE_ADDR="198.51.100.9")

    assert codes == [200, 200, 429]
    assert other_client.status_code == 200


def test_the_client_ip_is_read_through_the_ingress(api, user_factory, monkeypatch):
    """One proxy hop: the address the ingress appended is the client, and a
    value the client put in front of it cannot dodge the limit."""
    monkeypatch.setattr(SignInLinkIPThrottle, "THROTTLE_RATES", {"sign_in_link_ip": "1/hour"})
    user_factory("a@example.org")
    user_factory("b@example.org")

    first = api.post(
        SIGN_IN_LINK,
        {"email": "a@example.org"},
        REMOTE_ADDR="10.0.0.2",
        HTTP_X_FORWARDED_FOR="1.1.1.1, 203.0.113.7",
    )
    spoofed = api.post(
        SIGN_IN_LINK,
        {"email": "b@example.org"},
        REMOTE_ADDR="10.0.0.2",
        HTTP_X_FORWARDED_FOR="9.9.9.9, 203.0.113.7",
    )

    assert first.status_code == 200
    assert spoofed.status_code == 429


# ---------------------------------------------------------------------------
# invitations and email changes
# ---------------------------------------------------------------------------


def test_a_project_invite_does_not_hand_the_inviter_a_sign_in(
    api, authenticate, project, project_admin, system_admin
):
    """Accepting an invite signs the invitee in, so its link is a sign-in."""
    authenticate(project_admin)

    response = api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(system_admin.pk),
            "role": ProjectRole.VIEWER.value,
            "redirect_uri": FRONTEND,
        },
    )

    assert response.status_code == 200
    assert not _leaks_a_token(response.json())
    assert len(_links_mailed_to(system_admin.email)) == 1


def test_an_org_invite_does_not_hand_the_inviter_a_sign_in(
    api, authenticate, organisation, org_owner, user_factory
):
    invitee = user_factory("org-invitee@example.org")
    authenticate(org_owner)

    response = api.post(
        f"/organisations/{organisation.pk}/members",
        {"user_id": str(invitee.pk), "role": OrgRole.VIEWER.value, "redirect_uri": FRONTEND},
    )

    assert response.status_code == 200
    assert not _leaks_a_token(response.json())


def test_an_email_change_does_not_return_its_link(api, authenticate, plain_user):
    authenticate(plain_user)

    response = api.put("/users/email", {"new_email": "new@example.org", "redirect_uri": FRONTEND})

    assert response.status_code == 200
    assert not _leaks_a_token(response.json())


@pytest.mark.parametrize(
    "redirect_uri",
    ["https://evil.example", "https://agari.example.org.evil.example", "javascript:alert(1)"],
)
def test_an_invite_link_never_points_at_a_foreign_host(
    api, authenticate, project, project_admin, user_factory, redirect_uri
):
    invitee = user_factory("phished@example.org")
    authenticate(project_admin)

    api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(invitee.pk),
            "role": ProjectRole.VIEWER.value,
            "redirect_uri": redirect_uri,
        },
    )

    [link] = _links_mailed_to(invitee.email)
    assert link.startswith(f"{FRONTEND}/accept-invite-project?")


def test_an_allowed_redirect_is_kept(
    api, authenticate, project, project_admin, user_factory, settings
):
    settings.CORS_ALLOWED_ORIGINS = [FRONTEND, "https://other-spa.example.org"]
    invitee = user_factory("kept@example.org")
    authenticate(project_admin)

    api.post(
        f"/projects/{project.pk}/users",
        {
            "user_id": str(invitee.pk),
            "role": ProjectRole.VIEWER.value,
            "redirect_uri": "https://other-spa.example.org",
        },
    )

    [link] = _links_mailed_to(invitee.email)
    assert link.startswith("https://other-spa.example.org/accept-invite-project?")


def test_an_admin_of_another_org_cannot_get_a_link_through_an_invite(
    api, authenticate, user_factory, system_admin
):
    other = Organisation.objects.create(name="Elsewhere", abbreviation="EW")
    admin = user_factory("elsewhere-admin@example.org")
    add_org_member(other, admin, OrgRole.ADMIN)
    authenticate(admin)

    response = api.post(
        f"/organisations/{other.pk}/members",
        {"user_id": str(system_admin.pk), "role": OrgRole.VIEWER.value, "redirect_uri": FRONTEND},
    )

    assert not _leaks_a_token(response.json())

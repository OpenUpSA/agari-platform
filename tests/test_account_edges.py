"""Branches of the accounts app the API tests do not reach."""

from __future__ import annotations

import jwt
import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.backends import EmailBackend
from apps.accounts.tokens import AgariAccessToken, AgariRefreshToken
from apps.invites.services import create_login_link

pytestmark = pytest.mark.django_db

APP = "https://app.example.org"
TOKEN = "/protocol/openid-connect/token"
INTROSPECT = "/protocol/openid-connect/token/introspect"


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()  # throttle counters
    yield
    cache.clear()


def _code_for(user) -> str:
    link = create_login_link(email=user.email, redirect_uri=APP)
    return link.token


# ---------------------------------------------------------------------------
# OIDC token endpoint
# ---------------------------------------------------------------------------
def test_a_code_grant_without_a_client_id_has_no_azp(api, plain_user):
    response = api.post(TOKEN, {"grant_type": "authorization_code", "code": _code_for(plain_user)})

    assert response.status_code == 200
    claims = jwt.decode(response.json()["access_token"], options={"verify_signature": False})
    assert "azp" not in claims


def test_a_refresh_grant_needs_a_refresh_token(api):
    response = api.post(TOKEN, {"grant_type": "refresh_token"})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"


@pytest.mark.critical
def test_a_disabled_account_cannot_refresh_over_oidc(api, plain_user):
    refresh = str(AgariRefreshToken.for_user(plain_user))
    plain_user.is_active = False
    plain_user.save()

    response = api.post(TOKEN, {"grant_type": "refresh_token", "refresh_token": refresh})

    assert response.status_code == 401
    assert response.json()["error_description"] == "User is no longer active"


# ---------------------------------------------------------------------------
# introspection
# ---------------------------------------------------------------------------
def test_introspection_without_a_token_is_inactive(api):
    assert api.post(INTROSPECT, {}).json() == {"active": False}


def test_introspection_of_garbage_is_inactive(api):
    assert api.post(INTROSPECT, {"token": "not.a.jwt"}).json() == {"active": False}


def test_introspection_of_a_deleted_users_token_is_inactive(api, plain_user):
    token = str(AgariAccessToken.for_user(plain_user))
    plain_user.delete()

    assert api.post(INTROSPECT, {"token": token}).json() == {"active": False}


# ---------------------------------------------------------------------------
# /magic-link and the legacy refresh route
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("query", [{}, {"email": "a@example.org"}, {"redirect_uri": APP}])
def test_the_magic_link_route_needs_an_email_and_a_redirect(api, authenticate, system_admin, query):
    authenticate(system_admin)

    assert api.get("/magic-link", query).status_code == 404


def test_the_legacy_refresh_needs_a_token(api):
    response = api.post("/users/refresh-token", {})

    assert response.status_code == 400


def test_the_legacy_refresh_refuses_garbage(api):
    response = api.post("/users/refresh-token", {"refresh_token": "not.a.jwt"})

    assert response.status_code == 401


@pytest.mark.critical
def test_the_legacy_refresh_refuses_a_disabled_account(api, plain_user):
    refresh = str(AgariRefreshToken.for_user(plain_user))
    plain_user.is_active = False
    plain_user.save()

    response = api.post("/users/refresh-token", {"refresh_token": refresh})

    assert response.status_code == 401
    assert "no longer active" in response.json()["error"]


# ---------------------------------------------------------------------------
# users
# ---------------------------------------------------------------------------
def test_an_admin_cannot_give_a_user_a_taken_address(
    api, authenticate, system_admin, plain_user, user_factory
):
    user_factory("taken@example.org")
    authenticate(system_admin)

    response = api.put(f"/users/{plain_user.pk}", {"email": "Taken@example.org"})

    assert response.status_code == 400


def test_a_self_email_change_that_cannot_be_mailed_is_an_error(
    api, authenticate, plain_user, monkeypatch
):
    monkeypatch.setattr("apps.invites.services.send_invitation", lambda *a, **k: False)
    authenticate(plain_user)

    response = api.put(f"/users/{plain_user.pk}", {"name": "Moved", "email": "moved@example.org"})

    assert response.status_code == 500
    plain_user.refresh_from_db()
    assert plain_user.email != "moved@example.org"


def test_listing_users_can_include_disabled_accounts(api, authenticate, system_admin, user_factory):
    user_factory("gone@example.org", is_active=False)
    authenticate(system_admin)

    emails = {u["email"] for u in api.get("/users/", {"include_inactive": "true"}).json()}

    assert "gone@example.org" in emails


def test_a_sign_in_link_request_with_a_list_body_needs_an_email(api):
    response = api.post("/users/sign-in-link", ["a@example.org"], format="json")

    assert response.status_code == 400


# ---------------------------------------------------------------------------
# passwords do not exist
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_no_password_can_be_set_or_used(plain_user):
    plain_user.set_password("hunter22")

    assert not plain_user.has_usable_password()
    assert not plain_user.check_password("hunter22")
    assert EmailBackend().authenticate(None, plain_user.email, "hunter22") is None


# ---------------------------------------------------------------------------
# tokens
# ---------------------------------------------------------------------------
def test_an_audience_is_stamped_and_an_empty_issuer_left_out(settings, plain_user):
    settings.SIMPLE_JWT = {**settings.SIMPLE_JWT, "AUDIENCE": "agari", "ISSUER": None}

    claims = jwt.decode(
        str(AgariAccessToken.for_user(plain_user)), options={"verify_signature": False}
    )

    assert claims["aud"] == "agari"
    assert "iss" not in claims


# ---------------------------------------------------------------------------
# admin sign-in
# ---------------------------------------------------------------------------
def test_signed_in_staff_skip_the_login_page_to_a_safe_next(superuser):
    browser = Client()
    browser.force_login(superuser)

    assert browser.get("/admin/login/", {"next": "/admin/auth/"})["Location"] == "/admin/auth/"
    assert browser.get("/admin/login/", {"next": "https://evil.example/"})["Location"] == "/admin/"


def test_an_admin_link_that_cannot_be_mailed_still_gets_the_same_answer(system_admin, monkeypatch):
    monkeypatch.setattr("apps.accounts.admin_sign_in.send_invitation", lambda *a, **k: False)

    response = Client().post("/admin/login/", {"email": system_admin.email})

    assert response.status_code == 200
    assert "sign-in link is on its way" in response.content.decode()

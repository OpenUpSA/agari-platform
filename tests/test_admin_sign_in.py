"""The Django admin signs in by emailed link: there are no passwords.

``/admin/login/`` mails a one-time link to active staff accounts and gives
the same answer for any other address. ``/admin/sign-in`` spends the link
only on POST, so a mail scanner that fetches the URL cannot use it up.
"""

from __future__ import annotations

import html
import re
from urllib.parse import parse_qs, urlparse

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client

from apps.accounts.throttles import SignInLinkThrottle
from apps.invites.services import create_login_link

pytestmark = pytest.mark.django_db

LOGIN = "/admin/login/"
SIGN_IN = "/admin/sign-in"  # no slash: link building strips it


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()  # throttle counters
    yield
    cache.clear()


@pytest.fixture
def browser() -> Client:
    return Client(enforce_csrf_checks=False)


def _mailed_code(email: str) -> str:
    message = next(m for m in reversed(mail.outbox) if email in m.to)
    link = next(
        html.unescape(url)
        for url in re.findall(r"https?://[^\s\"'<>]+", message.body)
        if "code=" in url
    )
    assert urlparse(link).path == SIGN_IN
    return parse_qs(urlparse(link).query)["code"][0]


def test_the_login_page_asks_for_an_email_not_a_password(browser):
    response = browser.get(LOGIN)

    assert response.status_code == 200
    body = response.content.decode()
    assert 'name="email"' in body
    assert 'type="password"' not in body


def test_the_admin_redirects_to_the_email_login(browser):
    response = browser.get("/admin/")

    assert response.status_code == 302
    assert response["Location"].startswith(LOGIN)


def test_a_staff_account_gets_a_link_that_opens_the_admin(browser, system_admin):
    response = browser.post(LOGIN, {"email": system_admin.email.upper()})

    assert response.status_code == 200
    assert "sign-in link is on its way" in response.content.decode()
    code = _mailed_code(system_admin.email)

    landing = browser.get(SIGN_IN, {"code": code})
    assert landing.status_code == 200
    assert browser.get("/admin/").status_code == 302  # GET did not sign in

    signed_in = browser.post(SIGN_IN, {"code": code})
    assert signed_in.status_code == 302
    assert signed_in["Location"] == "/admin/"
    assert browser.get("/admin/").status_code == 200


def test_a_link_works_once(browser, system_admin):
    browser.post(LOGIN, {"email": system_admin.email})
    code = _mailed_code(system_admin.email)
    assert browser.post(SIGN_IN, {"code": code}).status_code == 302

    other = Client()
    replay = other.post(SIGN_IN, {"code": code})

    assert replay.status_code == 400
    assert other.get("/admin/").status_code == 302


@pytest.mark.parametrize("who", ["plain", "unknown", "disabled"])
def test_other_addresses_get_the_same_answer_and_no_mail(browser, user_factory, who):
    email = f"{who}@example.org"
    if who == "plain":
        user_factory(email)
    elif who == "disabled":
        user_factory(email, is_staff=True, is_active=False)

    response = browser.post(LOGIN, {"email": email})

    assert response.status_code == 200
    assert "sign-in link is on its way" in response.content.decode()
    assert mail.outbox == []


def test_a_non_staff_link_does_not_open_the_admin_and_is_not_spent(browser, plain_user):
    code = create_login_link(email=plain_user.email, redirect_uri=None).token

    response = browser.post(SIGN_IN, {"code": code})

    assert response.status_code == 400
    assert browser.get("/admin/").status_code == 302
    # The same link still signs the person in to the SPA.
    exchanged = Client().post(
        "/protocol/openid-connect/token",
        {"grant_type": "authorization_code", "client_id": "dms", "code": code},
    )
    assert exchanged.status_code == 200


def test_a_bogus_code_is_refused(browser):
    assert browser.post(SIGN_IN, {"code": "nope"}).status_code == 400
    assert browser.post(SIGN_IN, {}).status_code == 400


def test_the_sign_in_post_is_csrf_protected(system_admin):
    strict = Client(enforce_csrf_checks=True)
    code = create_login_link(email=system_admin.email, redirect_uri=None).token

    assert strict.post(SIGN_IN, {"code": code}).status_code == 403


def test_admin_link_requests_are_throttled(browser, system_admin, monkeypatch):
    monkeypatch.setattr(SignInLinkThrottle, "THROTTLE_RATES", {"sign_in_link": "2/hour"})

    codes = [browser.post(LOGIN, {"email": system_admin.email}).status_code for _ in range(3)]

    assert codes == [200, 200, 429]
    assert len(mail.outbox) == 2


def test_an_email_is_required(browser):
    assert browser.post(LOGIN, {}).status_code == 400

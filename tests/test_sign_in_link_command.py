"""``manage.py sign_in_link``: the break-glass way in when mail is down."""

from __future__ import annotations

from io import StringIO
from urllib.parse import parse_qs, urlparse

import pytest
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

pytestmark = pytest.mark.django_db


def run(*args: str) -> tuple[str, str]:
    out, err = StringIO(), StringIO()
    call_command("sign_in_link", *args, stdout=out, stderr=err)
    return out.getvalue().strip(), err.getvalue()


def _code(link: str) -> str:
    return parse_qs(urlparse(link).query)["code"][0]


def test_the_printed_link_opens_the_admin(system_admin, settings):
    link, warning = run(system_admin.email.upper())

    assert urlparse(link).path == "/admin/sign-in"
    assert link.startswith(settings.SITE_URL)
    assert "do not paste it anywhere" in warning
    assert mail.outbox == []  # printed, never mailed

    browser = Client()
    assert browser.post("/admin/sign-in", {"code": _code(link)}).status_code == 302
    assert browser.get("/admin/").status_code == 200


@pytest.mark.critical
def test_the_link_works_once(system_admin):
    link, _ = run(system_admin.email)
    assert Client().post("/admin/sign-in", {"code": _code(link)}).status_code == 302

    assert Client().post("/admin/sign-in", {"code": _code(link)}).status_code == 400


def test_a_non_staff_account_gets_no_admin_link(plain_user):
    with pytest.raises(CommandError, match="not staff"):
        run(plain_user.email)


@pytest.mark.critical
def test_app_links_work_for_any_active_account(plain_user, settings):
    settings.FRONTEND_URL = "https://agari.example.org"
    link, _ = run(plain_user.email, "--app")

    assert link.startswith("https://agari.example.org?")
    exchanged = Client().post(
        "/protocol/openid-connect/token",
        {"grant_type": "authorization_code", "client_id": "agari-frontend", "code": _code(link)},
    )
    assert exchanged.status_code == 200


@pytest.mark.parametrize("who", ["unknown", "disabled", "deleted"])
def test_it_never_creates_or_revives_an_account(user_factory, who):
    from django.contrib.auth import get_user_model

    email = f"{who}@example.org"
    if who == "disabled":
        user_factory(email, is_staff=True, is_active=False)
    elif who == "deleted":
        user_factory(email, is_staff=True).delete()

    with pytest.raises(CommandError, match="No active account"):
        run(email, "--app")
    assert get_user_model().all_objects.filter(email=email).count() == (
        0 if who == "unknown" else 1
    )


@pytest.mark.parametrize("minutes", ["0", "61"])
def test_the_lifetime_is_bounded(system_admin, minutes):
    with pytest.raises(CommandError, match="--minutes"):
        run(system_admin.email, "--minutes", minutes)


def test_every_use_is_logged(system_admin, caplog):
    run(system_admin.email)

    assert any("break_glass_sign_in_link" in r.message for r in caplog.records)

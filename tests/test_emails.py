"""Outbound email is exercised for real: actual templates, actual messages.

``config/settings/test.py`` pins the ``default`` mailer alias at Django's
locmem backend, so nothing in this suite reaches SendGrid — the SendGrid
*configuration* wiring is pinned separately in ``test_settings_contract.py``.
What these tests run unmocked: ``send_template_mail`` rendering the shipped
``invites/email/*`` templates, building the real ``EmailMultiAlternatives``
(from, to, text + HTML alternative) and delivering it through the configured
mailer. Even the failure paths are real — the SMTP backend is pointed at a
closed local port instead of being patched out.
"""

from __future__ import annotations

import pytest
from django.utils import timezone

from apps.invites.emails import send_template_mail

pytestmark = pytest.mark.django_db

#: Every template ``apps/invites/services.py`` can ask for. All of them ship
#: both a ``.txt`` and a ``.html`` part; rendering both is the contract.
TEMPLATES = (
    "change_email",
    "magic_link",
    "new_user",
    "org_invite",
    "org_ownership",
    "project_invite",
    "toggle_access",
)


def _context(user) -> dict:
    """The union of the contexts the services pass, so every template renders."""
    return {
        "link": "https://app.example.org/accept-invite-org?userid=9&token=abc123",
        "role": "viewer",
        "resource_name": "Karoo cohort",
        "invited_by": "Ada Lovelace",
        "expires_at": timezone.now().strftime("%Y-%m-%d %H:%M"),
        "new_email": "moved@example.org",
        "toggle_status": "disabled",
        "user": user,
        "button_label": "Accept invitation",
    }


def test_delivered_mail_carries_recipients_subject_from_and_both_parts(
    user_factory, mailoutbox
):
    user = user_factory("destined@example.org")

    delivered = send_template_mail(
        subject="Regarding your AGARI account",
        template="toggle_access",
        context={"user": user, "toggle_status": "disabled"},
        to=[user.email],
    )

    assert delivered is True
    (message,) = mailoutbox
    assert message.to == [user.email]
    assert message.subject == "Regarding your AGARI account"
    assert "disabled" in message.body
    html, content_type = message.alternatives[0]
    assert content_type == "text/html"
    assert "disabled" in html

    from django.conf import settings

    assert message.from_email == settings.DEFAULT_FROM_EMAIL


@pytest.mark.parametrize("template", TEMPLATES)
def test_every_template_the_app_sends_renders_text_and_html(template, user_factory, mailoutbox):
    user = user_factory("recipient@example.org")

    delivered = send_template_mail(
        subject=f"Render check for {template}",
        template=template,
        context=_context(user),
        to=[user.email],
    )

    assert delivered is True, f"{template} failed to render or send"
    (message,) = mailoutbox
    assert message.body.strip(), f"{template} rendered an empty text part"
    assert message.alternatives, f"{template} has no HTML alternative"
    html, content_type = message.alternatives[0]
    assert content_type == "text/html"
    assert html.strip(), f"{template} rendered an empty HTML part"


def test_the_logo_rides_along_as_an_inline_cid_part(user_factory, mailoutbox):
    """The HTML must reference cid:agari_logo and the MIME tree must resolve it.

    ``attach()`` alone files the image under ``multipart/mixed``, where a
    ``cid:`` reference renders as a downloadable attachment instead of inline,
    so the container has to be ``multipart/related``.
    """
    user = user_factory("destined@example.org")

    assert (
        send_template_mail(
            subject="Branded",
            template="project_invite",
            context={"link": "https://app.example.org/accept", "user": user},
            to=[user.email],
        )
        is True
    )

    (message,) = mailoutbox
    html, _ = message.alternatives[0]
    assert "cid:agari_logo" in html

    mime = message.message()
    assert mime.get_content_type() == "multipart/related"
    (image,) = [p for p in mime.walk() if p.get_content_maintype() == "image"]
    assert image.get("Content-ID") == "<agari_logo>"
    assert image.get_content_disposition() == "inline"


def test_mail_with_no_recipient_is_refused_before_rendering(mailoutbox):
    assert (
        send_template_mail(
            subject="Nobody",
            template="toggle_access",
            context={"user": None, "toggle_status": "disabled"},
            to=["", None],
        )
        is False
    )
    assert not mailoutbox


def test_an_unknown_template_reports_failure_without_sending(user_factory, mailoutbox):
    user = user_factory("destined@example.org")

    assert (
        send_template_mail(
            subject="Oops",
            template="no_such_template",
            context={"user": user},
            to=[user.email],
        )
        is False
    )
    assert not mailoutbox


def test_a_real_smtp_connection_failure_is_reported_not_raised(
    user_factory, mailoutbox, settings
):
    """Point the real SMTP backend at a closed port: no mock, a genuine failure."""
    user = user_factory("destined@example.org")
    settings.MAILERS = {
        "default": {
            "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "OPTIONS": {"host": "127.0.0.1", "port": 1},
        }
    }

    assert (
        send_template_mail(
            subject="Doomed",
            template="toggle_access",
            context={"user": user, "toggle_status": "disabled"},
            to=[user.email],
        )
        is False
    )
    assert not mailoutbox

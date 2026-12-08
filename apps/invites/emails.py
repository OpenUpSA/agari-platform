"""Outbound email.

The legacy service posted to SendGrid's HTTP API with the ``sendgrid`` SDK, and
the Keycloak realm was separately configured with SendGrid's SMTP relay for the
mail the identity provider sent itself. Django body-sends the whole lot over
SMTP now, so the credentials live in one place (``MAILERS``) instead of in two
systems. When ``SENDGRID_API_KEY`` is set the default mailer points at
``smtp.sendgrid.net`` with user ``apikey`` — the same relay and account the realm
used — otherwise the ``EMAIL_*`` settings point wherever the deployment says.

Only the subject lines and the *fact* of delivery matter to the API contract, so
the bodies are plain templates under ``invites/email/``. They carry the AGARI
styling, including the logo, which ships as an inline ``cid:agari_logo`` part.
"""

from __future__ import annotations

import email
import email.policy
import logging
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

logger = logging.getLogger(__name__)

__all__ = ["send_template_mail", "EmailDeliveryError"]

#: ``Content-ID`` the templates reference the logo by (``cid:agari_logo``).
LOGO_CID = "agari_logo"
_LOGO_PATH = Path(__file__).resolve().parents[2] / "email_templates" / "agari_logo.png"


class EmailDeliveryError(RuntimeError):
    """Raised when the SMTP backend refuses the message."""


@lru_cache(maxsize=1)
def _logo_bytes() -> bytes | None:
    """The AGARI logo, or ``None`` when it is absent from the image.

    Cached because the file is read-only and every message wants it; a missing
    logo degrades to a text-only email rather than a delivery failure.
    """
    try:
        return _LOGO_PATH.read_bytes()
    except OSError:
        logger.warning("AGARI logo missing at %s; sending without it", _LOGO_PATH)
        return None


class _InlineLogoEmail(EmailMultiAlternatives):
    """Delivers the logo as an inline ``cid:`` part.

    Django's ``attach()`` files attachments under ``multipart/mixed``, where a
    ``cid:`` reference in the HTML does not resolve — the image renders as a
    download instead. The subtree is otherwise already the shape clients expect,
    so :meth:`message` rewrites the container to ``multipart/related`` and stamps
    the image with the ``Content-ID`` the templates reference.
    """

    def message(self, *, policy=email.policy.default):
        msg = super().message(policy=policy)
        if msg.get_content_type() != "multipart/mixed":
            return msg
        if not any(p.get_content_maintype() == "image" for p in msg.walk()):
            return msg

        content_type = str(msg.get("Content-Type"))
        msg.replace_header(
            "Content-Type",
            content_type.replace("multipart/mixed", "multipart/related", 1),
        )
        for part in msg.walk():
            if part.get_content_maintype() != "image":
                continue
            if part.get("Content-ID") is None:
                part["Content-ID"] = f"<{LOGO_CID}>"
            filename = part.get_filename() or f"{LOGO_CID}.png"
            disposition = f'inline; filename="{filename}"'
            if part.get("Content-Disposition") is None:
                part["Content-Disposition"] = disposition
            else:
                part.replace_header("Content-Disposition", disposition)
        return msg


def send_template_mail(
    *,
    subject: str,
    template: str,
    context: dict,
    to: list[str],
) -> bool:
    """Render ``template`` and send it. Returns False when delivery fails.

    Callers translate a False return into the legacy 500 body, so email problems
    surface as an API error rather than a silent no-op.
    """
    recipients = [address for address in to if address]
    if not recipients:
        logger.warning("Refusing to send %r: no recipient", subject)
        return False

    logo = _logo_bytes()
    context = {**context, "has_logo": logo is not None}

    try:
        text_body = render_to_string(f"invites/email/{template}.txt", context)
        html_body = render_to_string(f"invites/email/{template}.html", context)
    except Exception:
        logger.exception("Could not render email template %s", template)
        return False

    for mailer, group in _recipients_by_mailer(recipients).items():
        message = _InlineLogoEmail(
            subject=subject,
            body=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=group,
        )
        message.attach_alternative(html_body, "text/html")
        if logo is not None:
            message.attach(f"{LOGO_CID}.png", logo, "image/png")
        try:
            # ``using`` names a MAILERS alias; passing ``fail_silently`` is not
            # allowed alongside it (and would hide delivery failures anyway).
            message.send(using=mailer)
        except Exception:
            logger.exception("Sending %r to %s via %r failed", subject, group, mailer)
            return False
    return True


def _recipients_by_mailer(recipients: list[str]) -> dict[str, list[str]]:
    catch = set(getattr(settings, "MAIL_CATCH_DOMAINS", ()))
    groups: dict[str, list[str]] = {}
    for address in recipients:
        domain = address.rpartition("@")[2].strip().lower()
        mailer = (
            "catcher" if catch and domain in catch and "catcher" in settings.MAILERS else "default"
        )
        groups.setdefault(mailer, []).append(address)
    return groups

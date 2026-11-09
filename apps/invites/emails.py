"""Outbound email.

The legacy service posted to SendGrid's HTTP API with the ``sendgrid`` SDK, and
the Keycloak realm was separately configured with SendGrid's SMTP relay for the
mail the identity provider sent itself. Django body-sends the whole lot over
SMTP now, so the credentials live in one place (``MAILERS``) instead of in two
systems. When ``SENDGRID_API_KEY`` is set the default mailer points at
``smtp.sendgrid.net`` with user ``apikey`` — the same relay and account the realm
used — otherwise the ``EMAIL_*`` settings point wherever the deployment says.

Only the subject lines and the *fact* of delivery matter to the API contract, so
the bodies are plain templates under ``templates/invites/``.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

logger = logging.getLogger(__name__)

__all__ = ["send_template_mail", "EmailDeliveryError"]


class EmailDeliveryError(RuntimeError):
    """Raised when the SMTP backend refuses the message."""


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

    try:
        text_body = render_to_string(f"invites/email/{template}.txt", context)
        html_body = render_to_string(f"invites/email/{template}.html", context)
    except Exception:
        logger.exception("Could not render email template %s", template)
        return False

    message = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipients,
    )
    message.attach_alternative(html_body, "text/html")
    try:
        # ``using`` names a MAILERS alias; passing ``fail_silently`` is not
        # allowed alongside it (and would hide delivery failures anyway).
        message.send(using="default")
    except Exception:
        logger.exception("Sending %r to %s failed", subject, recipients)
        return False
    return True

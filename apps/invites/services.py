"""Issuing and consuming invitations.

Every function here returns ``(payload, http_status)`` so views can hand the
result straight to ``Response`` — the legacy helpers did the same thing with
ad-hoc tuples, and matching their exact bodies and status codes is what keeps the
React client working.

Two deliberate deviations from the legacy behaviour, both documented in
``docs/deviations.md``:

* tokens are generated with :mod:`secrets` and stored hashed, instead of being
  ``md5(f"{user_id}{resource_id}")`` (which anyone who knew both ids could
  compute, and which never expired);
* acceptance is one-shot. The legacy code deleted the Keycloak attributes, so a
  stale link simply stopped resolving — an :class:`Invitation` row makes that
  explicit and auditable.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework import status

from apps.accounts.service_accounts import SERVICE_ACCOUNT_DOMAIN
from apps.activity.services import log_event
from apps.core.enums import (
    InvitationStatus,
    InvitationType,
    OrgRole,
    org_role_label,
    project_role_label,
)
from apps.organisations.models import Organisation
from apps.projects.models import Project

from .emails import send_template_mail
from .models import Invitation, generate_token, hash_token

logger = logging.getLogger(__name__)

User = get_user_model()

__all__ = [
    "LoginLink",
    "SignInNotAllowed",
    "create_login_link",
    "issue_email_change",
    "issue_login_link",
    "issue_organisation_invite",
    "issue_project_invite",
    "notify_access_toggled",
    "send_invitation",
]

#: The legacy magic-link code hard-coded this and ignored its own parameter.
_LOGIN_LINK_TTL_SECONDS = 600

NOT_FOUND = status.HTTP_404_NOT_FOUND
BAD_REQUEST = status.HTTP_400_BAD_REQUEST
SERVER_ERROR = status.HTTP_500_INTERNAL_SERVER_ERROR


class SignInNotAllowed(Exception):
    """The address may not be signed in with a link.

    Service accounts authenticate with client credentials and nothing else; the
    check also covers the reserved ``@service-accounts.invalid`` domain, so a
    caller cannot create a look-alike account either.
    """


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _redirect_base(redirect_uri: str | None) -> str:
    """The SPA origin that acceptance links point back at."""
    return (redirect_uri or settings.FRONTEND_URL or settings.SITE_URL or "").rstrip("/")


def _acceptance_link(redirect_uri: str, path: str, token: str, user_id) -> str:
    """Build ``{redirect_uri}{path}?userid=..&token=..``.

    The path, parameter order and names are the ones the React routes expect
    (``/accept-invite-project``, ``/accept-invite-org``, ``/confirm-email-change``).
    """
    return f"{_redirect_base(redirect_uri)}{path}?userid={user_id}&token={token}"


def send_invitation(invitation: Invitation, *, subject: str, template: str, link: str) -> bool:
    """Email ``invitation`` to its invitee."""
    return send_template_mail(
        subject=subject,
        template=template,
        context={
            "link": link,
            "role": invitation.role,
            "resource_name": (invitation.metadata or {}).get("resource_name", ""),
            "invited_by": getattr(invitation.invited_by, "full_name", "")
            if invitation.invited_by
            else "",
            "expires_at": timezone.localtime(invitation.expires_at).strftime("%Y-%m-%d %H:%M"),
            "new_email": invitation.new_email,
            "user": invitation.user,
            "button_label": "Accept invitation",
        },
        to=[invitation.email or (invitation.user.email if invitation.user else "")],
    )


def notify_access_toggled(user, *, enabled: bool) -> bool:
    """Tell a user that their account was enabled or disabled.

    This is the legacy ``toggle_access`` mail. It is best effort: the account
    flag has already changed by the time this runs, so a mail failure must not
    turn a completed request into a 500 (see ``docs/deviations.md``).
    """
    delivered = send_template_mail(
        subject="Regarding your AGARI account",
        template="toggle_access",
        context={"user": user, "toggle_status": "enabled" if enabled else "disabled"},
        to=[user.email],
    )
    if not delivered:
        logger.warning("Could not send the access-toggle email to user %s", user.pk)
    return delivered


def _new_invitation(
    *,
    invitation_type: str,
    user,
    email: str,
    resource_id=None,
    role: str = "",
    new_email: str = "",
    metadata: dict[str, Any] | None = None,
    invited_by=None,
    ttl_seconds: int | None = None,
) -> tuple[Invitation, str]:
    """Create a pending invitation and return ``(invitation, raw_token)``.

    Any earlier pending invitation for the same target is revoked first, so a
    user can only ever hold one live link per project/organisation.
    """
    token = generate_token()
    expires_at = timezone.now() + timedelta(seconds=ttl_seconds) if ttl_seconds else None
    with transaction.atomic():
        stale = Invitation.objects.filter(
            invitation_type=invitation_type,
            status=InvitationStatus.PENDING,
            email__iexact=email,
        )
        if resource_id:
            stale = stale.filter(resource_id=resource_id)
        for previous in stale:
            previous.revoke()

        invitation = Invitation(
            invitation_type=invitation_type,
            token_hash=hash_token(token),
            email=email,
            user=user,
            resource_id=resource_id,
            role=role,
            new_email=new_email,
            metadata=metadata,
            invited_by=invited_by,
        )
        if expires_at is not None:
            invitation.expires_at = expires_at
        invitation.save()
    return invitation, token


# ---------------------------------------------------------------------------
# issuing
# ---------------------------------------------------------------------------
def issue_project_invite(
    *,
    user,
    project: Project,
    role: str,
    redirect_uri: str | None,
    invited_by=None,
) -> tuple[Any, int]:
    """``POST /projects/<project_id>/users`` — invite a user to a project."""
    if project is None or project.deleted_at is not None:
        return {"error": "Project not found"}, NOT_FOUND

    invitation, token = _new_invitation(
        invitation_type=InvitationType.PROJECT,
        user=user,
        email=user.email,
        resource_id=project.pk,
        role=role,
        metadata={"resource_name": project.name},
        invited_by=invited_by,
    )
    link = _acceptance_link(redirect_uri or "", "/accept-invite-project", token, user.pk)

    if not send_invitation(
        invitation,
        subject="You've been invited to AGARI",
        template="project_invite",
        link=link,
    ):
        return {"error": "Failed to send invitation email"}, SERVER_ERROR

    log_event(
        "user_invited",
        project.pk,
        {"email": user.email, "role": project_role_label(role)},
        user=invited_by,
    )
    return {
        "message": "Invitation email sent successfully",
        "invitation_id": str(invitation.pk),
        "expires_at": invitation.expires_at,
        "link": link,
    }, status.HTTP_200_OK


def issue_organisation_invite(
    *,
    user,
    organisation: Organisation,
    role: str,
    redirect_uri: str | None,
    invited_by=None,
) -> tuple[Any, int]:
    """Invite a user to an organisation.

    ``role == org-owner`` is an ownership *transfer*: the message says so, and
    accepting it demotes the current owner (see :func:`accept_organisation_invite`).
    """
    if organisation is None or organisation.deleted_at is not None:
        return {"error": "Organisation not found"}, NOT_FOUND

    invitation, token = _new_invitation(
        invitation_type=InvitationType.ORGANISATION,
        user=user,
        email=user.email,
        resource_id=organisation.pk,
        role=role,
        metadata={
            "resource_name": organisation.name,
            "previous_owner_id": str(organisation.owner_id) if organisation.owner_id else None,
        },
        invited_by=invited_by,
    )
    link = _acceptance_link(redirect_uri or "", "/accept-invite-org", token, user.pk)

    if role == OrgRole.OWNER:
        subject = f"Invitation: Become the Owner of {organisation.name}"
        template = "org_ownership"
    else:
        subject = "You've been invited to AGARI"
        template = "new_user" if user.last_login is None else "org_invite"

    if not send_invitation(invitation, subject=subject, template=template, link=link):
        return {"error": "Failed to send invitation email"}, SERVER_ERROR

    log_event(
        "org_user_invited",
        organisation.pk,
        {"email": user.email, "role": org_role_label(role)},
        user=invited_by,
    )
    return {
        "message": "Invitation email sent successfully",
        "invitation_id": str(invitation.pk),
        "expires_at": invitation.expires_at,
        "link": link,
    }, status.HTTP_200_OK


@dataclass
class LoginLink:
    """A minted sign-in link. ``user_id`` is what the Keycloak shim returns."""

    link: str
    token: str
    user_id: str
    email: str
    expires_at: Any


def create_login_link(
    *,
    email: str,
    redirect_uri: str,
    expiration_seconds: int = _LOGIN_LINK_TTL_SECONDS,
    request=None,
) -> LoginLink:
    """Mint a one-time sign-in link, creating the account if it does not exist.

    Replaces Keycloak's ``force_create`` magic-link extension: the legacy shim
    created users implicitly, which is why a typo in an address used to litter the
    directory with empty accounts. The behaviour is kept (the frontend relies on it),
    but the account is created inactive-proof: it is a normal user with no roles
    and no password, and the link is the only way in.

    The link carries the token twice: as ``token``, and as ``code`` for the SPA,
    which exchanges it at the token endpoint (``grant_type=authorization_code``).

    Raises :class:`SignInNotAllowed` for a machine account.
    """
    email = (email or "").strip().lower()
    user = User.objects.filter(email__iexact=email).first()
    if user is not None and user.is_service_account:
        raise SignInNotAllowed("This account cannot sign in")
    if email.endswith(f"@{SERVICE_ACCOUNT_DOMAIN}"):
        # The reserved domain: refuse before an account could be created in it.
        raise SignInNotAllowed("This address cannot sign in")
    created = False
    if user is None:
        user = User.objects.create_user(email=email)
        created = True

    invitation, token = _new_invitation(
        invitation_type=InvitationType.LOGIN,
        user=user,
        email=email,
        ttl_seconds=expiration_seconds,
    )
    if created:
        logger.info("invites.login_link.account_created user=%s", user.pk)

    return LoginLink(
        link=f"{_redirect_base(redirect_uri)}?userid={user.pk}&token={token}&code={token}",
        token=token,
        user_id=str(user.pk),
        email=email,
        expires_at=invitation.expires_at,
    )


def issue_login_link(
    *,
    email: str,
    redirect_uri: str,
    expiration_seconds: int = _LOGIN_LINK_TTL_SECONDS,
    send_email: bool = True,
) -> tuple[Any, int]:
    """``POST /users/`` and ``GET /magic-link``."""
    try:
        login_link = create_login_link(
            email=email,
            redirect_uri=redirect_uri,
            expiration_seconds=expiration_seconds,
        )
    except SignInNotAllowed as exc:
        return {"error": str(exc)}, BAD_REQUEST
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("Creating a sign-in link for %s failed", email)
        return {"error": f"Failed to create magic link: {exc}"}, SERVER_ERROR

    if send_email:
        invitation = Invitation.find_by_token(
            login_link.token, invitation_type=InvitationType.LOGIN
        )
        delivered = send_invitation(
            invitation,
            subject="Your AGARI sign-in link",
            template="magic_link",
            link=login_link.link,
        )
        if not delivered:
            return {"error": "Failed to create magic link."}, SERVER_ERROR
        message = "Magic link sent successfully"
    else:
        message = "Magic link created successfully (email not sent)"

    return {
        "message": message,
        "email": email,
        "user_id": login_link.user_id,
        "link": login_link.link,
    }, status.HTTP_200_OK


def issue_email_change(
    *,
    user,
    new_email: str,
    redirect_uri: str | None,
) -> tuple[Any, int]:
    """``PUT /users/email-change`` — confirm a change of address."""
    new_email = (new_email or "").strip().lower()
    if User.all_objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
        return {"error": "A user with that email already exists."}, BAD_REQUEST

    invitation, token = _new_invitation(
        invitation_type=InvitationType.EMAIL_CHANGE,
        user=user,
        email=user.email,
        new_email=new_email,
    )
    link = _acceptance_link(redirect_uri or "", "/confirm-email-change", token, user.pk)

    if not send_invitation(
        invitation,
        subject="Confirm your new email for AGARI",
        template="change_email",
        link=link,
    ):
        return {"error": "Failed to send confirmation email"}, SERVER_ERROR

    return {
        "message": "Confirmation email sent successfully",
        "user_id": str(user.pk),
        "new_email": new_email,
        "link": link,
    }, status.HTTP_200_OK

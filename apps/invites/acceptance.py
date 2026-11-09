"""Consuming invitations.

The accept endpoints are public — the token *is* the authority — and they all
answer with a fresh token pair, because the React client signs the new member in
immediately after they land on ``/accept-invite-project`` or
``/accept-invite-org``.

The legacy handlers did the same thing by asking Keycloak for a token for the
user they had just found by attribute. Here the pair is minted directly, which is
one fewer round trip and one fewer service to keep alive.
"""

from __future__ import annotations

import logging
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework import status

from apps.accounts.tokens import AgariRefreshToken, build_user_claims
from apps.activity.services import log_event
from apps.core.enums import (
    InvitationStatus,
    InvitationType,
    OrgRole,
    Role,
    org_role_label,
    project_role_label,
)
from apps.organisations.models import Organisation
from apps.organisations.services import add_org_member
from apps.projects.models import Project
from apps.projects.services import add_project_member

from .models import Invitation

logger = logging.getLogger(__name__)

User = get_user_model()

__all__ = [
    "accept_email_change",
    "accept_organisation_invite",
    "accept_project_invite",
    "consume_login_link",
]

BAD_REQUEST = status.HTTP_400_BAD_REQUEST
NOT_FOUND = status.HTTP_404_NOT_FOUND
SERVER_ERROR = status.HTTP_500_INTERNAL_SERVER_ERROR


def _resolve(
    token: str, invitation_type: str
) -> tuple[Invitation | None, tuple[dict[str, str], int] | None]:
    """Find a live invitation, or the ``(body, status)`` to answer with.

    Tokens are single use, so a second call always answers 410 rather than
    silently doing the work twice — the legacy endpoints happily re-ran an
    acceptance for as long as the Keycloak attributes survived.
    """
    if not token:
        return None, ({"error": "A token is required"}, BAD_REQUEST)

    invitation = Invitation.find_by_token(token, invitation_type=invitation_type)
    if invitation is None:
        return None, ({"error": "Invitation not found"}, NOT_FOUND)
    if invitation.status == InvitationStatus.ACCEPTED:
        return None, ({"error": "This invitation has already been accepted"}, status.HTTP_410_GONE)
    if invitation.status != InvitationStatus.PENDING:
        return None, ({"error": "This invitation is no longer valid"}, status.HTTP_410_GONE)
    if invitation.is_expired:
        invitation.expire()
        return None, ({"error": "This invitation has expired"}, status.HTTP_410_GONE)
    return invitation, None


def _token_pair(user) -> dict[str, Any]:
    """A fresh SimpleJWT pair carrying the user's AGARI claims."""
    refresh = AgariRefreshToken.for_user(user)
    for key, value in build_user_claims(user).items():
        if key != "sub":
            refresh[key] = value
            refresh.access_token[key] = value
    return {
        "access_token": str(refresh.access_token),
        "refresh_token": str(refresh),
        "token_type": "Bearer",
    }


def _revoke_other_invites(invitation: Invitation) -> None:
    """A consumed invite invalidates its siblings for the same resource."""
    siblings = Invitation.objects.filter(
        invitation_type=invitation.invitation_type,
        resource_id=invitation.resource_id,
        status=InvitationStatus.PENDING,
    ).exclude(pk=invitation.pk)
    for sibling in siblings:
        sibling.revoke()


# ---------------------------------------------------------------------------
# project invitations
# ---------------------------------------------------------------------------
def accept_project_invite(token: str) -> tuple[Any, int]:
    """``POST /invites/project/<token>/accept``."""
    invitation, error = _resolve(token, InvitationType.PROJECT)
    if error is not None:
        return error

    user = invitation.user
    project = Project.objects.filter(pk=invitation.resource_id).first()
    if user is None or project is None:
        invitation.revoke()
        return {"error": "Invitation not found"}, NOT_FOUND

    role = invitation.role or "project-viewer"
    with transaction.atomic():
        add_project_member(project, user, role, invited_by=invitation.invited_by)

        # Someone who only ever interacted with one project used to be handed an
        # org-partial role so the organisation showed up in their profile. Project
        # membership covers that now, but the role is still granted for API
        # compatibility with clients that read organisation_id.
        if project.organisation_id and not user.organisation_ids():
            add_org_member(project.organisation, user, OrgRole.PARTIAL)

        invitation.mark_accepted()
        _revoke_other_invites(invitation)

    log_event(
        "user_accepted",
        project.pk,
        {"email": user.email, "role": project_role_label(role)},
        user=user,
    )

    payload = {
        "message": "User added to project successfully",
        "user_id": str(user.pk),
        "project_id": str(project.pk),
        "new_role": role,
        "removed_roles": [],
    }
    payload.update(_token_pair(user))
    return payload, status.HTTP_200_OK


# ---------------------------------------------------------------------------
# organisation invitations
# ---------------------------------------------------------------------------
def accept_organisation_invite(token: str) -> tuple[Any, int]:
    """``POST /invites/organisation/<token>/accept``."""
    invitation, error = _resolve(token, InvitationType.ORGANISATION)
    if error is not None:
        return error

    user = invitation.user
    organisation = Organisation.objects.filter(pk=invitation.resource_id).first()
    if user is None or organisation is None:
        invitation.revoke()
        return {"error": "Invitation not found"}, NOT_FOUND

    role = invitation.role or OrgRole.VIEWER
    previous_owner_id = (invitation.metadata or {}).get("previous_owner_id")

    with transaction.atomic():
        add_org_member(organisation, user, role)
        if role == OrgRole.OWNER and previous_owner_id and str(previous_owner_id) != str(user.pk):
            # Ownership transfer: the outgoing owner keeps admin access.
            previous_owner = User.objects.filter(pk=previous_owner_id).first()
            if previous_owner is not None:
                add_org_member(organisation, previous_owner, OrgRole.ADMIN)
                log_event(
                    "org_owner_changed",
                    organisation.pk,
                    {
                        "previous_owner": previous_owner.email,
                        "new_owner": user.email,
                    },
                    user=user,
                )
        invitation.mark_accepted()
        _revoke_other_invites(invitation)

    log_event(
        "org_user_accepted",
        organisation.pk,
        {"email": user.email, "role": org_role_label(role)},
        user=user,
    )

    identifier = Role.from_org_role(role)
    payload = {
        "message": f'User added to organisation with role "{role}"',
        "user_id": str(user.pk),
        "organisation_id": str(organisation.pk),
        "role": role,
        "role_identifier_assigned": str(identifier) if identifier else None,
        "update_details": {"organisation_id": str(organisation.pk), "role": role},
    }
    payload.update(_token_pair(user))
    return payload, status.HTTP_200_OK


# ---------------------------------------------------------------------------
# email change
# ---------------------------------------------------------------------------
def accept_email_change(token: str) -> tuple[Any, int]:
    """``POST /invites/email/<token>/confirm``."""
    invitation, error = _resolve(token, InvitationType.EMAIL_CHANGE)
    if error is not None:
        return error

    user = invitation.user
    new_email = invitation.new_email
    if user is None or not new_email:
        invitation.revoke()
        return {"error": "Invitation not found"}, NOT_FOUND

    previous_email = user.email
    if User.all_objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
        return {"error": "A user with that email already exists."}, BAD_REQUEST

    with transaction.atomic():
        user.email = new_email
        user.username = new_email
        user.save(update_fields=["email", "username"])
        invitation.mark_accepted()
        _revoke_other_invites(invitation)

    log_event(
        "user_email_changed",
        user.pk,
        {"previous_email": previous_email, "new_email": new_email},
        user=user,
    )

    payload = {
        "message": "User changed email successfully",
        "user_id": str(user.pk),
        "new_email": new_email,
        "previous_email": previous_email,
    }
    payload.update(_token_pair(user))
    return payload, status.HTTP_200_OK


# ---------------------------------------------------------------------------
# sign-in links
# ---------------------------------------------------------------------------
def accept_login_link(token: str) -> tuple[Any, Any]:
    """Resolve a sign-in link to the user it signs in — single use.

    Returns ``(user, None)`` or ``(None, (error_body, status_code))``. Kept
    apart from :func:`consume_login_link` so the OIDC token endpoint can mint
    its own Keycloak-shaped body for the same link.
    """
    invitation, error = _resolve(token, InvitationType.LOGIN)
    if error is not None:
        return None, error

    user = invitation.user
    if user is None or not user.is_active:
        invitation.revoke()
        return None, ({"error": "This account has been disabled"}, status.HTTP_403_FORBIDDEN)
    if user.is_service_account:
        # Machine accounts authenticate with client credentials only; a mailed
        # link must never sign one in interactively.
        invitation.revoke()
        return None, (
            {"error": "This account cannot sign in"},
            status.HTTP_403_FORBIDDEN,
        )

    with transaction.atomic():
        invitation.mark_accepted()
        _revoke_other_invites(invitation)
    user.record_seen()
    return user, None


def consume_login_link(token: str) -> tuple[Any, int]:
    """``POST /invites/login/<token>/accept`` — exchange a link for a session.

    Single use: consuming the row is what stops a forwarded email from being a
    permanent back door.
    """
    user, error = accept_login_link(token)
    if error is not None:
        return error

    payload = {
        "message": "Signed in successfully",
        "user_id": str(user.pk),
        "email": user.email,
    }
    payload.update(_token_pair(user))
    return payload, status.HTTP_200_OK

"""Invitation endpoints.

``GET``/``DELETE /invites/project/<project_id>`` and the organisation equivalent
used to carry **no authentication at all** in the legacy service: any anonymous
caller could list every pending invitation for a project, and revoke them, by
guessing a project id. They now require the same permission as the invitation
they administer. That is a deliberate tightening; see ``docs/deviations.md``.

The ``accept``/``confirm`` endpoints stay public. There is no session yet at that
point in the flow and the token is the authority, exactly as before.
"""

from __future__ import annotations

from typing import Any

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.drf import AgariPermissionMixin
from apps.core.enums import InvitationStatus, InvitationType
from apps.organisations.models import Organisation
from apps.projects.models import Project

from .acceptance import (
    accept_email_change,
    accept_organisation_invite,
    accept_project_invite,
    consume_login_link,
)
from .models import Invitation
from .serializers import InvitationSerializer

__all__ = [
    "EmailChangeConfirmView",
    "LoginLinkAcceptView",
    "OrganisationInviteAcceptView",
    "OrganisationInviteView",
    "ProjectInviteAcceptView",
    "ProjectInviteView",
]


def _pending_invites(invitation_type: str, resource_id) -> list[Invitation]:
    return list(
        Invitation.objects.filter(
            invitation_type=invitation_type,
            resource_id=resource_id,
            status=InvitationStatus.PENDING,
            expires_at__gt=timezone.now(),
        ).order_by("-created_at")
    )


class ProjectInviteView(AgariPermissionMixin, APIView):
    """``GET``/``DELETE /invites/project/<project_id>``.

    ``GET`` lists pending project invitations; ``DELETE`` revokes them all. The
    legacy ``DELETE`` took no user id and removed whichever Keycloak user it
    found first, so "revoke every pending invite" is the faithful equivalent —
    use ``DELETE /invites/project/<project_id>/<user_id>`` to target one.
    """

    agari_permissions = {
        "GET": "view_project_users",
        "DELETE": "manage_project_users",
    }

    def get_permission_object(self):
        return Project.objects.filter(pk=self.kwargs.get("project_id")).first()

    def get(self, request: Request, project_id: str) -> Response:
        # The legacy body was a bare list of {user_id, invite_role}; the richer
        # serializer keeps those two keys and adds the audit fields the UI now
        # shows. Clients that only read the two keys are unaffected.
        invites = _pending_invites(InvitationType.PROJECT, project_id)
        return Response(InvitationSerializer(invites, many=True).data)

    def delete(self, request: Request, project_id: str) -> Response:
        invites = _pending_invites(InvitationType.PROJECT, project_id)
        if not invites:
            return Response({"error": "Invitation not found"}, status=status.HTTP_404_NOT_FOUND)

        for invitation in invites:
            invitation.revoke()
        first = invites[0]
        return Response(
            {
                "message": "Project invite deleted successfully",
                "user_id": str(first.user_id) if first.user_id else None,
                "project_id": str(project_id),
                "role": first.role,
                "revoked": len(invites),
            }
        )


class ProjectInviteDetailView(AgariPermissionMixin, APIView):
    """``DELETE /invites/project/<project_id>/<user_id>`` — revoke one invite."""

    agari_permission = "manage_project_users"

    def get_permission_object(self):
        return Project.objects.filter(pk=self.kwargs.get("project_id")).first()

    def delete(self, request: Request, project_id: str, user_id: str) -> Response:
        invites = [
            invitation
            for invitation in _pending_invites(InvitationType.PROJECT, project_id)
            if str(invitation.user_id) == str(user_id)
        ]
        if not invites:
            return Response({"error": "Invitation not found"}, status=status.HTTP_404_NOT_FOUND)
        for invitation in invites:
            invitation.revoke()
        return Response(
            {
                "message": "Project invite deleted successfully",
                "user_id": str(user_id),
                "project_id": str(project_id),
                "role": invites[0].role,
            }
        )


class OrganisationInviteView(AgariPermissionMixin, APIView):
    """``GET``/``DELETE /invites/organisation/<org_id>``."""

    agari_permissions = {
        "GET": "view_org_members",
        "DELETE": "remove_org_members",
    }

    def get_permission_object(self):
        return Organisation.objects.filter(pk=self.kwargs.get("org_id")).first()

    def get(self, request: Request, org_id: str) -> Response:
        invites = _pending_invites(InvitationType.ORGANISATION, org_id)
        return Response(InvitationSerializer(invites, many=True).data)

    def delete(self, request: Request, org_id: str) -> Response:
        invites = _pending_invites(InvitationType.ORGANISATION, org_id)
        if not invites:
            return Response({"error": "Invitation not found"}, status=status.HTTP_404_NOT_FOUND)

        for invitation in invites:
            invitation.revoke()
        first = invites[0]
        return Response(
            {
                "message": "Organisation invite deleted successfully",
                "user_id": str(first.user_id) if first.user_id else None,
                "org_id": str(org_id),
                "role": first.role,
                "revoked": len(invites),
            }
        )


class OrganisationInviteDetailView(AgariPermissionMixin, APIView):
    """``DELETE /invites/organisation/<org_id>/<user_id>`` — revoke one invite."""

    agari_permission = "remove_org_members"

    def get_permission_object(self):
        return Organisation.objects.filter(pk=self.kwargs.get("org_id")).first()

    def delete(self, request: Request, org_id: str, user_id: str) -> Response:
        invites = [
            invitation
            for invitation in _pending_invites(InvitationType.ORGANISATION, org_id)
            if str(invitation.user_id) == str(user_id)
        ]
        if not invites:
            return Response({"error": "Invitation not found"}, status=status.HTTP_404_NOT_FOUND)
        for invitation in invites:
            invitation.revoke()
        return Response(
            {
                "message": "Organisation invite deleted successfully",
                "user_id": str(user_id),
                "org_id": str(org_id),
                "role": invites[0].role,
            }
        )


class _TokenAcceptView(AgariPermissionMixin, APIView):
    """Base for the public accept endpoints."""

    #: Public: the invitee has no session yet, the token is the authority.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def post(self, request: Request, token: str) -> Response:
        payload, http_status = self.consume(token)
        return Response(payload, status=http_status)

    def consume(self, token: str):  # pragma: no cover - overridden
        raise NotImplementedError


class ProjectInviteAcceptView(_TokenAcceptView):
    """``POST /invites/project/<token>/accept``."""

    def consume(self, token: str):
        return accept_project_invite(token)


class OrganisationInviteAcceptView(_TokenAcceptView):
    """``POST /invites/organisation/<token>/accept``."""

    def consume(self, token: str):
        return accept_organisation_invite(token)


class EmailChangeConfirmView(_TokenAcceptView):
    """``POST /invites/email/<token>/confirm``."""

    def consume(self, token: str):
        return accept_email_change(token)


class LoginLinkAcceptView(_TokenAcceptView):
    """``POST /invites/login/<token>/accept`` — replaces the Keycloak magic link."""

    def consume(self, token: str):
        return consume_login_link(token)

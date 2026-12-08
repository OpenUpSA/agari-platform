"""Organisation endpoints.

Permissions come from the registry (``create_org``, ``view_org_members``,
``add_org_members``, ...) and are scoped by organisation membership, so no view
has to repeat the legacy "is this your org?" checks.
"""

from __future__ import annotations

from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.activity.services import log_event
from apps.core.drf import AgariPermissionMixin
from apps.core.enums import ActivityType, OrgRole
from apps.core.rbac import PermissionEngine
from apps.core.utils import first_error_message, parse_uuid

from .models import Organisation, OrganisationMembership
from .serializers import (
    OrganisationMemberAddSerializer,
    OrganisationMemberSerializer,
    OrganisationOwnerChangeSerializer,
    OrganisationSerializer,
    OrganisationWriteSerializer,
)
from .services import add_org_member


def _member_annotation():
    return Count("memberships", filter=Q(memberships__deleted_at__isnull=True), distinct=True)


class OrganisationListCreateView(AgariPermissionMixin, APIView):
    """``GET``/``POST /organisations/``."""

    # The legacy app required nothing but a valid token to list organisations.
    agari_permissions = {"POST": "create_org"}
    authentication_required = True

    def get(self, request: Request) -> Response:
        queryset = Organisation.objects.annotate(member_count=_member_annotation()).order_by("name")
        # Only system admins see everything; everyone else sees the
        # organisations they belong to. The legacy app returned all of them to
        # any authenticated user, which leaked the customer list.
        if not request.user.is_system_admin:
            queryset = queryset.filter(
                Q(pk__in=request.user.organisation_ids()) | Q(sharing_policy="public")
            )
        return Response(OrganisationSerializer(queryset, many=True).data)

    def post(self, request: Request) -> Response:
        if not request.data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        serializer = OrganisationWriteSerializer(data=request.data)
        if not serializer.is_valid():
            name_error = serializer.errors.get("name")
            if name_error and "already exists" in str(name_error[0]):
                return Response({"error": str(name_error[0])}, status=status.HTTP_409_CONFLICT)
            return Response(
                {"error": first_error_message(serializer.errors)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            organisation = serializer.save()
            OrganisationMembership.objects.create(
                user=request.user,
                organisation=organisation,
                role=OrgRole.OWNER,
            )
            organisation.owner = request.user
            organisation.save(update_fields=["owner"])

        return Response(
            {
                "message": "Organisation created successfully",
                "organisation": OrganisationSerializer(organisation).data,
            },
            status=status.HTTP_201_CREATED,
        )


class OrganisationDetailView(AgariPermissionMixin, APIView):
    """``GET``/``PUT``/``DELETE /organisations/<org_id>``."""

    #: ``GET`` is public — the legacy route had no auth decorator.
    agari_permissions = {
        "PUT": "manage_org_settings",
        "DELETE": "delete_org",
    }
    public = True

    def get_permission_object(self):
        return Organisation.all_objects.filter(pk=self.kwargs.get("org_id")).first()

    def get(self, request: Request, org_id: str) -> Response:
        organisation = Organisation.all_objects.filter(pk=org_id).first()
        if organisation is None:
            return Response({"error": "Organisation not found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(OrganisationSerializer(organisation).data)

    def put(self, request: Request, org_id: str) -> Response:
        if not request.data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        organisation = Organisation.objects.filter(pk=org_id).first()
        if organisation is None:
            return Response({"error": "Organisation not found"}, status=status.HTTP_404_NOT_FOUND)

        serializer = OrganisationWriteSerializer(organisation, data=request.data, partial=True)
        if not serializer.is_valid():
            name_error = serializer.errors.get("name")
            if name_error and "already exists" in str(name_error[0]):
                return Response(
                    {"error": "Organisation name already exists"}, status=status.HTTP_409_CONFLICT
                )
            return Response(
                {"error": first_error_message(serializer.errors)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        organisation = serializer.save()
        return Response(
            {
                "message": "Organisation updated successfully",
                "organisation": OrganisationSerializer(organisation).data,
            }
        )

    def delete(self, request: Request, org_id: str) -> Response:
        organisation = Organisation.objects.filter(pk=org_id).first()
        if organisation is None:
            return Response({"error": "Organisation not found"}, status=status.HTTP_404_NOT_FOUND)

        name = organisation.name
        with transaction.atomic():
            project_count = organisation.projects.filter(deleted_at__isnull=True).count()
            if project_count:
                return Response(
                    {
                        "error": (
                            f"Cannot delete organisation: {project_count} project(s) still "
                            "belong to it. Reassign or delete them first."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            organisation.delete()
            OrganisationMembership.objects.filter(organisation=organisation).update(
                deleted_at=organisation.deleted_at
            )
        return Response({"message": f'Organisation "{name}" deleted successfully'})


class OrganisationMemberView(AgariPermissionMixin, APIView):
    """``GET``/``POST`` on ``/organisations/<org_id>/members``."""

    agari_permissions = {"GET": "view_org_members", "POST": "add_org_members"}

    def get_permission_object(self):
        return Organisation.all_objects.filter(pk=self.kwargs.get("org_id")).first()

    def get(self, request: Request, org_id: str) -> Response:
        organisation = get_object_or_404(Organisation.all_objects, pk=org_id)
        memberships = (
            OrganisationMembership.objects.filter(
                organisation=organisation, deleted_at__isnull=True
            )
            .select_related("user")
            .order_by("user__email")
        )
        return Response(OrganisationMemberSerializer(memberships, many=True).data)

    def post(self, request: Request, org_id: str) -> Response:
        organisation = get_object_or_404(Organisation.all_objects, pk=org_id)
        if not request.data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        serializer = OrganisationMemberAddSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"error": first_error_message(serializer.errors)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = serializer.user
        role = serializer.validated_data["role"]

        if serializer.validated_data.get("force_role"):
            # Direct add / role change without an invitation. An owner change
            # must be the owner's own decision (``change_org_owner``), not an
            # admin's: making yourself owner here would demote the real one.
            membership = OrganisationMembership.objects.filter(
                organisation=organisation, user=user, deleted_at__isnull=True
            ).first()
            touches_owner = role == OrgRole.OWNER or (
                membership is not None and membership.role == OrgRole.OWNER
            )
            if touches_owner and not PermissionEngine(request.user).check(
                "change_org_owner", organisation
            ):
                return Response(
                    {"error": "Only the owner can change who owns the organisation."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            add_org_member(organisation, user, role)
            log_event(
                ActivityType.ORG_USER_ADDED,
                organisation.pk,
                {"email": user.email, "role": role},
                user=request.user,
            )
            return Response(f"User role updated for organisation {organisation.pk}")

        from apps.invites.services import issue_organisation_invite

        payload, http_status = issue_organisation_invite(
            user=user,
            organisation=organisation,
            role=role,
            redirect_uri=serializer.validated_data.get("redirect_uri"),
            invited_by=request.user,
        )
        return Response(payload, status=http_status)


class OrganisationMemberRemovalView(AgariPermissionMixin, APIView):
    """``DELETE /organisations/members``."""

    agari_permission = "remove_org_members"

    def delete(self, request: Request) -> Response:
        user_id = (request.data or {}).get("user_id")
        if not user_id:
            return Response({"error": "User ID is required"}, status=status.HTTP_400_BAD_REQUEST)

        memberships = OrganisationMembership.objects.filter(
            user_id=parse_uuid(user_id), deleted_at__isnull=True
        )
        organisation_id = (request.data or {}).get("organisation_id")
        if organisation_id:
            memberships = memberships.filter(organisation_id=parse_uuid(organisation_id))
        if not memberships.exists():
            return Response(
                {"error": f"User {user_id} is not a member of any organisation"},
                status=status.HTTP_404_NOT_FOUND,
            )

        memberships = list(memberships)
        if len(memberships) > 1 and not request.user.is_system_admin:
            return Response(
                {
                    "error": (
                        "This user belongs to several organisations. Pass organisation_id "
                        "to say which membership to remove."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        for membership in memberships:
            # Removing the owner leaves the organisation without one.
            permission = (
                "change_org_owner" if membership.role == OrgRole.OWNER else "remove_org_members"
            )
            decision = PermissionEngine(request.user).check(permission, membership.organisation)
            if not decision.granted:
                return Response(
                    {"error": "Permission denied", "details": decision.as_details()},
                    status=status.HTTP_403_FORBIDDEN,
                )

        removed = memberships[0].role
        for membership in memberships:
            membership.soft_delete()
            log_event(
                ActivityType.ORG_USER_REMOVED,
                membership.organisation_id,
                {"email": membership.user.email, "role": membership.role},
                user=request.user,
            )
        return Response(f"Removed role {removed}")


class OrganisationOwnerView(AgariPermissionMixin, APIView):
    """``POST /organisations/<org_id>/owner``."""

    agari_permission = "change_org_owner"

    def get_permission_object(self):
        return Organisation.all_objects.filter(pk=self.kwargs.get("org_id")).first()

    def post(self, request: Request, org_id: str) -> Response:
        organisation = get_object_or_404(Organisation.all_objects, pk=org_id)
        if not request.data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        serializer = OrganisationOwnerChangeSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"error": first_error_message(serializer.errors)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        new_owner = serializer.validated_data["new_owner"]
        if new_owner.pk == organisation.owner_id:
            return Response(
                {"error": "That user is already the owner of this organisation."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from apps.invites.services import issue_organisation_invite

        payload, http_status = issue_organisation_invite(
            user=new_owner,
            organisation=organisation,
            role=OrgRole.OWNER,
            redirect_uri=serializer.validated_data.get("redirect_uri"),
            invited_by=request.user,
        )
        return Response(payload, status=http_status)


class OrganisationMemberListView(AgariPermissionMixin, APIView):
    """``GET /organisations/<org_id>/members/<user_id>`` — *additive*."""

    agari_permission = "view_org_members"

    def get_permission_object(self):
        return Organisation.all_objects.filter(pk=self.kwargs.get("org_id")).first()

    def get(self, request: Request, org_id: str, user_id: str) -> Response:
        membership = OrganisationMembership.objects.filter(
            organisation_id=org_id, user_id=user_id, deleted_at__isnull=True
        ).first()
        if membership is None:
            return Response(
                {"error": "User is not a member of this organisation"},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(OrganisationMemberSerializer(membership).data)

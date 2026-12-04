"""Account and authentication endpoints."""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from apps.core.drf import AgariPermissionMixin
from apps.core.enums import Role
from apps.core.rbac import roles_for

from .access import ORG_ADMIN_EDITABLE_FIELDS, can_manage_user, can_view_user
from .serializers import (
    AdminUserUpdateSerializer,
    AgariTokenObtainPairSerializer,
    PasswordChangeSerializer,
    RefreshTokenSerializer,
    SelfProfileUpdateSerializer,
    UserCreateSerializer,
    UserSerializer,
    whoami_payload,
)
from .throttles import SignInLinkThrottle
from .tokens import (
    AgariRefreshToken,
    build_id_token,
    build_user_claims,
    keycloak_token_payload,
)

User = get_user_model()


# ---------------------------------------------------------------------------
# /info/*
# ---------------------------------------------------------------------------


class WhoAmIView(AgariPermissionMixin, APIView):
    """GET /info/whoami — get current user information from JWT token."""

    authentication_required = True

    def get(self, request: Request) -> Response:
        return Response(whoami_payload(request.user))


class UserIDByEmailView(AgariPermissionMixin, APIView):
    """POST /info/userid — resolve an email to a user id (public)."""

    #: Public: the login screen resolves an email to an id before authenticating.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        data = request.data or {}
        if not data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        email = data.get("email")
        if not email:
            return Response({"error": "Email is required"}, status=status.HTTP_400_BAD_REQUEST)

        user = User.all_objects.filter(email__iexact=email).first()
        if user is None or not user.is_active or user.deleted_at is not None:
            return Response(
                {"error": f'User with email "{email}" not found'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response({"user_id": str(user.pk)})


# ---------------------------------------------------------------------------
# /users/*
# ---------------------------------------------------------------------------


class SignInLinkView(AgariPermissionMixin, APIView):
    """POST /users/sign-in-link — email a sign-in link to an existing account.

    This is what the login screen calls. The link only ever travels by email:
    whoever holds it can sign in as the account's owner.
    """

    #: Public: the person signing in has no session yet.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]
    throttle_classes = [SignInLinkThrottle]

    def post(self, request: Request) -> Response:
        data = request.data if isinstance(request.data, dict) else {}
        email = str(data.get("email") or "").strip()
        if not email:
            return Response({"error": "Email is required"}, status=status.HTTP_400_BAD_REQUEST)

        from apps.invites.services import send_sign_in_link

        payload, http_status = send_sign_in_link(email=email)
        return Response(payload, status=http_status)


class TokenObtainPairView(APIView):
    """POST /users/token — direct login (email + password)."""

    #: Public: this *is* the login.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        serializer = AgariTokenObtainPairSerializer(data=request.data, context={"request": request})
        if not serializer.is_valid():
            return Response(
                {"error": "Invalid credentials", "errors": serializer.errors},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        user = serializer.user
        data = serializer.validated_data
        payload = keycloak_token_payload(
            {
                **build_user_claims(user),
                "access_token": data["access"],
                "refresh_token": data["refresh"],
                "id_token": build_id_token(user),
                "jti": str(AgariRefreshToken(data["refresh"]).get("jti", "")),
            }
        )
        payload["user_id"] = str(user.pk)
        payload["user"] = whoami_payload(user)
        return Response(payload)


class TokenRefreshView(AgariPermissionMixin, APIView):
    """POST /users/refresh-token — exchange a refresh token for a new access token."""

    #: Public: authority is the refresh token itself.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        serializer = RefreshTokenSerializer(data=request.data or {})
        if not serializer.is_valid():
            return Response(
                {"error": "refresh_token is required"}, status=status.HTTP_400_BAD_REQUEST
            )
        try:
            refresh = AgariRefreshToken(serializer.validated_data["refresh_token"])
        except (TokenError, InvalidToken):
            return Response(
                {"error": "Failed to refresh token. Token may be expired or invalid."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        access = refresh.access_token
        data = {
            "access_token": str(access),
            "refresh_token": str(refresh),
            "expires_in": int(access.lifetime.total_seconds()),
            "refresh_expires_in": int(refresh.lifetime.total_seconds()),
            "token_type": "Bearer",
        }
        user_id = refresh.get("sub")
        if user_id:
            data["user_id"] = user_id
        return Response(data)


class UserListCreateView(AgariPermissionMixin, APIView):
    """GET /users/ — list users. POST /users/ — invite a new user by email."""

    agari_permissions = {"GET": "system_admin_access", "POST": "create_user"}

    def get(self, request: Request) -> Response:
        queryset = User.objects.prefetch_related("groups", "organisation_memberships")
        search = request.GET.get("search")
        if search:
            from django.db.models import Q

            queryset = queryset.filter(
                Q(email__icontains=search)
                | Q(name__icontains=search)
                | Q(surname__icontains=search)
            )
        include_inactive = request.GET.get("include_inactive") in {"1", "true", "True"}
        if not include_inactive:
            queryset = queryset.filter(is_active=True)
        return Response(UserSerializer(queryset.order_by("email"), many=True).data)

    def post(self, request: Request) -> Response:
        serializer = UserCreateSerializer(data=request.data or {})
        if not serializer.is_valid():
            first_error = next(iter(serializer.errors.values()))[0]
            return Response({"error": str(first_error)}, status=status.HTTP_400_BAD_REQUEST)

        from apps.invites.services import issue_login_link

        payload, http_status = issue_login_link(**serializer.validated_data)
        return Response(payload, status=http_status)


def _split_self_email_change(user, data):
    """``(data_without_email, new_email_or_None)`` for a self-edit.

    Someone editing their own profile cannot set ``email`` directly: a changed
    address starts the same confirmation as ``PUT /users/email``, mailed to the
    new address, and is saved only once that link is followed. An unchanged
    address is simply dropped. Returns a 400 ``Response`` in place of the data
    when the address is not valid.
    """
    if "email" not in data:
        return data, None
    rest = {key: value for key, value in data.items() if key != "email"}
    new_email = str(data.get("email") or "").strip().lower()
    if not new_email or new_email == (user.email or "").lower():
        return rest, None
    try:
        validate_email(new_email)
    except DjangoValidationError:
        return Response(
            {"error": "Validation failed", "errors": {"email": ["Enter a valid email address."]}},
            status=status.HTTP_400_BAD_REQUEST,
        ), None
    # Checked before anything is saved, so a refused address leaves the rest of
    # the profile untouched too.
    if User.all_objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
        return Response(
            {"error": "A user with that email already exists."},
            status=status.HTTP_400_BAD_REQUEST,
        ), None
    return rest, new_email


class UserDetailView(AgariPermissionMixin, APIView):
    """GET/PUT/POST/DELETE /users/<user_id> — view, edit, disable or enable a user.

    Anyone may view and edit their own profile. Acting on someone else follows
    :mod:`apps.accounts.access`: the caller must administer the person's
    organisations, not just any organisation.
    """

    authentication_required = True

    def _target(self, user_id: str):
        return get_object_or_404(User.all_objects, pk=user_id)

    def get(self, request: Request, user_id: str) -> Response:
        target = self._target(user_id)
        access = can_view_user(request.user, target)
        if not access:
            return access.denied_response()
        return Response(UserSerializer(target).data)

    def put(self, request: Request, user_id: str) -> Response:
        target = self._target(user_id)
        is_self = str(target.pk) == str(request.user.pk)

        data = request.data or {}
        email_change: str | None = None
        if is_self:
            data, email_change = _split_self_email_change(target, data)
            if isinstance(data, Response):
                return data
            serializer = SelfProfileUpdateSerializer(
                target, data=data, partial=True, context={"request": request}
            )
        else:
            access = can_manage_user(request.user, target)
            if not access:
                return access.denied_response()
            if not request.user.is_system_admin:
                fields = set(request.data or {}) & set(AdminUserUpdateSerializer.Meta.fields)
                restricted = sorted(fields - ORG_ADMIN_EDITABLE_FIELDS)
                if restricted:
                    return Response(
                        {
                            "error": (
                                f'Only a system administrator can change "{restricted[0]}" '
                                "on someone else's account."
                            )
                        },
                        status=status.HTTP_403_FORBIDDEN,
                    )
            serializer = AdminUserUpdateSerializer(
                target, data=request.data or {}, partial=True, context={"request": request}
            )

        if not serializer.is_valid():
            return Response(
                {"error": "Validation failed", "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer.save()
        payload = {
            "message": "User updated successfully",
            "user_id": str(target.pk),
            "updates": serializer.validated_data,
            "is_self_edit": is_self,
        }
        if email_change:
            from apps.invites.services import issue_email_change

            result, http_status = issue_email_change(
                user=target, new_email=email_change, redirect_uri=data.get("redirect_uri")
            )
            if http_status != status.HTTP_200_OK:
                return Response(result, status=http_status)
            payload["message"] = (
                "User updated successfully. Confirm the new email address from the link sent to it."
            )
            payload["pending_email"] = result["new_email"]
        return Response(payload)

    def delete(self, request: Request, user_id: str) -> Response:
        """Disable a user (soft delete)."""
        self.enforce_permission(request, permission="manage_users")
        target = self._target(user_id)
        if str(target.pk) == str(request.user.pk):
            return Response(
                {"error": "You cannot disable your own account."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        access = can_manage_user(request.user, target)
        if not access:
            return access.denied_response()
        target.is_active = False
        target.save(update_fields=["is_active"])
        self._notify(target, enabled=False)
        return Response({"message": "User disabled successfully"})

    def post(self, request: Request, user_id: str) -> Response:
        """Re-enable a disabled user."""
        self.enforce_permission(request, permission="manage_users")
        target = self._target(user_id)
        access = can_manage_user(request.user, target)
        if not access:
            return access.denied_response()
        target.is_active = True
        target.save(update_fields=["is_active"])
        self._notify(target, enabled=True)
        return Response({"message": "User enabled successfully"})

    @staticmethod
    def _notify(target, *, enabled: bool) -> None:
        from apps.invites.services import notify_access_toggled

        notify_access_toggled(target, enabled=enabled)


class UserHardDeleteView(AgariPermissionMixin, APIView):
    """DELETE /users/<user_id>/hard-delete — permanently delete a user."""

    agari_permission = "manage_users"

    def delete(self, request: Request, user_id: str) -> Response:
        target = get_object_or_404(User.all_objects, pk=user_id)
        if str(target.pk) == str(request.user.pk):
            return Response(
                {"error": "You cannot delete your own account."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        access = can_manage_user(request.user, target)
        if not access:
            return access.denied_response()
        target.hard_delete()
        return Response({"message": "User deleted successfully", "user_id": user_id})


class UserRolesView(AgariPermissionMixin, APIView):
    """GET /users/<user_id>/roles — roles and memberships of a user."""

    agari_permission = "view_users"

    def get(self, request: Request, user_id: str) -> Response:
        target = get_object_or_404(User.all_objects, pk=user_id)
        access = can_view_user(request.user, target)
        if not access:
            return access.denied_response()
        memberships = [
            {
                "scope": "organisation",
                "id": str(m.organisation_id),
                "name": m.organisation.name if m.organisation_id else None,
                "role": m.role,
                "role_identifier": (
                    str(identifier) if (identifier := Role.from_org_role(m.role)) else None
                ),
            }
            for m in target.organisation_memberships.select_related("organisation")
            if m.deleted_at is None
        ]
        memberships.extend(
            {
                "scope": "project",
                "id": str(m.project_id),
                "name": m.project.name if m.project_id else None,
                "role": m.role,
                "role_identifier": str(Role.from_project_role(m.role)),
            }
            for m in target.project_memberships.select_related("project")
            if m.deleted_at is None
        )
        return Response(
            {
                "user_id": str(target.pk),
                "roles": roles_for(target),
                "memberships": memberships,
            }
        )


class PasswordChangeView(AgariPermissionMixin, APIView):
    """POST /users/password — change your own password."""

    authentication_required = True

    def post(self, request: Request) -> Response:
        serializer = PasswordChangeSerializer(data=request.data or {}, context={"request": request})
        if not serializer.is_valid():
            return Response(
                {"error": "Validation failed", "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )
        request.user.set_password(serializer.validated_data["new_password"])
        request.user.save(update_fields=["password"])
        return Response({"message": "Password updated successfully"})


class UserEmailChangeView(AgariPermissionMixin, APIView):
    """PUT /users/email — request an email change via a confirmation link."""

    authentication_required = True

    def put(self, request: Request) -> Response:
        data = request.data or {}
        if not data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        new_email = data.get("new_email")
        if not new_email:
            return Response(
                {"error": "new_email is required for confirmation link"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from apps.invites.services import issue_email_change

        payload, http_status = issue_email_change(
            user=request.user,
            new_email=new_email,
            redirect_uri=data.get("redirect_uri"),
        )
        return Response(payload, status=http_status)

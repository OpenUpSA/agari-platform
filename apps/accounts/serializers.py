"""Serialisers for the account endpoints.

Field names and error strings match the legacy Keycloak-backed API so the React
client keeps working unchanged.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from apps.core.rbac import roles_for, user_attributes

User = get_user_model()

#: Fields a user may change on their own profile. Taken verbatim from the legacy
#: ``PUT /users/<user_id>`` handler.
SELF_EDITABLE_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "surname",
        "email",
        "title",
        "bio",
        "preferences",
        "accepted_terms",
        "accepted_governance",
    }
)


def whoami_payload(user: Any) -> dict[str, Any]:
    """The legacy ``/info/whoami`` body."""
    if not getattr(user, "is_authenticated", False):
        return {"is_authenticated": False}
    return {
        "user_id": str(user.pk),
        "username": user.username,
        "email": user.email,
        "title": user.title,
        "name": user.name,
        "surname": user.surname,
        "organisation_id": user.organisation_ids(),
        "bio": user.bio,
        "preferences": user.preferences,
        "roles": roles_for(user),
        "attributes": {**user_attributes(user), **(user.attributes or {})},
        "is_authenticated": True,
        "accepted_terms": user.accepted_terms,
    }


class UserSerializer(serializers.ModelSerializer):
    """Read representation of a user, close to the Keycloak user object."""

    organisation_id = serializers.SerializerMethodField()
    roles = serializers.SerializerMethodField()
    attributes = serializers.SerializerMethodField()
    is_system_admin = serializers.BooleanField(read_only=True)

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "email",
            "name",
            "surname",
            "title",
            "bio",
            "preferences",
            "accepted_terms",
            "accepted_governance",
            "organisation_id",
            "primary_organisation",
            "roles",
            "attributes",
            "is_active",
            "is_staff",
            "is_system_admin",
            "date_joined",
            "last_login",
        )
        read_only_fields = fields

    def get_organisation_id(self, obj: Any) -> list[str]:
        return obj.organisation_ids()

    def get_roles(self, obj: Any) -> list[str]:
        return roles_for(obj)

    def get_attributes(self, obj: Any) -> dict[str, Any]:
        return {**user_attributes(obj), **(obj.attributes or {})}


class UserCreateSerializer(serializers.Serializer):
    """Body of ``POST /users/`` — mirrors the legacy magic-link request."""

    email = serializers.EmailField()
    redirect_uri = serializers.CharField(max_length=2048)
    expiration_seconds = serializers.IntegerField(
        required=False, default=600, min_value=60, max_value=90_000
    )
    send_email = serializers.BooleanField(required=False, default=True)


class SelfProfileUpdateSerializer(serializers.ModelSerializer):
    """``PUT /users/<user_id>`` for the profile owner."""

    class Meta:
        model = User
        fields = tuple(SELF_EDITABLE_FIELDS)

    def validate_email(self, value: str) -> str:
        value = value.lower()
        if User.all_objects.exclude(pk=self.instance.pk).filter(email=value).exists():
            raise serializers.ValidationError("A user with that email already exists.")
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        unknown = set(self.initial_data) - SELF_EDITABLE_FIELDS
        if unknown:
            allowed = ", ".join(sorted(SELF_EDITABLE_FIELDS))
            raise serializers.ValidationError(
                {
                    "error": (
                        f'Field "{sorted(unknown)[0]}" not allowed for self-editing. '
                        f"Allowed fields: {allowed}"
                    )
                }
            )
        if not attrs:
            allowed = ", ".join(sorted(SELF_EDITABLE_FIELDS))
            raise serializers.ValidationError(
                {"error": f"No valid fields provided. Allowed fields for self-editing: {allowed}"}
            )
        return attrs


class AdminUserUpdateSerializer(serializers.ModelSerializer):
    """``PUT /users/<user_id>`` performed by an administrator — all fields."""

    class Meta:
        model = User
        fields = (
            "email",
            "username",
            "name",
            "surname",
            "title",
            "bio",
            "preferences",
            "accepted_terms",
            "accepted_governance",
            "is_active",
            "is_staff",
            "primary_organisation",
            "attributes",
        )

    def validate_email(self, value: str) -> str:
        value = value.lower()
        if User.all_objects.exclude(pk=self.instance.pk).filter(email=value).exists():
            raise serializers.ValidationError("A user with that email already exists.")
        return value


class AgariTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Adds the AGARI authorisation claims to the standard token pair."""

    username_field = User.USERNAME_FIELD

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Keycloak clients post ``username``; the platform identifies by email.
        # Accepting both keeps the old call sites working.
        self.fields[self.username_field].required = False

    @classmethod
    def get_token(cls, user):
        from .tokens import AgariRefreshToken, build_user_claims

        # ``AgariRefreshToken`` mints tokens whose JOSE header carries the JWKS
        # ``kid`` Keycloak clients expect.
        token = AgariRefreshToken.for_user(user)
        for key, value in build_user_claims(user).items():
            if key == "sub":
                continue
            token[key] = value
        return token

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if not attrs.get(self.username_field):
            data = getattr(self, "initial_data", {}) or {}
            alias = data.get("username") or data.get("preferred_username") or data.get("email")
            if not alias:
                raise serializers.ValidationError(
                    {self.username_field: ["This field is required."]}
                )
            attrs[self.username_field] = alias

        data = super().validate(attrs)
        # SimpleJWT 5.5 builds the refresh token locally instead of storing it on
        # the serializer, so mint it here to read the lifetimes off it.
        refresh = self.get_token(self.user)
        data["refresh"] = str(refresh)
        data["access"] = str(refresh.access_token)
        self.user.record_seen()
        data["user_id"] = str(self.user.pk)
        data["expires_in"] = int(refresh.access_token.lifetime.total_seconds())
        data["refresh_expires_in"] = int(refresh.lifetime.total_seconds())
        data["token_type"] = "Bearer"
        # Legacy responses also carried the profile, which the SPA used directly.
        data["user"] = whoami_payload(self.user)
        return data


class RefreshTokenSerializer(serializers.Serializer):
    """Body of ``POST /users/refresh-token``."""

    refresh_token = serializers.CharField()


class PasswordChangeSerializer(serializers.Serializer):
    current_password = serializers.CharField(required=False, allow_blank=True)
    new_password = serializers.CharField(min_length=8)

    def validate_current_password(self, value: str) -> str:
        user = self.context["request"].user
        if user.has_usable_password() and not user.check_password(value):
            raise serializers.ValidationError("Current password is incorrect.")
        return value

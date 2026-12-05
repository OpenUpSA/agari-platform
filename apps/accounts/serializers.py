"""Serialisers for the account endpoints."""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from rest_framework import serializers

from apps.core.rbac import roles_for, user_attributes

User = get_user_model()

#: Fields a user may change on their own profile.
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


class RefreshTokenSerializer(serializers.Serializer):
    """Body of ``POST /users/refresh-token``."""

    refresh_token = serializers.CharField()

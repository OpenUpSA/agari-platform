"""Serializers for organisations and their members."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from rest_framework import serializers

from apps.core.enums import OrgRole, SharingPolicy

from .models import Organisation, OrganisationMembership

User = get_user_model()


class OrganisationMemberSerializer(serializers.ModelSerializer):
    """A membership row, flattened to the shape the client already consumes."""

    user_id = serializers.UUIDField(read_only=True)
    email = serializers.EmailField(source="user.email", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    name = serializers.CharField(source="user.name", read_only=True)
    surname = serializers.CharField(source="user.surname", read_only=True)
    title = serializers.CharField(source="user.title", read_only=True)
    is_active = serializers.BooleanField(source="user.is_active", read_only=True)
    organisation_id = serializers.UUIDField(read_only=True)
    role_identifier = serializers.CharField(read_only=True)

    class Meta:
        model = OrganisationMembership
        fields = (
            "id",
            "user_id",
            "email",
            "username",
            "name",
            "surname",
            "title",
            "is_active",
            "organisation_id",
            "role",
            "role_identifier",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class OrganisationSerializer(serializers.ModelSerializer):
    member_count = serializers.IntegerField(read_only=True, required=False)
    owner_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = Organisation
        fields = (
            "id",
            "name",
            "abbreviation",
            "url",
            "about",
            "sharing_policy",
            "owner_id",
            "member_count",
            "created_at",
            "updated_at",
            "deleted_at",
        )
        read_only_fields = ("id", "created_at", "updated_at", "deleted_at")


class OrganisationWriteSerializer(serializers.ModelSerializer):
    """``POST``/``PUT /organisations`` body."""

    class Meta:
        model = Organisation
        fields = ("name", "abbreviation", "url", "about", "sharing_policy")

    def validate_name(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError("Organisation name is required")
        queryset = Organisation.all_objects.exclude(pk=self.instance.pk if self.instance else None)
        if queryset.filter(name=value).exists():
            raise serializers.ValidationError(f'Organisation with name "{value}" already exists')
        return value

    def validate_sharing_policy(self, value: str) -> str:
        if value not in SharingPolicy.values:
            raise serializers.ValidationError(
                f"Invalid sharing policy. Must be one of: {', '.join(SharingPolicy.values)}"
            )
        return value


class OrganisationMemberAddSerializer(serializers.Serializer):
    """``POST /organisations/<org_id>/members`` body."""

    user_id = serializers.UUIDField()
    role = serializers.ChoiceField(choices=OrgRole.choices)
    redirect_uri = serializers.URLField(required=False, allow_blank=True)
    force_role = serializers.BooleanField(required=False, default=False)

    def validate_user_id(self, value):
        user = User.all_objects.filter(pk=value, deleted_at__isnull=True).first()
        if user is None:
            raise serializers.ValidationError(f"User {value} not found")
        self._user = user
        return value

    @property
    def user(self):
        return self._user


class OrganisationOwnerChangeSerializer(serializers.Serializer):
    """``POST /organisations/<org_id>/owner`` body."""

    current_owner_id = serializers.UUIDField()
    new_owner_id = serializers.UUIDField()
    redirect_uri = serializers.URLField(required=False, allow_blank=True)

    def validate(self, attrs):
        if attrs["current_owner_id"] == attrs["new_owner_id"]:
            raise serializers.ValidationError(
                {"new_owner_id": "The new owner must be a different user."}
            )
        for field in ("current_owner_id", "new_owner_id"):
            user = User.all_objects.filter(pk=attrs[field], deleted_at__isnull=True).first()
            if user is None:
                raise serializers.ValidationError({field: f"User {attrs[field]} not found"})
            attrs[field.replace("_id", "")] = user
        return attrs

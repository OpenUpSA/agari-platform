"""Project serializers.

The output shape is the legacy one verbatim: ``projects`` rows are returned as
``SELECT p.*`` plus the joined pathogen/organisation display columns, and
``organisation_id``/``user_id``/``pathogen_id`` stay scalar columns rather than
nested objects (the React client reads them that way).
"""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from apps.accounts.models import User
from apps.core.enums import Privacy, ProjectRole

from .models import Project, ProjectMembership


class ProjectSerializer(serializers.ModelSerializer):
    """Read representation, matching ``SELECT p.*`` plus joined labels."""

    pathogen_name = serializers.SerializerMethodField()
    pathogen_scientific_name = serializers.SerializerMethodField()
    organisation_name = serializers.CharField(source="organisation.name", read_only=True)
    organisation_abbreviation = serializers.CharField(
        source="organisation.abbreviation", read_only=True
    )

    class Meta:
        model = Project
        fields = (
            "id",
            "name",
            "description",
            "organisation_id",
            "user_id",
            "pathogen_id",
            "privacy",
            "created_at",
            "updated_at",
            "deleted_at",
            # Joined display columns.
            "pathogen_name",
            "pathogen_scientific_name",
            "organisation_name",
            "organisation_abbreviation",
        )
        read_only_fields = fields

    def get_pathogen_name(self, obj: Project) -> str | None:
        return obj.pathogen.name if obj.pathogen_id else None

    def get_pathogen_scientific_name(self, obj: Project) -> str | None:
        return obj.pathogen.scientific_name if obj.pathogen_id else None


class ProjectWriteSerializer(serializers.Serializer):
    """``POST``/``PUT`` body for a project.

    Only the four fields the legacy API ever wrote are accepted; unknown keys
    are ignored exactly as they were before.
    """

    name = serializers.CharField(max_length=255, required=False, allow_blank=False)
    description = serializers.CharField(required=False, allow_blank=True)
    pathogen_id = serializers.UUIDField(required=False, allow_null=True)
    privacy = serializers.ChoiceField(choices=Privacy.choices, required=False)

    writable_fields = ("name", "description", "pathogen_id", "privacy")

    def validate_pathogen_id(self, value: Any) -> Any:
        if value is None:
            return None
        from apps.pathogens.models import Pathogen

        if not Pathogen.all_objects.filter(pk=value).exists():
            raise serializers.ValidationError(f'Pathogen with id "{value}" not found')
        return value


class ProjectUserSerializer(serializers.ModelSerializer):
    """The legacy project-user payload (a Keycloak user summary)."""

    user_id = serializers.UUIDField(source="pk", read_only=True)
    organisation_id = serializers.SerializerMethodField()
    roles = serializers.SerializerMethodField()
    attributes = serializers.SerializerMethodField()
    is_authenticated = serializers.BooleanField(default=True, read_only=True)

    class Meta:
        model = User
        fields = (
            "user_id",
            "username",
            "email",
            "organisation_id",
            "roles",
            "attributes",
            "is_authenticated",
        )
        read_only_fields = fields

    def get_organisation_id(self, obj: User) -> list[str]:
        return obj.organisation_ids()

    def get_roles(self, obj: User) -> list[str]:
        from apps.core.rbac import roles_for

        return roles_for(obj)

    def get_attributes(self, obj: User) -> dict[str, Any]:
        from apps.core.rbac import user_attributes

        return {**user_attributes(obj), **(obj.attributes or {})}


class ProjectMemberSerializer(serializers.ModelSerializer):
    """A project membership row, flattened with the member's user details."""

    user = ProjectUserSerializer(read_only=True)

    class Meta:
        model = ProjectMembership
        fields = ("id", "project_id", "user", "role", "created_at", "updated_at")
        read_only_fields = fields


def role_buckets(project: Project) -> dict[str, list[User]]:
    """Group the project's effective members into the legacy role buckets.

    Effective membership is the union of

    * explicit ``ProjectMembership`` rows, and
    * the owning organisation's members, whose org role implies the
      corresponding project role (``org-admin`` → project admin, and so on).

    That union is what the legacy Keycloak implementation assembled, and it is
    the reason an organisation admin can administer every project in their
    organisation without an explicit project membership.

    An explicit project membership always wins over the implied org role, so
    the effective role of a user is unambiguous.
    """
    from apps.organisations.models import OrganisationMembership

    org_role_to_project_role = {
        "org-admin": ProjectRole.ADMIN,
        "org-contributor": ProjectRole.CONTRIBUTOR,
        "org-viewer": ProjectRole.VIEWER,
    }

    effective: dict[Any, str] = {}
    for user_id, org_role in OrganisationMembership.objects.filter(
        organisation=project.organisation, deleted_at__isnull=True
    ).values_list("user_id", "role"):
        mapped = org_role_to_project_role.get(org_role)
        if mapped is not None:
            effective[user_id] = mapped
    for membership in ProjectMembership.objects.filter(
        project=project, deleted_at__isnull=True
    ).only("user_id", "role"):
        effective[membership.user_id] = membership.role

    users = {
        user.pk: user
        for user in User.objects.filter(pk__in=effective).order_by("surname", "name", "email")
    }
    buckets: dict[str, list[User]] = {role: [] for role in ProjectRole.values}
    for user_id in users:
        role = effective.get(user_id)
        if role in buckets:
            buckets[role].append(users[user_id])
    return buckets

"""Admin site configuration.

The admin is the operator surface for the platform: Unfold renders it, and the
dashboard pulls live counts. ``environment_callback`` is surfaced in the header
so nobody has to guess whether they are looking at staging or production.

Roles and permissions are *reviewed* here — which roles grant which permission
is the registry in :mod:`apps.core.permissions`, not editable data. Custom
global roles are created and deleted from the Roles changelist; grants are
code, changed by a deploy.
"""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin
from django.contrib.auth.models import Group
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin as UnfoldModelAdmin
from unfold.decorators import display

from .forms import CustomRoleForm
from .models import PermissionDefinition, RoleDefinition
from .permissions import PERMISSIONS
from .roles import (
    ROLE_CATALOGUE,
    delete_custom_role,
    ensure_role_groups,
    role_deletion_blockers,
    role_holder_counts,
)

# ---------------------------------------------------------------------------
# Unfold callbacks (referenced from settings.UNFOLD)
# ---------------------------------------------------------------------------


def environment_callback(request) -> list[str] | str:
    """Badge text + colour shown in the admin header."""
    from django.conf import settings

    environment = getattr(settings, "ENVIRONMENT", "local")
    colours = {
        "local": "primary",
        "test": "warning",
        "staging": "info",
        "production": "danger",
    }
    return [environment.title(), colours.get(environment, "primary")]


def dashboard_callback(request, context: dict[str, Any]) -> dict[str, Any]:
    """Add live platform counters to the Unfold dashboard."""
    from django.apps import apps as django_apps

    from .permissions import PERMISSIONS

    counts: dict[str, int | None] = {}

    def count(app_label: str, model_name: str) -> int | None:
        try:
            model = django_apps.get_model(app_label, model_name)
        except LookupError:
            return None
        try:
            return model.all_objects.count()
        except AttributeError:
            return model.objects.count()

    counts["organisations"] = count("organisations", "Organisation")
    counts["projects"] = count("projects", "Project")
    counts["users"] = count("accounts", "User")
    counts["submissions"] = count("submissions", "Submission")
    counts["pathogens"] = count("pathogens", "Pathogen")

    context.update(
        {
            "kpi": [
                {
                    "title": _("Organisations"),
                    "metric": counts["organisations"],
                    "footer": _("Active organisations"),
                },
                {
                    "title": _("Projects"),
                    "metric": counts["projects"],
                    "footer": _("All projects"),
                },
                {
                    "title": _("Users"),
                    "metric": counts["users"],
                    "footer": _("Registered accounts"),
                },
                {
                    "title": _("Submissions"),
                    "metric": counts["submissions"],
                    "footer": _("Across every project"),
                },
            ],
            "rbac_summary": {
                "permissions": len(PERMISSIONS),
                "roles": len(ROLE_CATALOGUE),
                "groups": Group.objects.count(),
            },
        }
    )
    return context


# ---------------------------------------------------------------------------
# RBAC models
# ---------------------------------------------------------------------------


@admin.register(RoleDefinition)
class RoleDefinitionAdmin(UnfoldModelAdmin):
    """The role catalogue: review, plus create/delete of custom global roles.

    Which roles hold which permission is not edited here — it is the registry
    in :mod:`apps.core.permissions`, enforced by ``sync_roles``.
    """

    form = CustomRoleForm
    list_display = ("key", "name", "scope", "is_system", "permission_count", "holder_count")
    list_filter = ("scope", "is_system")
    search_fields = ("key", "name", "description")
    readonly_fields = ("is_system", "group", "created_at", "updated_at")

    @display(description=_("Permissions"))
    def permission_count(self, obj: RoleDefinition) -> int:
        """Registry permissions this role grants; custom roles grant none."""
        key = obj.key
        return sum(1 for roles in PERMISSIONS.values() if key in {str(role) for role in roles})

    @display(description=_("Holders"))
    def holder_count(self, obj: RoleDefinition) -> int:
        return role_holder_counts().get(obj.key, 0)

    def get_readonly_fields(self, request, obj=None):
        # A key is what every group and membership points at, so it is frozen
        # once saved. Catalogue names and descriptions are frozen by
        # ``CustomRoleForm``, because ``sync_roles()`` rewrites them anyway.
        if obj is None:
            return self.readonly_fields
        return (*self.readonly_fields, "key")

    def has_delete_permission(self, request, obj=None) -> bool:
        # Custom roles only: the confirmation page lists the blockers from
        # ``role_deletion_blockers`` (built-in, or still held by somebody).
        return True

    def get_deleted_objects(self, objs, request):
        deleted, model_count, perms_needed, protected = super().get_deleted_objects(objs, request)
        # Feed the deletion rules into Django's own "cannot delete" page, so a
        # blocked role refuses with the reason instead of a 500.
        for obj in objs:
            protected.extend(f"{obj.key}: {reason}" for reason in role_deletion_blockers(obj))
        return deleted, model_count, perms_needed, protected

    def delete_model(self, request, obj) -> None:
        delete_custom_role(obj)

    def delete_queryset(self, request, queryset) -> None:
        for role in queryset:
            delete_custom_role(role)

    def save_model(self, request, obj, form, change) -> None:
        super().save_model(request, obj, form, change)
        # A global role is assigned through its group, so the group has to exist
        # however the role was created (``CustomRoleForm.save`` covers the rest).
        ensure_role_groups()


@admin.register(PermissionDefinition)
class PermissionDefinitionAdmin(UnfoldModelAdmin):
    """Read-only review of the permission registry.

    Which roles grant a permission is the registry in
    :mod:`apps.core.permissions` — not editable data, so there is nothing to
    change here. ``sync_roles`` keeps these rows in step with the code.
    """

    list_display = ("name", "scope", "roles_display", "django_permission")
    list_filter = ("scope",)
    search_fields = ("name", "description")
    readonly_fields = ("name", "scope", "django_permission", "created_at", "updated_at")

    @display(description=_("Granted by"))
    def roles_display(self, obj: PermissionDefinition) -> str:
        roles = PERMISSIONS.get(obj.name, ())
        return ", ".join(str(role) for role in roles) or "everyone (public)"

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


# Unfold-styled group admin so group -> permission grants read well.
admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(BaseGroupAdmin, UnfoldModelAdmin):
    pass


__all__ = [
    "GroupAdmin",
    "PermissionDefinitionAdmin",
    "RoleDefinitionAdmin",
    "dashboard_callback",
    "environment_callback",
]

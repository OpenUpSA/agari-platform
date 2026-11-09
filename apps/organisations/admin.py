"""Unfold admin for organisations and their memberships.

Membership rows are the RBAC source of truth, so they are editable directly
here — adding a membership row is the Django-native equivalent of the Keycloak
"add user to group" step it replaces.
"""

from __future__ import annotations

from django.contrib import admin
from django.db.models import Count, Q
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline
from unfold.contrib.filters.admin import ChoicesDropdownFilter, RelatedDropdownFilter
from unfold.decorators import display

from apps.accounts.models import User
from apps.core.enums import OrgRole

from .models import Organisation, OrganisationMembership


class OrganisationMembershipInline(TabularInline):
    model = OrganisationMembership
    fk_name = "organisation"
    extra = 0
    autocomplete_fields = ("user",)
    fields = ("user", "role", "created_at", "deleted_at")
    readonly_fields = ("created_at",)
    tab = True


@admin.register(Organisation)
class OrganisationAdmin(ModelAdmin):
    list_display = (
        "name",
        "abbreviation",
        "display_owner",
        "sharing_policy",
        "display_members",
        "display_projects",
        "deleted_at",
    )
    list_filter = ("sharing_policy", "deleted_at", "created_at")
    search_fields = ("name", "abbreviation", "about")
    autocomplete_fields = ("owner",)
    readonly_fields = ("id", "slug", "created_at", "updated_at", "deleted_at")
    inlines = (OrganisationMembershipInline,)
    compressed_fields = True
    warn_unsaved_form = True

    def get_queryset(self, request):
        return Organisation.all_objects.select_related("owner").annotate(
            _members=Count(
                "memberships",
                filter=Q(memberships__deleted_at__isnull=True),
                distinct=True,
            ),
            _projects=Count("projects", distinct=True),
        )

    @display(description=_("Owner"))
    def display_owner(self, obj: Organisation) -> str:
        return obj.owner.email if obj.owner_id else "—"

    @display(description=_("Members"), ordering="_members")
    def display_members(self, obj: Organisation) -> int:
        return obj._members

    @display(description=_("Projects"), ordering="_projects")
    def display_projects(self, obj: Organisation) -> int:
        return obj._projects


@admin.register(OrganisationMembership)
class OrganisationMembershipAdmin(ModelAdmin):
    list_display = ("user", "organisation", "display_role", "created_at", "deleted_at")
    list_filter = (
        ("role", ChoicesDropdownFilter),
        ("organisation", RelatedDropdownFilter),
        "deleted_at",
    )
    search_fields = ("user__email", "user__name", "user__surname", "organisation__name")
    autocomplete_fields = ("user", "organisation")
    readonly_fields = ("id", "created_at", "updated_at", "deleted_at")
    list_select_related = ("user", "organisation")

    @display(description=_("Role"), label={role.value: role.label for role in OrgRole})
    def display_role(self, obj: OrganisationMembership) -> str:
        return str(obj.role)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "user":
            kwargs["queryset"] = User.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

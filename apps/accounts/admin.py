"""Unfold-styled admin for accounts."""

from __future__ import annotations

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.db.models import Count
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin
from unfold.contrib.filters.admin import RangeDateFilter, RelatedDropdownFilter
from unfold.decorators import display
from unfold.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm

from .models import User


@admin.register(User)
class UserAdmin(BaseUserAdmin, ModelAdmin):
    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm

    list_display = (
        "email",
        "display_name",
        "show_active",
        "show_staff",
        "show_system_admin",
        "display_memberships",
        "last_seen_at",
    )
    list_filter = (
        "is_active",
        "is_staff",
        "is_superuser",
        ("last_seen_at", RangeDateFilter),
        ("date_joined", RangeDateFilter),
        ("primary_organisation", RelatedDropdownFilter),
    )
    list_filter_submit = True
    search_fields = ("email", "username", "name", "surname", "title")
    ordering = ("email",)
    date_hierarchy = "date_joined"
    readonly_fields = ("id", "date_joined", "last_login", "last_seen_at", "deleted_at")
    list_per_page = 25
    compressed_fields = True

    fieldsets = (
        (None, {"fields": ("id", "email", "username", "password")}),
        (_("Identity"), {"fields": ("title", "name", "surname", "bio")}),
        (_("Organisation"), {"fields": ("primary_organisation", "preferences", "attributes")}),
        (_("Governance"), {"fields": ("accepted_terms", "accepted_governance")}),
        (
            _("Roles"),
            {
                "fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions"),
                "description": _(
                    "Global roles are granted through <b>Groups</b> "
                    "(<code>agari-org-*</code> / <code>agari-project-*</code>). Scoped roles come "
                    "from organisation and project memberships instead - see the "
                    "Role definitions page for the roles and their permissions."
                ),
            },
        ),
        (
            _("Timestamps"),
            {"fields": ("last_login", "last_seen_at", "date_joined", "deleted_at")},
        ),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "username", "name", "surname", "password1", "password2"),
            },
        ),
    )
    filter_horizontal = ("groups", "user_permissions")

    def get_queryset(self, request):
        return (
            User.all_objects.select_related("primary_organisation")
            .prefetch_related("groups", "organisation_memberships__organisation")
            .annotate(_memberships=Count("organisation_memberships", distinct=True))
        )

    @display(description=_("Name"), ordering="name")
    def display_name(self, obj: User):
        return obj.full_name or obj.email

    @display(description=_("Active"), boolean=True, ordering="is_active")
    def show_active(self, obj: User) -> bool:
        return obj.is_active

    @display(description=_("Staff"), boolean=True, ordering="is_staff")
    def show_staff(self, obj: User) -> bool:
        return obj.is_staff

    @display(description=_("System admin"), boolean=True)
    def show_system_admin(self, obj: User) -> bool:
        return obj.is_system_admin

    @display(description=_("Organisations"))
    def display_memberships(self, obj: User) -> str:
        names = [m.organisation.name for m in obj.organisation_memberships.all() if m.organisation]
        return ", ".join(sorted(names)) or "—"

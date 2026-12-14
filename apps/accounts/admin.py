"""Unfold-styled admin for accounts."""

from __future__ import annotations

from django import forms
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.db.models import Count
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin
from unfold.contrib.filters.admin import RangeDateFilter, RelatedDropdownFilter
from unfold.decorators import display

from apps.core.admin_links import changelist_link, count_subquery
from apps.submissions.models import Isolate, Submission

from .models import User


class UserChangeForm(forms.ModelForm):
    """The user change form, without a password field because there are no passwords.

    Unfold's ``UserChangeForm`` is not used because it always installs a
    widget on ``password``.
    """

    class Meta:
        model = User
        # The admin narrows this further to the fieldsets below.
        fields = (
            "email",
            "username",
            "title",
            "name",
            "surname",
            "bio",
            "primary_organisation",
            "preferences",
            "attributes",
            "accepted_terms",
            "accepted_governance",
            "is_active",
            "is_staff",
            "is_superuser",
            "groups",
            "user_permissions",
        )


class UserCreationForm(forms.ModelForm):
    """Create an account without a password: sign-in is by emailed link."""

    class Meta:
        model = User
        fields = ("email", "username", "name", "surname")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Left blank, the username is the email address (see ``save``).
        self.fields["username"].required = False

    def save(self, commit: bool = True) -> User:
        user = super().save(commit=False)
        user.email = user.email.lower()
        user.username = user.username or user.email
        user.set_unusable_password()
        if commit:
            user.save()
        return user


@admin.register(User)
class UserAdmin(BaseUserAdmin, ModelAdmin):
    form = UserChangeForm
    add_form = UserCreationForm

    list_display = (
        "email",
        "display_name",
        "show_active",
        "show_staff",
        "show_system_admin",
        "display_memberships",
        "display_submissions",
        "display_isolates",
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
        (None, {"fields": ("id", "email", "username")}),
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
                "fields": ("email", "username", "name", "surname"),
            },
        ),
    )
    filter_horizontal = ("groups", "user_permissions")

    def get_urls(self):
        # No passwords exist, so there is no "change password" page.
        return [
            url
            for url in super().get_urls()
            if getattr(url, "name", "") != "auth_user_password_change"
        ]

    def get_queryset(self, request):
        return (
            User.all_objects.select_related("primary_organisation")
            .prefetch_related("groups", "organisation_memberships__organisation")
            .annotate(
                _memberships=Count("organisation_memberships", distinct=True),
                _submissions=count_subquery(Submission.objects.all(), "pk", "user"),
                _isolates=count_subquery(Isolate.objects.all(), "pk", "submission__user"),
            )
        )

    @display(description=_("Submissions uploaded"))
    def display_submissions(self, obj) -> str:
        return changelist_link("submissions.submission", obj._submissions, user__id__exact=obj.pk)

    @display(description=_("Isolates uploaded"))
    def display_isolates(self, obj) -> str:
        return changelist_link(
            "submissions.isolate", obj._isolates, submission__user__id__exact=obj.pk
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

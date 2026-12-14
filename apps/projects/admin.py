"""Unfold admin for projects and their memberships.

This screen replaces the Keycloak "Users → attributes" workflow: project
membership is a row you can edit, with ``role`` as a first-class choice field.
Deleting a row here is a hard delete; use the ``deleted_at`` field to soft
delete if you want the restore endpoint to be able to bring the row back.
"""

from __future__ import annotations

from django.contrib import admin
from django.db.models import Count, Q
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline
from unfold.contrib.filters.admin import ChoicesDropdownFilter, RelatedDropdownFilter
from unfold.decorators import display

from apps.core.admin_links import changelist_link, count_subquery
from apps.core.enums import Privacy, ProjectRole
from apps.submissions.models import Isolate, Submission

from .models import Project, ProjectMembership


class ProjectMembershipInline(TabularInline):
    model = ProjectMembership
    fk_name = "project"
    extra = 0
    autocomplete_fields = ("user",)
    fields = ("user", "role", "created_at", "deleted_at")
    readonly_fields = ("created_at",)
    tab = True


@admin.register(Project)
class ProjectAdmin(ModelAdmin):
    list_display = (
        "name",
        "display_organisation",
        "display_pathogen",
        "display_privacy",
        "display_members",
        "display_submissions",
        "display_isolates",
        "display_owner",
        "deleted_at",
    )
    list_filter = (
        ("privacy", ChoicesDropdownFilter),
        ("organisation", RelatedDropdownFilter),
        ("pathogen", RelatedDropdownFilter),
        "deleted_at",
        "created_at",
    )
    search_fields = ("name", "description", "organisation__name", "pathogen__name")
    autocomplete_fields = ("organisation", "pathogen", "user")
    readonly_fields = ("id", "created_at", "updated_at", "deleted_at")
    list_select_related = ("organisation", "pathogen", "user")
    inlines = (ProjectMembershipInline,)
    compressed_fields = True
    warn_unsaved_form = True

    def get_queryset(self, request):
        return Project.all_objects.select_related("organisation", "pathogen", "user").annotate(
            _members=Count(
                "memberships", filter=Q(memberships__deleted_at__isnull=True), distinct=True
            ),
            _submissions=count_subquery(Submission.objects.all(), "pk", "project"),
            _isolates=count_subquery(Isolate.objects.all(), "pk", "submission__project"),
        )

    @display(description=_("Organisation"))
    def display_organisation(self, obj: Project) -> str:
        return obj.organisation.name if obj.organisation_id else "—"

    @display(description=_("Pathogen"))
    def display_pathogen(self, obj: Project) -> str:
        return obj.pathogen.name if obj.pathogen_id else "—"

    @display(
        description=_("Privacy"),
        label={
            Privacy.PUBLIC: "success",
            Privacy.SEMI_PRIVATE: "warning",
            Privacy.PRIVATE: "danger",
        },
    )
    def display_privacy(self, obj: Project) -> str:
        return obj.privacy

    @display(description=_("Members"), ordering="_members")
    def display_members(self, obj: Project) -> int:
        return obj._members

    @display(description=_("Submissions"))
    def display_submissions(self, obj) -> str:
        return changelist_link(
            "submissions.submission", obj._submissions, project__id__exact=obj.pk
        )

    @display(description=_("Isolates"))
    def display_isolates(self, obj) -> str:
        return changelist_link(
            "submissions.isolate", obj._isolates, submission__project__id__exact=obj.pk
        )

    @display(description=_("Created by"))
    def display_owner(self, obj: Project) -> str:
        return obj.user.email if obj.user_id else "—"


@admin.register(ProjectMembership)
class ProjectMembershipAdmin(ModelAdmin):
    list_display = ("user", "project", "display_role", "created_at", "deleted_at")
    list_filter = (
        ("role", ChoicesDropdownFilter),
        ("project__organisation", RelatedDropdownFilter),
        "deleted_at",
    )
    search_fields = ("user__email", "user__name", "user__surname", "project__name")
    autocomplete_fields = ("user", "project")
    readonly_fields = ("id", "created_at", "updated_at", "deleted_at")
    list_select_related = ("user", "project")

    @display(description=_("Role"), label={role.value: role.label for role in ProjectRole})
    def display_role(self, obj: ProjectMembership) -> str:
        return str(obj.role)

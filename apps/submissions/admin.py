"""Unfold admin for submissions, isolates and uploaded files.

The operators who used to fix submissions with psql need a place to see what a
submission is doing. Isolates and files are inlines on the submission page
because that is the only context in which they make sense; both are read-only —
the API owns every write path, and an isolate edited by hand would silently
disagree with Elasticsearch.
"""

from __future__ import annotations

import json

from django.contrib import admin
from django.db.models import Count
from django.utils.html import format_html
from unfold.admin import ModelAdmin, TabularInline
from unfold.contrib.filters.admin import (
    ChoicesDropdownFilter,
    RangeDateFilter,
    RelatedDropdownFilter,
)
from unfold.decorators import display

from apps.core.admin_links import (
    LINK_CLASSES,
    RelatedOnlyDropdownFilter,
    UploaderFilter,
    changelist_link,
)

from .models import Isolate, Submission, SubmissionFile


def _project_cell(project):
    """Project name linking to that project's isolates."""
    return changelist_link(
        "submissions.isolate", project.name, submission__project__id__exact=project.pk
    )


def _pathogen_name(project) -> str:
    return project.pathogen.name if project.pathogen_id else "—"


def _uploader_email(submission) -> str:
    return submission.user.email if submission.user_id else "—"


class IsolateInline(TabularInline):
    model = Isolate
    extra = 0
    fields = ("tsv_row", "isolate_id", "status", "error_summary", "seq_error", "created_at")
    readonly_fields = fields
    show_change_link = True
    per_page = 25

    def has_add_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    @display(description="Schema errors")
    def error_summary(self, obj):
        if not obj.error:
            return "—"
        if isinstance(obj.error, list):
            return f"{len(obj.error)} error(s)"
        return obj.error


class SubmissionFileInline(TabularInline):
    model = SubmissionFile
    extra = 0
    fields = ("filename", "file_type", "file_size", "object_id", "is_split", "created_at")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(Submission)
class SubmissionAdmin(ModelAdmin):
    list_display = (
        "submission_name",
        "project_link",
        "pathogen",
        "organisation",
        "status_badge",
        "isolate_count",
        "file_count",
        "owner",
        "created_at",
    )
    list_filter = (
        ("status", ChoicesDropdownFilter),
        ("project__organisation", RelatedDropdownFilter),
        ("project", RelatedDropdownFilter),
        ("project__pathogen", RelatedDropdownFilter),
        ("user", UploaderFilter),
        ("created_at", RangeDateFilter),
    )
    list_filter_submit = True
    search_fields = ("submission_name", "id", "project__name", "user__email")
    list_select_related = ("project", "project__pathogen", "project__organisation", "user")
    ordering = ("-created_at",)
    date_hierarchy = "created_at"
    readonly_fields = ("id", "status", "error", "created_at", "updated_at")
    inlines = (SubmissionFileInline, IsolateInline)
    compressed_fields = True

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .select_related("project", "project__pathogen", "project__organisation", "user")
            .annotate(
                _isolate_count=Count("isolates", distinct=True),
                _file_count=Count("files", distinct=True),
            )
        )

    @display(description="Project", ordering="project__name")
    def project_link(self, obj):
        return format_html(
            '<a class="{}" href="{}">{}</a>',
            LINK_CLASSES,
            f"/admin/submissions/submission/?project__id__exact={obj.project_id}",
            obj.project.name,
        )

    @display(description="Status", ordering="status", label=True)
    def status_badge(self, obj):
        colours = {
            "draft": "info",
            "validating": "warning",
            "validated": "success",
            "published": "success",
            "error": "danger",
        }
        return obj.status, colours.get(obj.status, "info")

    @display(description="Pathogen", ordering="project__pathogen__name")
    def pathogen(self, obj):
        return _pathogen_name(obj.project)

    @display(description="Organisation", ordering="project__organisation__name")
    def organisation(self, obj):
        return obj.project.organisation.name

    @display(description="Isolates", ordering="_isolate_count")
    def isolate_count(self, obj):
        return changelist_link(
            "submissions.isolate",
            obj._isolate_count,  # noqa: SLF001 - annotated above
            submission__id__exact=obj.pk,
        )

    @display(description="Files")
    def file_count(self, obj):
        return obj._file_count  # noqa: SLF001 - annotated above

    @display(description="Uploader", ordering="user__email")
    def owner(self, obj):
        return _uploader_email(obj)


@admin.register(Isolate)
class IsolateAdmin(ModelAdmin):
    list_display = (
        "isolate_id",
        "submission_link",
        "project_link",
        "pathogen",
        "uploader",
        "status",
        "has_sequence",
        "has_errors",
        "created_at",
    )
    list_filter = (
        ("status", ChoicesDropdownFilter),
        ("submission__project__organisation", RelatedDropdownFilter),
        ("submission__project", RelatedDropdownFilter),
        ("submission__project__pathogen", RelatedDropdownFilter),
        ("submission__user", UploaderFilter),
        ("submission", RelatedOnlyDropdownFilter),
        ("created_at", RangeDateFilter),
    )
    list_filter_submit = True
    search_fields = (
        "isolate_id",
        "id",
        "submission__submission_name",
        "submission__project__name",
        "submission__user__email",
    )
    list_select_related = (
        "submission",
        "submission__project",
        "submission__project__pathogen",
        "submission__user",
    )
    ordering = ("-created_at",)
    readonly_fields = (
        "id",
        "submission",
        "object_id",
        "isolate_id",
        "status",
        "error_pretty",
        "seq_error_pretty",
        "isolate_data_pretty",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def get_fields(self, request, obj=None):
        return list(self.readonly_fields)

    @display(description="Submission", ordering="submission__submission_name")
    def submission_link(self, obj):
        return format_html(
            '<a class="{}" href="/admin/submissions/submission/{}/change/">{}</a>',
            LINK_CLASSES,
            obj.submission_id,
            obj.submission.submission_name,
        )

    @display(description="Project", ordering="submission__project__name")
    def project_link(self, obj):
        return _project_cell(obj.submission.project)

    @display(description="Pathogen", ordering="submission__project__pathogen__name")
    def pathogen(self, obj):
        return _pathogen_name(obj.submission.project)

    @display(description="Uploader", ordering="submission__user__email")
    def uploader(self, obj):
        return _uploader_email(obj.submission)

    @display(description="Sequence", boolean=True)
    def has_sequence(self, obj):
        return bool(obj.object_id)

    @display(description="Errors", boolean=True)
    def has_errors(self, obj):
        return bool(obj.error or obj.seq_error)

    @display(description="Schema errors")
    def error_pretty(self, obj):
        if not obj.error:
            return "—"
        return format_html("<pre>{}</pre>", json.dumps(obj.error, indent=2, default=str))

    @display(description="Sequence error")
    def seq_error_pretty(self, obj):
        if not obj.seq_error:
            return "—"
        return format_html("<pre>{}</pre>", json.dumps(obj.seq_error, indent=2, default=str))

    @display(description="Isolate data")
    def isolate_data_pretty(self, obj):
        return format_html(
            "<pre>{}</pre>", json.dumps(obj.isolate_data or {}, indent=2, default=str)
        )


@admin.register(SubmissionFile)
class SubmissionFileAdmin(ModelAdmin):
    list_display = (
        "filename",
        "submission_link",
        "project_link",
        "uploader",
        "file_type",
        "file_size",
        "is_split",
        "created_at",
    )
    list_filter = (
        "file_type",
        "is_split",
        ("submission__project", RelatedDropdownFilter),
        ("submission__user", UploaderFilter),
        "created_at",
    )
    list_filter_submit = True
    search_fields = (
        "filename",
        "id",
        "object_id",
        "submission__submission_name",
        "submission__project__name",
        "submission__user__email",
    )
    list_select_related = ("submission", "submission__project", "submission__user")
    ordering = ("-created_at",)
    readonly_fields = (
        "id",
        "created_at",
        *[f.name for f in SubmissionFile._meta.fields if f.name != "created_at"],
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    @display(description="Submission", ordering="submission__submission_name")
    def submission_link(self, obj):
        return format_html(
            '<a class="{}" href="/admin/submissions/submission/{}/change/">{}</a>',
            LINK_CLASSES,
            obj.submission_id,
            obj.submission.submission_name,
        )

    @display(description="Project", ordering="submission__project__name")
    def project_link(self, obj):
        return _project_cell(obj.submission.project)

    @display(description="Uploader", ordering="submission__user__email")
    def uploader(self, obj):
        return _uploader_email(obj.submission)

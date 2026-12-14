"""Unfold admin for pathogen reference data."""

from __future__ import annotations

from django.contrib import admin
from django.db import models
from django.db.models import Count
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline
from unfold.contrib.filters.admin import RelatedDropdownFilter
from unfold.decorators import display

from apps.core.admin_links import changelist_link, count_subquery
from apps.core.widgets import JSONViewerWidget
from apps.submissions.models import Isolate, Submission

from .models import Pathogen, Schema


class SchemaInline(TabularInline):
    model = Schema
    extra = 0
    fields = ("name", "version", "description", "schema")
    readonly_fields = ("version",)
    show_change_link = True
    tab = True
    formfield_overrides = {models.JSONField: {"widget": JSONViewerWidget}}


@admin.register(Pathogen)
class PathogenAdmin(ModelAdmin):
    list_display = (
        "name",
        "scientific_name",
        "display_schema",
        "display_projects",
        "display_submissions",
        "display_isolates",
        "deleted_at",
    )
    list_filter = (("schema", RelatedDropdownFilter), "deleted_at")
    search_fields = ("name", "scientific_name", "description")
    readonly_fields = ("id", "created_at", "updated_at", "deleted_at")
    inlines = (SchemaInline,)
    compressed_fields = True
    warn_unsaved_form = True

    def get_queryset(self, request):
        return Pathogen.all_objects.select_related("schema").annotate(
            _projects=Count("projects", distinct=True),
            _submissions=count_subquery(Submission.objects.all(), "pk", "project__pathogen"),
            _isolates=count_subquery(Isolate.objects.all(), "pk", "submission__project__pathogen"),
        )

    @display(description=_("Current schema"))
    def display_schema(self, obj: Pathogen) -> str:
        return str(obj.schema) if obj.schema_id else "—"

    @display(description=_("Projects"), ordering="_projects")
    def display_projects(self, obj: Pathogen) -> int:
        return obj._projects

    @display(description=_("Submissions"))
    def display_submissions(self, obj) -> str:
        return changelist_link(
            "submissions.submission", obj._submissions, project__pathogen__id__exact=obj.pk
        )

    @display(description=_("Isolates"))
    def display_isolates(self, obj) -> str:
        return changelist_link(
            "submissions.isolate", obj._isolates, submission__project__pathogen__id__exact=obj.pk
        )


@admin.register(Schema)
class SchemaAdmin(ModelAdmin):
    list_display = ("name", "pathogen", "version", "display_fields", "created_at", "deleted_at")
    list_filter = (("pathogen", RelatedDropdownFilter), "deleted_at")
    search_fields = ("name", "description", "pathogen__name")
    autocomplete_fields = ("pathogen",)
    readonly_fields = ("id", "version", "created_at", "updated_at", "deleted_at")
    compressed_fields = True
    formfield_overrides = {models.JSONField: {"widget": JSONViewerWidget}}

    def get_queryset(self, request):
        return Schema.all_objects.select_related("pathogen")

    @display(description=_("Fields"))
    def display_fields(self, obj: Schema) -> int:
        return obj.field_count

"""Unfold admin for pathogen reference data."""

from __future__ import annotations

from django.contrib import admin
from django.db import models
from django.db.models import Count
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline
from unfold.contrib.filters.admin import RelatedDropdownFilter
from unfold.decorators import display

from apps.core.widgets import JSONViewerWidget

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
    list_display = ("name", "scientific_name", "display_schema", "display_projects", "deleted_at")
    list_filter = (("schema", RelatedDropdownFilter), "deleted_at")
    search_fields = ("name", "scientific_name", "description")
    readonly_fields = ("id", "created_at", "updated_at", "deleted_at")
    inlines = (SchemaInline,)
    compressed_fields = True
    warn_unsaved_form = True

    def get_queryset(self, request):
        return Pathogen.all_objects.select_related("schema").annotate(
            _projects=Count("projects", distinct=True)
        )

    @display(description=_("Current schema"))
    def display_schema(self, obj: Pathogen) -> str:
        return str(obj.schema) if obj.schema_id else "—"

    @display(description=_("Projects"), ordering="_projects")
    def display_projects(self, obj: Pathogen) -> int:
        return obj._projects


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

"""URL patterns for pathogens and schemas."""

from __future__ import annotations

from django.urls import path

from . import views

#: Mounted at ``/pathogens/``.
urlpatterns = [
    path("", views.PathogenListCreateView.as_view(), name="pathogen-list"),
    path("<uuid:pathogen_id>", views.PathogenDetailView.as_view(), name="pathogen-detail"),
    path(
        "<uuid:pathogen_id>/restore",
        views.PathogenRestoreView.as_view(),
        name="pathogen-restore",
    ),
]

#: Mounted at ``/schemas/``.
schema_urlpatterns = [
    path("", views.SchemaListCreateView.as_view(), name="schema-list"),
    path("<uuid:schema_id>", views.SchemaDetailView.as_view(), name="schema-detail"),
]

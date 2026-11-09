"""``/search/...`` URLs."""

from __future__ import annotations

from django.urls import path

from .views import ReindexSingleView, ReindexView, SearchView

app_name = "search"

urlpatterns = [
    path("", SearchView.as_view(), name="search"),
    path("reindex", ReindexView.as_view(), name="reindex"),
    path(
        "reindex/<uuid:submission_id>",
        ReindexSingleView.as_view(),
        name="reindex-submission",
    ),
]

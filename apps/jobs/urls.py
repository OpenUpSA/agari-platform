"""``/admin/...`` URLs.

``/admin/stats`` and ``/admin/jobs`` are legacy REST endpoints: the Flask service
always served them, ``system_admin_access``-gated, and the React dashboard reads
them. They are therefore enabled by default and can be switched off with
``AGARI_EXPOSE_ADMIN_API=False`` (``DEBUG`` implies on). When they are off the
routes still resolve, so a caller gets a JSON 404 instead of a path that looks
like it should exist.
"""

from __future__ import annotations

from django.conf import settings
from django.http import Http404
from django.urls import path

from .views import AdminJobDetailView, AdminJobListView, AdminStatsView

app_name = "jobs"

__all__ = ["admin_urlpatterns", "app_name"]

_ROUTES = (
    ("stats", AdminStatsView, "stats"),
    ("jobs", AdminJobListView, "job-list"),
    ("jobs/<str:job_id>", AdminJobDetailView, "job-detail"),
)

ENABLED = bool(settings.DEBUG or getattr(settings, "AGARI_EXPOSE_ADMIN_API", False))


def _hidden(request, *args, **kwargs):
    raise Http404


admin_urlpatterns = [
    path(route, view.as_view() if ENABLED else _hidden, name=name) for route, view, name in _ROUTES
]

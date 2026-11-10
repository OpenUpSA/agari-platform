"""Core URL configuration.

``info_urlpatterns`` is mounted under ``/info/`` alongside
``apps.accounts.urls.info_urlpatterns`` — Django's resolver falls through to the
next include when a sub-resolver does not match, so both apps can contribute to
the same prefix.
"""

from __future__ import annotations

from django.urls import path

from .views import (
    DatabaseHealthView,
    HealthView,
    PermissionMetadataView,
    PermissionsCheckView,
    PermissionsView,
    VersionView,
)

#: Routes contributed by the core app under ``/info/``.
info_urlpatterns = [
    path("health", HealthView.as_view(), name="health"),
    path("health/db", DatabaseHealthView.as_view(), name="health-db"),
    path("version", VersionView.as_view(), name="version"),
    path("permissions", PermissionsView.as_view(), name="permissions"),
    path("permissions/meta", PermissionMetadataView.as_view(), name="permissions-meta"),
    path("permissions/check", PermissionsCheckView.as_view(), name="permissions-check"),
]

urlpatterns: list = []

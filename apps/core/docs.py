"""OpenAPI schema and documentation views.

``drf-spectacular`` ships its own views, but they carry no access declaration, so
the ``core.E004`` check rejects them — correctly, since the schema lists every
endpoint and the permission name each one enforces. These subclasses declare the
guarding explicitly.

The docs are public while ``AGARI_PUBLIC_DOCS`` is on (it defaults to ``DEBUG``),
and require a valid token otherwise. That keeps the local developer experience
identical to the Flask app, where the Swagger UI was served unauthenticated, and
avoids publishing the schema in production.
"""

from __future__ import annotations

from django.conf import settings
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)
from rest_framework.permissions import AllowAny

from .drf import AgariPermissionMixin

__all__ = ["SchemaView", "SwaggerView", "RedocView"]


class _DocsView(AgariPermissionMixin):
    """Authenticated by default; anonymous only when docs are explicitly public."""

    authentication_required = True

    def get_permissions(self):
        if getattr(settings, "AGARI_PUBLIC_DOCS", False):
            return [AllowAny()]
        return super().get_permissions()


class SchemaView(_DocsView, SpectacularAPIView):
    """``GET /api/schema/`` — the OpenAPI 3 document."""


class SwaggerView(_DocsView, SpectacularSwaggerView):
    """``GET /docs/`` — the interactive UI that replaced Flask-RESTX."""

    url_name = "schema"


class RedocView(_DocsView, SpectacularRedocView):
    """``GET /redoc/`` — the alternate UI."""

    url_name = "schema"

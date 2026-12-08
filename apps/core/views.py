"""Core views: health probes and the permission registry.

Response shapes here are frozen — the frontend and the Kubernetes probes both
read them (``/info/health`` is the readiness/liveness path in the Helm chart).
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import connections
from django.db.utils import OperationalError
from django.http import JsonResponse
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from .drf import AgariPermissionMixin
from .enums import OrgRole, ProjectRole
from .permissions import PERMISSION_NAMES, Scope, as_api_payload, scope_for
from .rbac import PermissionEngine


class HealthView(AgariPermissionMixin, APIView):
    """GET /info/health — check application health status."""

    #: Public: this is the Kubernetes liveness/readiness probe.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def get(self, request: Request) -> Response:
        return Response({"status": "healthy", "version": settings.VERSION})


class DatabaseHealthView(AgariPermissionMixin, APIView):
    """GET /info/health/db — check database connectivity."""

    #: Public: deep health probe.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def get(self, request: Request) -> Response:
        try:
            connections["default"].cursor().execute("SELECT 1")
        except OperationalError:
            return Response(
                {"status": "unhealthy", "error": "Database connection failed"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except Exception as exc:  # pragma: no cover - defensive
            return Response(
                {"status": "unhealthy", "error": f"Database connection failed: {exc}"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({"status": "healthy"})


class VersionView(AgariPermissionMixin, APIView):
    """GET /info/version — the release version of the platform."""

    #: Public: harmless, and useful for ops and client diagnostics.
    public = True
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def get(self, request: Request) -> Response:
        return Response({"version": settings.VERSION})


class PermissionsView(AgariPermissionMixin, APIView):
    """GET /info/permissions — the registry: permission -> granting roles."""

    authentication_required = True

    def get(self, request: Request) -> Response:
        return Response(as_api_payload())


class PermissionMetadataView(AgariPermissionMixin, APIView):
    """GET /info/permissions/meta — scopes, plus role vocabularies.

    Useful for building role pickers without hardcoding the vocabulary in the
    client.
    """

    authentication_required = True

    def get(self, request: Request) -> Response:
        return Response(
            {
                "scopes": {name: scope_for(name) for name in PERMISSION_NAMES},
                "scope_values": [str(scope) for scope in Scope],
                "org_roles": [str(role) for role in OrgRole.values],
                "project_roles": [str(role) for role in ProjectRole.values],
            }
        )


class PermissionsCheckView(AgariPermissionMixin, APIView):
    """POST /info/permissions/check — dry-run a permission decision.

    Request body: ``{"permission": "...", "resource_type": "project", "resource_id": "..."}``
    """

    authentication_required = True

    def post(self, request: Request) -> Response:
        data = request.data or {}
        if not data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        permission = data.get("permission")
        if not permission:
            return Response({"error": "Permission is required"}, status=status.HTTP_400_BAD_REQUEST)

        resource_type = data.get("resource_type")
        resource_id = data.get("resource_id")

        obj = self._resolve_resource(resource_type, resource_id)
        decision = PermissionEngine(request.user).check(permission, obj)
        return Response({"has_permission": decision.granted, "details": decision.as_details()})

    @staticmethod
    def _resolve_resource(resource_type: str | None, resource_id: str | None) -> Any | None:
        if not resource_type or not resource_id:
            return None
        from django.apps import apps

        model_name = {
            "project": ("projects", "Project"),
            "organisation": ("organisations", "Organisation"),
            "submission": ("submissions", "Submission"),
            "isolate": ("submissions", "Isolate"),
            "pathogen": ("pathogens", "Pathogen"),
            "schema": ("pathogens", "Schema"),
        }.get(resource_type)
        if model_name is None:
            return None
        model = apps.get_model(*model_name)
        from apps.core.utils import parse_uuid

        return model.all_objects.filter(pk=parse_uuid(resource_id)).first()


# ---------------------------------------------------------------------------
# Error handlers
# ---------------------------------------------------------------------------
def not_found(request, exception=None) -> JsonResponse:
    """404 in the API envelope.

    Without this, a path that matches no URL pattern — a malformed id, an unknown
    route — answered with Django's HTML page, and the React client could not read
    ``response.error``.
    """
    return JsonResponse({"error": "Not found"}, status=404)


def server_error(request) -> JsonResponse:
    """500 in the API envelope, carrying the request id for log correlation."""
    from .middleware import get_current_request_id

    payload: dict[str, Any] = {"error": "Internal server error"}
    request_id = getattr(request, "request_id", "") or get_current_request_id()
    if request_id:
        payload["request_id"] = request_id
    return JsonResponse(payload, status=500)

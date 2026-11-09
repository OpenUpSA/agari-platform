"""``GET /activity-log/<resource_id>``.

Auth-only in the legacy service — the permission decorator was written and then
commented out (``#@require_permission('view_activity_log')``). The registry has
carried a ``view_activity_log`` permission since the beginning, so this endpoint
now actually uses it.
"""

from __future__ import annotations

from typing import Any

from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.drf import AgariPermissionMixin

from .models import ActivityLog
from .serializers import ActivityLogSerializer

DEFAULT_LIMIT = 10
MAX_LIMIT = 100


class ActivityLogView(AgariPermissionMixin, APIView):
    """Paged activity log for one resource (project, organisation, submission)."""

    agari_permission = "view_activity_log"

    def get_permission_object(self):
        """Resolve the resource so an org/project role can satisfy the check.

        ``view_activity_log`` is granted to org and project roles, and the engine
        needs the object to know *which* organisation or project is being read.
        """
        from apps.organisations.models import Organisation
        from apps.projects.models import Project
        from apps.submissions.models import Submission

        resource_id = self.kwargs.get("resource_id")
        return (
            Project.objects.filter(pk=resource_id).first()
            or Organisation.objects.filter(pk=resource_id).first()
            or Submission.objects.filter(pk=resource_id).select_related("project").first()
            or ActivityLog.objects.filter(resource_id=resource_id).first()
        )

    def get(self, request: Request, resource_id: str) -> Response:
        try:
            page = max(int(request.GET.get("page", 1)), 1)
            limit = min(max(int(request.GET.get("limit", DEFAULT_LIMIT)), 1), MAX_LIMIT)
        except (TypeError, ValueError):
            return Response(
                {"error": "page and limit must be integers"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        entries = ActivityLog.objects.for_resource(resource_id).newest_first()
        total_entries = entries.count()
        total_pages = (total_entries + limit - 1) // limit
        offset = (page - 1) * limit
        rows: list[Any] = list(entries[offset : offset + limit])

        return Response(
            {
                "logs": ActivityLogSerializer(rows, many=True).data,
                "pagination": {
                    "page": page,
                    "limit": limit,
                    "total_entries": total_entries,
                    "total_pages": total_pages,
                    "has_next": page < total_pages,
                    "has_prev": page > 1,
                },
            }
        )

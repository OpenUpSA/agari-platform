"""Admin endpoints: platform statistics and the job queue.

All three legacy endpoints were ``system_admin_access``-gated, which is how they
stay here. They are the only place the frontend touches the queue directly, and
the shapes are unchanged: ``{"total_projects", "total_submissions",
"total_isolates"}``, ``{"jobs": [...], "total": n}``, and the job row itself.
"""

from __future__ import annotations

import logging
from typing import Any

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.drf import AgariPermissionMixin
from apps.organisations.models import Organisation
from apps.projects.models import Project
from apps.submissions.models import Isolate, Submission

from .compat import job_detail, job_summary, requeue, status_to_legacy

logger = logging.getLogger(__name__)

User = get_user_model()

__all__ = ["AdminJobDetailView", "AdminJobListView", "AdminStatsView"]

JOB_STATUSES = ("pending", "in_progress", "done", "failed")


def _task_results():
    """The django-tasks result table, imported lazily so the app can boot
    without a configured task backend (system checks, docs builds)."""
    from django_tasks_db.models import DBTaskResult

    return DBTaskResult


class AdminStatsView(AgariPermissionMixin, APIView):
    """``GET /admin/stats``."""

    agari_permission = "system_admin_access"

    def get(self, request: Request) -> Response:
        try:
            counts = {
                "total_projects": Project.objects.filter(deleted_at__isnull=True).count(),
                "total_submissions": Submission.objects.count(),
                "total_isolates": Isolate.objects.filter(deleted_at__isnull=True).count(),
                # Additive: everything else the dashboard wants, so it does not
                # have to make five calls.
                "total_users": User.all_objects.filter(deleted_at__isnull=True).count(),
                "total_organisations": Organisation.objects.filter(deleted_at__isnull=True).count(),
                "total_pathogens": self._pathogen_count(),
            }
            counts["jobs"] = self._job_counts()
            return Response(counts)
        except Exception as exc:
            logger.exception("Error retrieving admin stats")
            return Response(
                {"error": f"Statistics retrieval error: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @staticmethod
    def _pathogen_count() -> int:
        from apps.pathogens.models import Pathogen

        return Pathogen.objects.filter(deleted_at__isnull=True).count()

    @staticmethod
    def _job_counts() -> dict[str, int]:
        from django.db.models import Count

        counts = dict.fromkeys(JOB_STATUSES, 0)
        try:
            rows = _task_results().objects.values("status").annotate(total=Count("status"))
        except Exception:  # pragma: no cover - task table missing
            return counts
        for row in rows:
            counts[status_to_legacy(row["status"])] = row["total"]
        return counts


class AdminJobListView(AgariPermissionMixin, APIView):
    """``GET /admin/jobs`` — newest first, unpaged like the legacy query."""

    agari_permission = "system_admin_access"

    def get(self, request: Request) -> Response:
        try:
            results = _task_results().objects.all().order_by("-enqueued_at")
            limit = request.GET.get("limit")
            if limit:
                try:
                    results = results[: int(limit)]
                except ValueError:
                    return Response(
                        {"error": "limit must be an integer"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            jobs: list[dict[str, Any]] = [job_summary(result) for result in results]
            status_filter = request.GET.get("status")
            if status_filter:
                jobs = [job for job in jobs if job["status"] == status_filter]
            return Response({"jobs": jobs, "total": len(jobs)})
        except Exception as exc:
            logger.exception("Error retrieving jobs")
            return Response(
                {"error": f"Database error: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class AdminJobDetailView(AgariPermissionMixin, APIView):
    """``GET``/``DELETE``/``POST`` on ``/admin/jobs/<job_id>``.

    ``GET`` is the legacy endpoint. ``DELETE`` (drop a finished row) and ``POST``
    (re-enqueue) replace "wait for the worker to retry three times and then give
    up", which is the one behaviour that could not be reproduced: there is no
    hidden retry loop any more.
    """

    agari_permission = "system_admin_access"

    def _result(self, job_id: str):
        try:
            return _task_results().objects.filter(pk=job_id).first()
        except Exception:  # invalid UUID or missing table
            return None

    def _not_found(self, job_id: str) -> Response:
        return Response(
            {"error": f"Job with id {job_id} not found"}, status=status.HTTP_404_NOT_FOUND
        )

    def get(self, request: Request, job_id: str) -> Response:
        try:
            result = self._result(job_id)
            if result is None:
                return self._not_found(job_id)
            return Response(job_detail(result))
        except Exception as exc:
            logger.exception("Error retrieving job %s", job_id)
            return Response(
                {"error": f"Database error: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def post(self, request: Request, job_id: str) -> Response:
        """Re-enqueue a failed or finished job with the same arguments."""
        result = self._result(job_id)
        if result is None:
            return self._not_found(job_id)
        try:
            new_task = requeue(result)
        except Exception as exc:
            logger.exception("Could not re-enqueue job %s", job_id)
            return Response(
                {"error": f"Could not re-enqueue job: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        return Response(
            {
                "message": "Job re-enqueued",
                "previous_job_id": str(job_id),
                "job_id": str(getattr(new_task, "id", "")),
                "status": "pending",
            },
            status=status.HTTP_202_ACCEPTED,
        )

    def delete(self, request: Request, job_id: str) -> Response:
        result = self._result(job_id)
        if result is None:
            return self._not_found(job_id)
        if status_to_legacy(result.status) == "in_progress":
            return Response(
                {"error": "Cannot delete a job that is still running"},
                status=status.HTTP_409_CONFLICT,
            )
        result.delete()
        return Response({"message": f"Job {job_id} deleted successfully", "job_id": str(job_id)})

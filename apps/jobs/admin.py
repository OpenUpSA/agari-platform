"""Unfold admin for the task queue.

``django-tasks`` ships its own admin, which we replace with an Unfold-aware one
that speaks the legacy job vocabulary (``pending``/``in_progress``/``done``/
``failed``) and can re-enqueue a job. A queue you cannot see is a queue you
cannot operate: this page is the replacement for inspecting the legacy ``jobs``
table by hand in psql.

Registration happens in :meth:`apps.jobs.apps.JobsConfig.ready` because
``django_tasks_db`` registers its own admin during autodiscovery, which runs
before our app configs are ready — see :func:`register_task_admin`.
"""

from __future__ import annotations

from django.contrib import admin, messages
from django.utils.html import format_html
from django_tasks_db.admin import DBTaskResultAdmin as UpstreamDBTaskResultAdmin
from django_tasks_db.models import DBTaskResult
from unfold.admin import ModelAdmin
from unfold.decorators import action, display

from .compat import job_payload, requeue, status_to_legacy


class DBTaskResultAdmin(UpstreamDBTaskResultAdmin, ModelAdmin):
    """Read-only view of the queue, with re-enqueue and cleanup actions.

    Upstream's admin already turns every model field read-only; only the display
    and the actions differ here.
    """

    list_display = ("short_id", "task_name", "queue_name", "job_status", "enqueued_at", "duration")
    list_filter = ("status", "queue_name", "backend_name")
    search_fields = ("id", "task_path")
    ordering = ("-enqueued_at",)
    actions = ("requeue_jobs", "delete_finished_jobs")

    def get_readonly_fields(self, request, obj=None):
        return [
            *super().get_readonly_fields(request, obj),
            "args_kwargs_pretty",
            "traceback_pre",
        ]

    def get_fields(self, request, obj=None):
        return list(self.get_readonly_fields(request, obj))

    @display(description="Job")
    def short_id(self, obj):
        return str(obj.pk)

    @display(description="Task")
    def task_name(self, obj):
        return job_payload(obj)["job_type"]

    @display(description="Status", ordering="status")
    def job_status(self, obj):
        return status_to_legacy(obj.status)

    @display(description="Duration")
    def duration(self, obj):
        if not (obj.started_at and obj.finished_at):
            return "—"
        return f"{(obj.finished_at - obj.started_at).total_seconds():.1f}s"

    @display(description="Arguments")
    def args_kwargs_pretty(self, obj):
        return format_html("<pre>{}</pre>", job_payload(obj))

    @display(description="Traceback")
    def traceback_pre(self, obj):
        if not obj.traceback:
            return "—"
        return format_html("<pre>{}</pre>", obj.traceback)

    @action(description="Re-enqueue selected jobs")
    def requeue_jobs(self, request, queryset):
        requeued = 0
        for result in queryset:
            try:
                requeue(result)
            except Exception as exc:  # noqa: BLE001 - surfaced to the operator
                self.message_user(
                    request, f"Could not re-enqueue {result.pk}: {exc}", messages.ERROR
                )
            else:
                requeued += 1
        if requeued:
            self.message_user(request, f"{requeued} job(s) re-enqueued", messages.SUCCESS)

    @action(description="Delete finished jobs")
    def delete_finished_jobs(self, request, queryset):
        deleted, _ = queryset.exclude(status="RUNNING").delete()
        self.message_user(request, f"{deleted} job row(s) deleted", messages.SUCCESS)


def register_task_admin() -> None:
    """Replace the ``django_tasks_db`` registration with the Unfold one."""
    try:
        admin.site.unregister(DBTaskResult)
    except admin.sites.NotRegistered:  # pragma: no cover - defensive
        pass
    admin.site.register(DBTaskResult, DBTaskResultAdmin)

"""URL patterns for submissions and downloads.

The paths keep both legacy spellings — ``submissions2`` for the list/detail and
file routes, plain ``submissions`` for the isolate/upload/validate/publish
routes. The Flask app was inconsistent about this and the client followed it, so
both must resolve.

``project_urlpatterns`` is mounted under ``/projects/`` (after ``apps.projects``,
which owns the project CRUD routes) and ``download_urlpatterns`` under
``/download/``. Both are plain lists: ``config.urls`` includes the lists directly
rather than using ``include("apps.submissions.urls")``, so no ``urlpatterns``
symbol is needed here — but one is provided for standalone inclusion in tests.
"""

from __future__ import annotations

from django.urls import path

from . import views

app_name = "submissions"

project_urlpatterns = [
    path(
        "<uuid:project_id>/submissions2",
        views.ProjectSubmissionListView.as_view(),
        name="submission-list",
    ),
    path(
        "<uuid:project_id>/submissions2/<uuid:submission_id>",
        views.ProjectSubmissionDetailView.as_view(),
        name="submission-detail",
    ),
    path(
        "<uuid:project_id>/submissions/<uuid:submission_id>/isolates",
        views.ProjectSubmissionIsolateListView.as_view(),
        name="isolate-list",
    ),
    path(
        "<uuid:project_id>/submissions/<uuid:submission_id>/isolates/<uuid:isolate_id>",
        views.ProjectSubmissionIsolateDetailView.as_view(),
        name="isolate-detail",
    ),
    path(
        "<uuid:project_id>/submissions/<uuid:submission_id>/upload2",
        views.ProjectSubmissionUploadView.as_view(),
        name="file-upload",
    ),
    path(
        "<uuid:project_id>/submissions/<uuid:submission_id>/files2/<uuid:file_id>",
        views.ProjectSubmissionFileView.as_view(),
        name="file-detail",
    ),
    path(
        "<uuid:project_id>/submissions/<uuid:submission_id>/overwrite",
        views.ProjectSubmissionOverwriteView.as_view(),
        name="submission-overwrite",
    ),
    path(
        "<uuid:project_id>/submissions/<uuid:submission_id>/validate2",
        views.ProjectSubmissionValidateView.as_view(),
        name="submission-validate",
    ),
    path(
        "<uuid:project_id>/submissions/<uuid:submission_id>/publish2",
        views.ProjectSubmissionPublishView.as_view(),
        name="submission-publish",
    ),
    path(
        "<uuid:project_id>/submissions/<uuid:submission_id>/unpublish2",
        views.ProjectSubmissionUnpublishView.as_view(),
        name="submission-unpublish",
    ),
]

download_urlpatterns = [
    path("isolates", views.DownloadIsolatesView.as_view(), name="download-isolates"),
    path("query", views.DownloadQueryView.as_view(), name="download-query"),
]

urlpatterns = [*project_urlpatterns, *download_urlpatterns]

"""URL patterns for submissions and downloads.

Every submission route lives under ``/projects/<project_id>/submissions``:

* ``submissions``                              list, create
* ``submissions/<sid>``                        retrieve, rename, delete
* ``submissions/<sid>/isolates[/<iid>]``       isolates
* ``submissions/<sid>/files[/<fid>]``          upload (POST), delete a file
* ``submissions/<sid>/overwrite``
* ``submissions/<sid>/validate``               start (POST) or read (GET)
* ``submissions/<sid>/publish`` and ``/unpublish``

The legacy Flask API spelled several of these with a ``2`` (``submissions2``,
``upload2``, ``files2``, ``validate2``, ``publish2``, ``unpublish2``).
``legacy_project_urlpatterns`` keeps those spellings resolving to the same views
for one release, so a browser still holding the previous build of the SPA keeps
working during a rollout. Nothing in the system calls them any more; remove
them in the following release.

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

_S = "<uuid:project_id>/submissions"
_ONE = _S + "/<uuid:submission_id>"

project_urlpatterns = [
    path(_S, views.ProjectSubmissionListView.as_view(), name="submission-list"),
    path(_ONE, views.ProjectSubmissionDetailView.as_view(), name="submission-detail"),
    path(_ONE + "/isolates", views.ProjectSubmissionIsolateListView.as_view(), name="isolate-list"),
    path(
        _ONE + "/isolates/<uuid:isolate_id>",
        views.ProjectSubmissionIsolateDetailView.as_view(),
        name="isolate-detail",
    ),
    path(_ONE + "/files", views.ProjectSubmissionUploadView.as_view(), name="file-upload"),
    path(
        _ONE + "/files/<uuid:file_id>",
        views.ProjectSubmissionFileView.as_view(),
        name="file-detail",
    ),
    path(
        _ONE + "/overwrite",
        views.ProjectSubmissionOverwriteView.as_view(),
        name="submission-overwrite",
    ),
    path(
        _ONE + "/validate",
        views.ProjectSubmissionValidateView.as_view(),
        name="submission-validate",
    ),
    path(
        _ONE + "/publish", views.ProjectSubmissionPublishView.as_view(), name="submission-publish"
    ),
    path(
        _ONE + "/unpublish",
        views.ProjectSubmissionUnpublishView.as_view(),
        name="submission-unpublish",
    ),
]

#: Old spellings, same views. Remove in the release after the SPA stops calling them.
legacy_project_urlpatterns = [
    path(
        "<uuid:project_id>/submissions2",
        views.ProjectSubmissionListView.as_view(),
        name="legacy-submission-list",
    ),
    path(
        "<uuid:project_id>/submissions2/<uuid:submission_id>",
        views.ProjectSubmissionDetailView.as_view(),
        name="legacy-submission-detail",
    ),
    path(_ONE + "/upload2", views.ProjectSubmissionUploadView.as_view(), name="legacy-file-upload"),
    path(
        _ONE + "/files2/<uuid:file_id>",
        views.ProjectSubmissionFileView.as_view(),
        name="legacy-file-detail",
    ),
    path(
        _ONE + "/validate2",
        views.ProjectSubmissionValidateView.as_view(),
        name="legacy-submission-validate",
    ),
    path(
        _ONE + "/publish2",
        views.ProjectSubmissionPublishView.as_view(),
        name="legacy-submission-publish",
    ),
    path(
        _ONE + "/unpublish2",
        views.ProjectSubmissionUnpublishView.as_view(),
        name="legacy-submission-unpublish",
    ),
]

download_urlpatterns = [
    path("isolates", views.DownloadIsolatesView.as_view(), name="download-isolates"),
    path("query", views.DownloadQueryView.as_view(), name="download-query"),
]

urlpatterns = [*project_urlpatterns, *legacy_project_urlpatterns, *download_urlpatterns]

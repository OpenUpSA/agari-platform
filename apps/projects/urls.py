"""Project routes.

Mounted at ``/projects/`` to match the legacy API surface:

* ``/``                                     list (public), create
* ``/<project_id>``                         retrieve (public), update, delete
* ``/<project_id>/restore``                 restore a soft-deleted project
* ``/<project_id>/users``                   list, add/update
* ``/<project_id>/users/<user_id>``         remove
* ``/<project_id>/members/<user_id>``       retrieve (additive)
* ``/<project_id>/submissions2...``         see ``apps.submissions.urls``
* ``/<project_id>/files2/<file_id>``        see ``apps.submissions.urls``

The submission routes live in ``apps.submissions.urls`` and are included from
``config/urls.py`` under the same ``/projects/`` prefix, exactly as the legacy
``project_ns`` blueprint registered them.
"""

from __future__ import annotations

from django.urls import path

from .views import (
    ProjectDetailView,
    ProjectListCreateView,
    ProjectMemberDetailView,
    ProjectRestoreView,
    ProjectUserDetailView,
    ProjectUsersView,
)

urlpatterns = [
    path("", ProjectListCreateView.as_view(), name="project-list"),
    path("<uuid:project_id>", ProjectDetailView.as_view(), name="project-detail"),
    path(
        "<uuid:project_id>/restore",
        ProjectRestoreView.as_view(),
        name="project-restore",
    ),
    path("<uuid:project_id>/users", ProjectUsersView.as_view(), name="project-users"),
    path(
        "<uuid:project_id>/users/<uuid:user_id>",
        ProjectUserDetailView.as_view(),
        name="project-user-detail",
    ),
    path(
        "<uuid:project_id>/members/<uuid:user_id>",
        ProjectMemberDetailView.as_view(),
        name="project-member-detail",
    ),
]

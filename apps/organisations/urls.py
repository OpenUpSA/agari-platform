"""Organisation routes.

Mounted at ``/organisations/`` to match the legacy API surface:

* ``/``                                  list, create
* ``/<org_id>``                          retrieve (public), update, delete
* ``/<org_id>/members``                  list, add
* ``/<org_id>/members/<user_id>``        retrieve (additive)
* ``/members``                           remove a member by ``user_id``
* ``/<org_id>/owner``                    transfer ownership
"""

from __future__ import annotations

from django.urls import path

from .views import (
    OrganisationDetailView,
    OrganisationListCreateView,
    OrganisationMemberListView,
    OrganisationMemberRemovalView,
    OrganisationMemberView,
    OrganisationOwnerView,
)

urlpatterns = [
    path("", OrganisationListCreateView.as_view(), name="organisation-list"),
    path("members", OrganisationMemberRemovalView.as_view(), name="organisation-member-remove"),
    path("<uuid:org_id>", OrganisationDetailView.as_view(), name="organisation-detail"),
    path(
        "<uuid:org_id>/members",
        OrganisationMemberView.as_view(),
        name="organisation-members",
    ),
    path(
        "<uuid:org_id>/members/<uuid:user_id>",
        OrganisationMemberListView.as_view(),
        name="organisation-member-detail",
    ),
    path("<uuid:org_id>/owner", OrganisationOwnerView.as_view(), name="organisation-owner"),
]

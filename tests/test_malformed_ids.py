"""A malformed id in a body or query string is a 4xx, never a 500.

Django raises when a non-UUID reaches a UUID column; these all used to
answer ``Internal server error``.
"""

from __future__ import annotations

import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

pytestmark = pytest.mark.django_db


@pytest.fixture
def client_(api, authenticate, system_admin):
    api.raise_request_exception = False
    authenticate(system_admin)
    return api


def test_project_ids(client_, project):
    assert client_.get("/projects/", {"organisation_id": "abc"}).status_code == 400
    assert (
        client_.put(f"/projects/{project.pk}", {"pathogen_id": "abc"}, format="json").status_code
        == 400
    )
    response = client_.post(
        f"/projects/{project.pk}/users",
        {"user_id": "abc", "role": "project-viewer", "redirect_uri": "https://x"},
        format="json",
    )
    assert response.status_code == 404


def test_organisation_member_removal(client_, organisation):
    response = client_.delete(
        "/organisations/members", {"user_id": "abc", "organisation_id": "abc"}, format="json"
    )

    assert response.status_code == 404


def test_schema_ids(client_, pathogen):
    assert client_.get("/schemas/", {"pathogen_id": "abc"}).json() == []
    response = client_.post(
        "/schemas/",
        {
            "metadata": json.dumps({"name": "s", "pathogen_id": "abc"}),
            "file": SimpleUploadedFile("s.json", b"{}", content_type="application/json"),
        },
        format="multipart",
    )
    assert response.status_code == 404


def test_permission_check_resource_id(client_):
    response = client_.post(
        "/info/permissions/check",
        {"permission": "view_projects", "resource_type": "project", "resource_id": "abc"},
        format="json",
    )

    assert response.status_code == 200

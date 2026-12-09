"""Pathogen and schema endpoints: validation, missing rows, deleted names."""

from __future__ import annotations

import json
import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.organisations.models import Organisation
from apps.pathogens.models import Pathogen

pytestmark = pytest.mark.django_db

MISSING = uuid.uuid4()


@pytest.fixture
def admin_api(api, authenticate, system_admin):
    authenticate(system_admin)
    return api


def test_a_deleted_pathogens_name_is_still_taken(admin_api):
    ghost = Pathogen.objects.create(name="Ghost", scientific_name="G. host")
    ghost.delete()

    response = admin_api.post(
        "/pathogens/", {"name": "Ghost", "scientific_name": "x"}, format="json"
    )

    assert response.status_code == 409
    assert response.json()["error"] == 'Pathogen with name "Ghost" already exists'


def test_a_deleted_organisations_name_is_still_taken(admin_api, organisation):
    ghost = Organisation.objects.create(name="Ghost org", abbreviation="GO")
    ghost.delete()

    response = admin_api.put(
        f"/organisations/{organisation.pk}", {"name": "Ghost org"}, format="json"
    )

    assert response.status_code == 409


@pytest.mark.parametrize(
    ("method", "path", "body", "code"),
    [
        ("post", "/pathogens/", {}, 400),
        ("post", "/pathogens/", {"name": "New"}, 400),
        ("get", "/pathogens/{missing}", None, 404),
        ("put", "/pathogens/{pathogen}", {}, 400),
        ("put", "/pathogens/{missing}", {"description": "x"}, 404),
        ("put", "/pathogens/{pathogen}", {"name": ""}, 400),
        ("delete", "/pathogens/{missing}?hard=true", None, 404),
        ("delete", "/pathogens/{missing}", None, 404),
        ("post", "/pathogens/{missing}/restore", None, 404),
        ("get", "/schemas/{missing}", None, 404),
    ],
)
def test_pathogen_requests_are_validated(admin_api, pathogen, method, path, body, code):
    url = path.format(missing=MISSING, pathogen=pathogen.pk)

    call = getattr(admin_api, method)
    response = call(url, body, format="json") if body is not None else call(url)

    assert response.status_code == code, response.json()


def test_a_pathogen_without_schemas_can_be_hard_deleted(admin_api):
    bare = Pathogen.objects.create(name="Bare", scientific_name="B. are")

    response = admin_api.delete(f"/pathogens/{bare.pk}?hard=true")

    assert response.json()["delete_type"] == "hard"
    assert not Pathogen.all_objects.filter(pk=bare.pk).exists()


def _upload(api, metadata, content: bytes = b"{}"):
    return api.post(
        "/schemas/",
        {
            "metadata": metadata,
            "file": SimpleUploadedFile("s.json", content, content_type="application/json"),
        },
        format="multipart",
    )


@pytest.mark.parametrize(
    ("metadata", "content", "message"),
    [
        ("{not json", b"{}", "Value must be valid JSON"),
        ("[1, 2]", b"{}", "metadata must be a JSON object"),
        (json.dumps({"pathogen_id": "x"}), b"{}", "Schema name is required"),
        (json.dumps({"name": "s"}), b"{}", "Pathogen ID is required"),
        (json.dumps({"name": "s", "pathogen_id": "x"}), b"\xff\xfe", "Invalid file encoding"),
        (json.dumps({"name": "s", "pathogen_id": "x"}), b"{oops", "Invalid JSON in uploaded file"),
        (json.dumps({"name": "s", "pathogen_id": "x"}), b"[]", "must contain a JSON object"),
    ],
)
def test_schema_uploads_are_validated(admin_api, metadata, content, message):
    response = _upload(admin_api, metadata, content)

    assert response.status_code == 400
    assert message in response.json()["error"]


def test_renaming_a_pathogen_to_a_taken_name_is_a_conflict(admin_api, pathogen):
    Pathogen.objects.create(name="Taken", scientific_name="T. aken")

    response = admin_api.put(f"/pathogens/{pathogen.pk}", {"name": "Taken"}, format="json")

    assert response.status_code == 409


def test_loading_pathogens_quietly_creates_then_corrects_schemas(tmp_path):
    from apps.pathogens.system_seed import PATHOGENS, load_pathogens

    def write(title):
        for stem in PATHOGENS:
            (tmp_path / f"{stem}.json").write_text(json.dumps({"type": "object", "title": title}))

    write("first")
    load_pathogens(tmp_path, description="seed")  # no ``out``: silent
    write("second")
    load_pathogens(tmp_path, description="seed")

    loaded = load_pathogens(tmp_path, description="seed")
    assert loaded["cholera"].schema.schema["title"] == "second"

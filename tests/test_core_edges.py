"""Branches of ``apps.core`` and ``apps.activity`` the API tests do not reach."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command
from django.db import OperationalError
from django.test import RequestFactory
from rest_framework.generics import GenericAPIView
from rest_framework.serializers import Serializer

from apps.activity.models import ActivityLog
from apps.activity.serializers import ActivityLogSerializer
from apps.core.forms import CustomRoleForm
from apps.core.models import RoleDefinition
from apps.core.schema import AgariAutoSchema, BodySerializer
from apps.core.views import server_error


# ---------------------------------------------------------------------------
# health, errors and URL compatibility
# ---------------------------------------------------------------------------
def test_the_database_probe_reports_an_outage(api, db):
    with patch("apps.core.views.connections") as connections:
        connections.__getitem__.return_value.cursor.side_effect = OperationalError("down")
        response = api.get("/info/health/db")

    assert response.status_code == 503
    assert response.json()["status"] == "unhealthy"


def test_a_500_carries_the_request_id():
    request = RequestFactory().get("/")
    request.request_id = "req-123"

    response = server_error(request)

    assert response.status_code == 500
    assert json.loads(response.content) == {
        "error": "Internal server error",
        "request_id": "req-123",
    }


def test_a_post_without_the_trailing_slash_reaches_the_view(api, authenticate, system_admin):
    authenticate(system_admin)

    response = api.post("/users", {"email": "slashless@example.org", "redirect_uri": "x"})

    assert response.status_code != 404


def test_the_docs_can_be_made_public(api, db, settings):
    settings.AGARI_PUBLIC_DOCS = True

    assert api.get("/docs/").status_code == 200


def test_the_docs_are_private_by_default(api, db):
    assert api.get("/docs/").status_code == 401


# ---------------------------------------------------------------------------
# OpenAPI schema
# ---------------------------------------------------------------------------
class _Named(Serializer):
    pass


class _GenericView(GenericAPIView):
    serializer_class = _Named


def test_a_generic_view_keeps_its_own_serializer():
    schema = AgariAutoSchema()
    schema.view = _GenericView()
    schema.view.request = None
    schema.view.format_kwarg = None

    assert isinstance(schema._get_serializer(), _Named)


def test_a_plain_view_gets_the_placeholder_body():
    schema = AgariAutoSchema()
    schema.view = object()

    assert isinstance(schema._get_serializer(), BodySerializer)


# ---------------------------------------------------------------------------
# activity entries
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("log_entry", "entry"),
    [
        ("", None),
        ("not json", None),
        ('["a"]', {"value": ["a"]}),
        ('{"a": 1}', {"a": 1}),
    ],
)
def test_an_activity_entry_is_always_an_object_or_null(log_entry, entry):
    row = ActivityLog(log_type="t", log_entry=log_entry)

    assert ActivityLogSerializer().get_entry(row) == entry


# ---------------------------------------------------------------------------
# role form, outside the admin
# ---------------------------------------------------------------------------
def test_the_role_form_saves_a_global_custom_role(db):
    form = CustomRoleForm(data={"key": "data-steward", "name": "Data steward", "description": ""})

    assert form.is_valid(), form.errors
    role = form.save()

    assert RoleDefinition.objects.get(pk=role.pk).scope == "global"
    assert role.is_system is False


# ---------------------------------------------------------------------------
# seeding
# ---------------------------------------------------------------------------
def test_seeding_refuses_an_empty_schemas_dir(db):
    with pytest.raises(CommandError, match="No --schemas-dir"):
        call_command("seed_dev_data", schemas_dir="", force=True)

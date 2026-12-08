"""The guard rails themselves: system checks, the permission class and the
error envelope, exercised with synthetic views and exceptions."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from django.urls import include, path
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from apps.core import checks
from apps.core.drf import AgariPermissionMixin
from apps.core.exceptions import agari_exception_handler


# ---------------------------------------------------------------------------
# System checks
# ---------------------------------------------------------------------------
def _ids(issues) -> list[str]:
    return sorted(issue.id for issue in issues)


def test_the_registry_checks_pass_as_shipped():
    assert [i for i in checks.check_permission_registry(None) if i.level >= 40] == []
    assert checks.check_scope_derivation(None) == []
    assert checks.check_view_access_declarations(None) == []


def test_the_registry_check_reports_each_problem(monkeypatch):
    registry = {
        name: ("role",) for name in checks.CONTRACT_PERMISSION_NAMES if name != "create_user"
    }
    registry["extra_permission"] = ("role",)
    registry["bad name"] = ("role", "role")
    monkeypatch.setattr(checks, "PERMISSIONS", registry)

    assert _ids(checks.check_permission_registry(None)) == [
        "core.E001",
        "core.E002",
        "core.W001",
        "core.W002",
    ]


def test_the_scope_check_reports_an_underivable_permission(monkeypatch):
    monkeypatch.setattr(checks, "PERMISSIONS", {"mystery": ()})
    monkeypatch.setattr(checks, "scope_for", lambda name: None)

    assert _ids(checks.check_scope_derivation(None)) == ["core.E003"]


class _Public(AgariPermissionMixin, APIView):
    public = True


class _PerMethod(AgariPermissionMixin, APIView):
    agari_permissions = {"GET": "view_projects"}


class _PerMethodUnknown(AgariPermissionMixin, APIView):
    agari_permissions = {"GET": "no_such_permission"}


class _EmptyPerMethod(AgariPermissionMixin, APIView):
    agari_permissions: dict = {}


class _Single(AgariPermissionMixin, APIView):
    agari_permission = "view_projects"


class _SingleUnknown(AgariPermissionMixin, APIView):
    agari_permission = "no_such_permission"


class _Undeclared(AgariPermissionMixin, APIView):
    pass


def _plain_view(request):  # not an APIView: ignored
    return None


def test_the_view_check_reports_undeclared_and_unknown_permissions(monkeypatch):
    nested = [path("single", _Single.as_view()), path("again", _Public.as_view())]
    patterns = [
        path("public", _Public.as_view()),
        path("public-twice", _Public.as_view()),
        path("per-method", _PerMethod.as_view()),
        path("per-method-unknown", _PerMethodUnknown.as_view()),
        path("empty", _EmptyPerMethod.as_view()),
        path("single-unknown", _SingleUnknown.as_view()),
        path("undeclared", _Undeclared.as_view()),
        path("plain", _plain_view),
        path("nested/", include(nested)),
    ]

    class Resolver:
        url_patterns = patterns

    monkeypatch.setattr("django.urls.get_resolver", lambda: Resolver())

    issues = checks.check_view_access_declarations(None)

    assert {(issue.id, issue.msg.split(" ")[0]) for issue in issues} == {
        ("core.E005", "_PerMethodUnknown"),
        ("core.E004", "_EmptyPerMethod"),
        ("core.E005", "_SingleUnknown"),
        ("core.E004", "_Undeclared"),
    }


# ---------------------------------------------------------------------------
# AgariPermission
# ---------------------------------------------------------------------------
class _Ok(AgariPermissionMixin, APIView):
    def get(self, request):
        from rest_framework.response import Response

        return Response({"ok": True})


@pytest.mark.django_db
def test_an_undeclared_view_fails_closed_with_a_500():
    view = type("Bare", (_Ok,), {}).as_view()

    response = view(APIRequestFactory().get("/bare"))

    assert response.status_code == 500
    assert response.data == {
        "error": "Bare declares no agari_permission, authentication_required or public attribute"
    }


@pytest.mark.django_db
def test_an_unknown_permission_is_denied():
    view = type("Unknown", (_Ok,), {"agari_permission": "no_such_permission"}).as_view()

    response = view(APIRequestFactory().get("/unknown"))

    assert response.status_code == 403
    assert response.data["details"] == {
        "permission_checked": "no_such_permission",
        "reason": "Unknown permission",
    }


# ---------------------------------------------------------------------------
# The error envelope
# ---------------------------------------------------------------------------
def _handle(exc):
    return agari_exception_handler(exc, {})


def test_django_exceptions_become_drf_ones():
    assert _handle(Http404()).status_code == 404
    assert _handle(DjangoPermissionDenied()).status_code == 403


@pytest.mark.parametrize(
    ("detail", "body"),
    [
        ({"name": ["Required"]}, {"error": "Validation failed", "errors": {"name": ["Required"]}}),
        (["first", "second"], {"error": "first; second", "errors": ["first", "second"]}),
        (
            {"error": "Bad row", "details": {"row": 3}},
            {"error": "Bad row", "errors": {"row": "3"}},
        ),
        ({"error": "Bad row"}, {"error": "Bad row"}),
    ],
)
def test_validation_errors_keep_their_messages(detail, body):
    response = _handle(ValidationError(detail))

    assert response.status_code == 400
    assert response.data == body


def test_a_detail_with_extra_keys_keeps_them_as_details():
    response = _handle(NotFound({"detail": "Gone fishing", "where": "lake"}))

    assert response.data == {"error": "Gone fishing", "details": {"where": "lake"}}


def test_an_unhandled_exception_carries_the_request_id(monkeypatch):
    monkeypatch.setattr("apps.core.exceptions.get_current_request_id", lambda: "trace-1")

    response = _handle(RuntimeError("secret detail"))

    assert response.status_code == 500
    assert response.data == {"error": "Internal server error", "request_id": "trace-1"}


def test_an_unhandled_exception_outside_a_request_has_no_request_id(monkeypatch):
    monkeypatch.setattr("apps.core.exceptions.get_current_request_id", lambda: "")

    assert _handle(RuntimeError("boom")).data == {"error": "Internal server error"}

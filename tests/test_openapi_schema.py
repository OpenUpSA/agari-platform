"""The OpenAPI document must describe the whole API surface.

The Flask service published Swagger for every route. ``drf-spectacular``
silently drops views that do not expose a serializer, so this module pins both
the coverage (every frozen legacy path is documented) and a clean generation run
(no warnings, no duplicated operation ids).
"""

from __future__ import annotations

import logging
import re
from typing import Any

import pytest
from drf_spectacular.generators import SchemaGenerator

from tests.test_url_contract import ADDITIVE_PATHS, FROZEN_PATHS, _concrete

#: Paths that exist but are not REST endpoints: the documentation views serve
#: the schema itself, and ``admin/search/`` and ``admin/sign-in`` (an HTML
#: page, the admin's email-link sign-in) belong to the Django admin.
UNDOCUMENTED_PATHS = {"api/schema/", "docs/", "redoc/", "admin/search/", "admin/sign-in"}

#: drf-spectacular renders a URL converter (``<uuid:project_id>``) like this.
#: The group keeps the template in ``re.split`` output.
PATH_TEMPLATE_RE = re.compile(r"(\{[^{}]+\})")


@pytest.fixture(scope="module")
def schema() -> dict[str, Any]:
    """The generated OpenAPI document, as served by ``GET /api/schema/``."""
    return SchemaGenerator(patterns=None).get_schema(request=None, public=True)


def _path_regex(template: str) -> re.Pattern[str]:
    """``/projects/{project_id}`` -> matches ``/projects/<anything>``."""
    pattern = "".join(
        "[^/]+" if PATH_TEMPLATE_RE.fullmatch(part) else re.escape(part)
        for part in PATH_TEMPLATE_RE.split(template)
    )
    return re.compile(pattern)


def test_generation_is_warning_free():
    """Warnings mean routes or components silently went missing."""
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logger = logging.getLogger("drf_spectacular")
    handler = _Collect()
    logger.addHandler(handler)
    try:
        SchemaGenerator(patterns=None).get_schema(request=None, public=True)
    finally:
        logger.removeHandler(handler)

    assert [record.getMessage() for record in records] == []


def test_every_path_is_documented(schema):
    patterns = [_path_regex(path) for path in schema["paths"]]
    missing = []
    for path in sorted((FROZEN_PATHS | ADDITIVE_PATHS) - UNDOCUMENTED_PATHS):
        url = _concrete(path)
        if not any(pattern.fullmatch(url) for pattern in patterns):
            missing.append(f"{path} ({url})")
    assert not missing, "endpoints missing from the OpenAPI document:\n" + "\n".join(missing)


def test_operation_ids_are_unique(schema):
    operation_ids = [
        operation["operationId"]
        for methods in schema["paths"].values()
        for operation in methods.values()
    ]
    duplicates = {op for op in operation_ids if operation_ids.count(op) > 1}
    assert not duplicates, f"duplicated operation ids: {sorted(duplicates)}"


def test_jwt_security_scheme_is_declared(schema):
    scheme = schema["components"]["securitySchemes"]["jwtAuth"]
    assert scheme["type"] == "http"
    assert scheme["scheme"] == "bearer"

    guarded = schema["paths"]["/users/"]["get"]
    assert {"jwtAuth": []} in guarded["security"]


def test_wildcard_fallback_is_not_documented(schema):
    """``/protocol/openid-connect/<anything>`` is a 404 responder, not an endpoint."""
    assert [path for path in schema["paths"] if path.endswith("/.")] == []


def test_documentation_endpoints_are_served(api, user_factory, authenticate):
    authenticate(user_factory())
    for path in ("/api/schema/", "/docs/", "/redoc/"):
        response = api.get(path)
        assert response.status_code == 200, path

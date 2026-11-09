"""The legacy pagination envelope, pinned.

``agari-folio`` used ``limit = min(int(request.args["limit"] or 20), 100)`` and
``page`` defaulting to ``1``, returned
``{"<collection>": [...], "pagination": {...}, "filters": {...}}`` and answered an
out-of-range page with an **empty list**, not a ``404``. The React client reads
those keys, so they are part of the frozen contract.
"""

from __future__ import annotations

import pytest

from apps.core.pagination import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    PaginationInfo,
    paginate_queryset,
    parse_pagination_params,
)

pytestmark = pytest.mark.django_db


class _Request:
    """Minimal stand-in for ``HttpRequest`` (only ``GET`` is used)."""

    def __init__(self, **params: str) -> None:
        self.GET = params


def test_defaults_match_the_legacy_formula():
    page, limit, offset = parse_pagination_params(_Request())
    assert (page, limit, offset) == (1, DEFAULT_LIMIT, 0)


def test_limit_is_clamped_not_rejected():
    page, limit, offset = parse_pagination_params(_Request(page="3", limit="500"))
    assert (page, limit, offset) == (3, MAX_LIMIT, 2 * MAX_LIMIT)


@pytest.mark.parametrize(
    "params",
    [{"page": "abc"}, {"limit": "abc"}, {"page": "0"}, {"limit": "0"}, {"page": "-1"}],
)
def test_invalid_params_use_the_legacy_error_message(params):
    from rest_framework.exceptions import ValidationError

    with pytest.raises(ValidationError) as exc:
        parse_pagination_params(_Request(**params))

    message = exc.value.detail
    assert "Invalid page or limit parameter" in str(message) or "must be positive" in str(message)


def test_pagination_info_maths():
    info = PaginationInfo(page=2, limit=20, total_count=45)
    assert info.as_dict() == {
        "page": 2,
        "limit": 20,
        "total_count": 45,
        "total_pages": 3,
        "has_next": True,
        "has_prev": True,
    }
    first = PaginationInfo(page=1, limit=20, total_count=20)
    assert (first.total_pages, first.has_next, first.has_prev) == (1, False, False)
    empty = PaginationInfo(page=1, limit=20, total_count=0)
    assert (empty.total_pages, empty.has_next, empty.has_prev) == (0, False, False)


def test_explicit_count_avoids_a_second_query():
    from apps.pathogens.models import Pathogen

    for index in range(3):
        Pathogen.objects.create(name=f"P{index}")

    items, info = paginate_queryset(Pathogen.objects.order_by("name"), page=1, limit=2, count=3)
    assert len(items) == 2
    assert info.total_count == 3


def test_out_of_range_page_is_an_empty_list(api):
    payload = api.get("/projects/", {"page": 99, "limit": 5}).json()
    assert payload["projects"] == []
    assert payload["pagination"]["page"] == 99
    assert payload["pagination"]["has_next"] is False


def test_listing_reports_the_envelope_keys(api, project):
    response = api.get("/projects/", {"limit": 100})
    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"projects", "pagination", "filters"}
    assert payload["filters"] == {"organisation_id": None, "pathogen_id": None, "search": None}


def test_listing_rejects_a_malformed_limit(api):
    response = api.get("/projects/", {"limit": "many"})
    assert response.status_code == 400
    assert response.json() == {"error": "Invalid page or limit parameter"}


def test_listing_rejects_a_non_positive_page(api):
    response = api.get("/projects/", {"page": 0})
    assert response.status_code == 400
    assert response.json() == {"error": "Page and limit must be positive integers"}

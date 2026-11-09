"""Pagination helpers producing the legacy envelope.

The Flask API returned::

    {
        "projects": [...],
        "pagination": {
            "page": 1, "limit": 20, "total_count": 42,
            "total_pages": 3, "has_next": True, "has_prev": False
        },
        "filters": {"organisation_id": None, "pathogen_id": None, "search": None}
    }

and ``limit = min(int(request.args["limit"] or 20), 100)`` with a ``page``
default of ``1``. ``PaginationInfo`` reproduces that, and
:func:`paginate_queryset` is a drop-in for the request plumbing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from django.core.paginator import EmptyPage, Paginator
from django.http import HttpRequest
from rest_framework.exceptions import ValidationError

DEFAULT_LIMIT = 20
MAX_LIMIT = 100

__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "PaginationInfo",
    "paginate_queryset",
    "parse_pagination_params",
]


@dataclass(frozen=True, slots=True)
class PaginationInfo:
    page: int
    limit: int
    total_count: int

    @property
    def total_pages(self) -> int:
        if self.limit <= 0:
            return 0
        return (self.total_count + self.limit - 1) // self.limit

    @property
    def has_next(self) -> bool:
        return self.page < self.total_pages

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    def as_dict(self) -> dict[str, int | bool]:
        return {
            "page": self.page,
            "limit": self.limit,
            "total_count": self.total_count,
            "total_pages": self.total_pages,
            "has_next": self.has_next,
            "has_prev": self.has_prev,
        }


def parse_pagination_params(
    request: HttpRequest, *, default_limit: int = DEFAULT_LIMIT, max_limit: int = MAX_LIMIT
) -> tuple[int, int, int]:
    """Return ``(page, limit, offset)`` or raise a 400 in the legacy format."""
    try:
        page = int(request.GET.get("page", 1))
        limit = min(int(request.GET.get("limit", default_limit)), max_limit)
    except (TypeError, ValueError) as exc:
        raise ValidationError({"error": "Invalid page or limit parameter"}) from exc

    if page < 1 or limit < 1:
        raise ValidationError({"error": "Page and limit must be positive integers"})

    return page, limit, (page - 1) * limit


def paginate_queryset(
    queryset: Any,
    page: int,
    limit: int,
    *,
    count: int | None = None,
) -> tuple[Sequence[Any], PaginationInfo]:
    """Slice ``queryset`` for ``page``/``limit`` and build the metadata block."""
    total_count = queryset.count() if count is None else count
    paginator = Paginator(queryset, limit)
    try:
        page_obj = paginator.page(page)
        items: Sequence[Any] = list(page_obj.object_list)
    except EmptyPage:
        # Legacy behaviour: an out-of-range page is an empty list, not a 404.
        items = []
    return items, PaginationInfo(page=page, limit=limit, total_count=total_count)

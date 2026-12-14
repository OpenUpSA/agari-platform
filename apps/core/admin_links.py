"""Small helpers that tie admin lists together.

Every isolate belongs to a submission, which belongs to a project (with its
pathogen and organisation) and was uploaded by a user. These helpers let one
admin list link into another already filtered, e.g. "this project's isolates",
and offer filters that only list the values actually in use.
"""

from __future__ import annotations

from urllib.parse import urlencode

from django.contrib import admin
from django.db.models import Count, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils.html import format_html
from unfold.contrib.filters.admin import RelatedDropdownFilter

__all__ = ["RelatedOnlyDropdownFilter", "UploaderFilter", "changelist_link", "count_subquery"]

#: Unfold leaves links in list cells unstyled; give these the theme's link colour.
LINK_CLASSES = "text-primary-600 underline dark:text-primary-500"


class RelatedOnlyDropdownFilter(RelatedDropdownFilter, admin.RelatedOnlyFieldListFilter):
    """A dropdown that lists only values present in the list (e.g. uploaders).

    The plain related dropdown offers every user or submission in the system;
    this one offers only those the listed rows actually point at.
    """


class UploaderFilter(RelatedOnlyDropdownFilter):
    """The submission's ``user`` field, labelled by what it means here."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.title = "uploader"


def changelist_link(model_label: str, text, **filters) -> str:
    """An HTML link to ``app.model``'s admin list, filtered by ``filters``.

    ``filters`` are the list's own query parameters, e.g.
    ``submission__project__id__exact=<id>``, so the filter shows as selected.
    """
    app_label, model_name = model_label.split(".")
    url = reverse(f"admin:{app_label}_{model_name}_changelist")
    return format_html(
        '<a class="{}" href="{}?{}">{}</a>', LINK_CLASSES, url, urlencode(filters), text
    )


def count_subquery(queryset, outer_field: str, group_field: str):
    """``COUNT(*)`` of ``queryset`` rows whose ``group_field`` is the outer row.

    A correlated subquery rather than a JOIN + GROUP BY: it is evaluated only for
    the rows on the page, so a project list does not aggregate every isolate in
    the database on each load.
    """
    counted = (
        queryset.filter(**{group_field: OuterRef(outer_field)})
        .order_by()
        .values(group_field)
        .annotate(n=Count("pk"))
        .values("n")
    )
    return Coalesce(Subquery(counted, output_field=IntegerField()), 0)

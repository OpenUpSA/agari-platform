"""Search endpoints.

``POST /search/`` is a deliberate pass-through: the client sends an Elasticsearch
query body and gets Elasticsearch's own JSON back, with one addition — an access
filter that is *appended* to whatever the client asked for, so a caller cannot
widen their own visibility. The legacy handler did the same, with
``keycloak_auth.get_user_projects()``; here it is
:func:`apps.core.rbac.accessible_project_ids`.

Everything else (``highlight``, ``sort``, ``from``, ``size``, ``aggs``) is the
caller's business and passes through untouched, once
:func:`validate_client_query` has refused the features that would read past the
filter (``global`` aggregations, scripts, suggesters, terms lookups, ...).
"""

from __future__ import annotations

import json
import logging
from typing import Any

from django.conf import settings
from django.db.models import Q
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.drf import AgariPermissionMixin
from apps.core.enums import IsolateStatus, SubmissionStatus
from apps.core.rbac import accessible_project_ids, draft_project_ids, own_draft_submission_ids
from apps.projects.models import Project
from apps.submissions.models import Isolate, Submission

from .backend import SearchUnavailable, get_backend
from .tasks import BULK_SIZE

logger = logging.getLogger(__name__)

#: Visibilities whose published data counts towards aggregations for everyone.
OPEN_VISIBILITIES = ["public", "semi-private"]
#: Visibilities whose published *records* anyone signed in may read.
ROW_VISIBILITIES = ["public"]

PUBLISHED = IsolateStatus.PUBLISHED.value

DEFAULT_BATCH_SIZE = 500
MAX_BATCH_SIZE = 2000


def _live(project_ids) -> list[str]:
    """``project_ids`` without the soft-deleted projects."""
    if not project_ids:
        return []
    return sorted(
        str(pk) for pk in Project.objects.filter(pk__in=project_ids).values_list("pk", flat=True)
    )


def published_submission_ids(user, *, rows: bool = True) -> list[str]:
    """Published submissions whose records (or, ``rows=False``, counts) ``user``
    may read, straight from the database.

    A submission of a live project qualifies when it is published and its
    project is one the caller may see (a member, or an organisation-wide role)
    or has an open visibility: public for records, public or semi-private for
    counts. Publishing is all-or-nothing per submission, so this is the whole
    published set.
    """
    project_ids = accessible_project_ids(user) if user is not None else []
    visibilities = ROW_VISIBILITIES if rows else OPEN_VISIBILITIES
    readable = Q(project__privacy__in=visibilities)
    if project_ids:
        readable |= Q(project_id__in=project_ids)
    return sorted(
        str(pk)
        for pk in Submission.objects.filter(
            readable, status=SubmissionStatus.PUBLISHED, project__deleted_at__isnull=True
        ).values_list("pk", flat=True)
    )


def access_filter(user, *, rows: bool = True) -> dict[str, Any]:
    """The filter appended to every search query.

    A document is admitted when either holds:

    * it belongs to a live project whose unpublished data the caller may see
      in full (its admins, and its organisation's owners and admins) — every
      status;
    * it belongs to an unpublished submission the caller created and may still
      upload to (a contributor's own draft);
    * it is **published** and belongs to a submission that
      :func:`published_submission_ids` admits — a project the caller may see,
      a public project, or, when the query returns no rows (``rows=False``:
      counts and charts only), a semi-private project. Semi-private records are
      for members; everyone else gets the aggregated view the dashboard shows
      (UAT RBAC-06).

    Every decision comes from the database: which submissions are published,
    which projects are public, which still exist. The document's own
    ``visibility`` field is not consulted, and its ``status`` only narrows
    further (an isolate left behind in an otherwise published submission). So
    unpublishing, a privacy change or a deletion takes effect on the next query
    even if the index has not caught up yet: a stale index fails closed.

    Fails closed for an anonymous caller: published documents of public
    projects only, exactly like a signed-in user with no project roles.
    """
    draft_ids = _live(draft_project_ids(user)) if user is not None else []
    own_drafts = own_draft_submission_ids(user) if user is not None else []
    if own_drafts:
        own_drafts = sorted(
            str(pk)
            for pk in Submission.objects.filter(
                pk__in=own_drafts, project__deleted_at__isnull=True
            ).values_list("pk", flat=True)
        )

    published = {
        "bool": {
            "filter": [
                {"term": {"status": PUBLISHED}},
                {"terms": {"submission_id": published_submission_ids(user, rows=rows)}},
            ]
        }
    }
    should: list[dict[str, Any]] = []
    if draft_ids:
        should.append({"terms": {"project_id": draft_ids}})
    if own_drafts:
        should.append({"terms": {"submission_id": own_drafts}})
    if not should:
        return published
    return {"bool": {"should": [*should, published], "minimum_should_match": 1}}


def _has_top_hits(aggs: Any) -> bool:
    if not isinstance(aggs, dict):
        return False
    for node in aggs.values():
        if not isinstance(node, dict):
            continue
        if "top_hits" in node:
            return True
        if _has_top_hits(node.get("aggs")) or _has_top_hits(node.get("aggregations")):
            return True
    return False


def returns_rows(body: dict[str, Any]) -> bool:
    """Whether ``body`` returns documents, not just aggregations.

    Elasticsearch returns ten hits when ``size`` is absent; ``top_hits`` returns
    documents from inside an aggregation.
    """
    try:
        size = int(body.get("size", 10))
    except (TypeError, ValueError):
        return True
    if size != 0:
        return True
    return _has_top_hits(body.get("aggs")) or _has_top_hits(body.get("aggregations"))


# ---------------------------------------------------------------------------
# What a client query may contain
# ---------------------------------------------------------------------------
#: The search endpoint is a pass-through, but the access filter only narrows
#: the ``query``. Elasticsearch features that look past the query (a ``global``
#: aggregation, ``min_doc_count: 0`` term buckets, suggesters, terms lookups,
#: scripts) would read around it, so the body is checked against what the SPA
#: actually sends and anything else is refused with a 400.
ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "query",
        "aggs",
        "aggregations",
        "size",
        "from",
        "sort",
        "_source",
        "track_total_hits",
        "highlight",
        "search_after",
        "post_filter",
        "collapse",
        "timeout",
        "track_scores",
        "min_score",
    }
)

#: Aggregation types that only ever see documents matched by the query.
ALLOWED_AGGREGATIONS = frozenset(
    {
        "terms",
        "multi_terms",
        "filter",
        "filters",
        "composite",
        "date_histogram",
        "histogram",
        "range",
        "date_range",
        "missing",
        "nested",
        "reverse_nested",
        "stats",
        "extended_stats",
        "min",
        "max",
        "avg",
        "sum",
        "value_count",
        "cardinality",
        "percentiles",
        "top_hits",
        "geohash_grid",
        "geotile_grid",
        "geo_bounds",
        "geo_centroid",
    }
)

_AGGREGATION_META_KEYS = frozenset({"aggs", "aggregations", "meta"})

#: Keys refused anywhere in the body: scripts, and queries that read documents
#: by id from any index (``more_like_this``, ``percolate``).
FORBIDDEN_KEYS = frozenset(
    {
        "script",
        "scripts",
        "_script",
        "script_fields",
        "script_score",
        "runtime_mappings",
        "more_like_this",
        "percolate",
        "global",
        "suggest",
    }
)


class QueryNotAllowed(ValueError):
    """A client query uses a feature that would bypass the access filter."""


def _check_keys(value: Any, path: str = "") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in FORBIDDEN_KEYS:
                raise QueryNotAllowed(f"'{key}' is not allowed in a search ({path or 'body'}).")
            # A terms lookup ({"terms": {"field": {"index": ..., "id": ...}}})
            # fetches the values from another document.
            if key == "terms" and isinstance(item, dict):
                for sub in item.values():
                    if isinstance(sub, dict) and ("index" in sub or "id" in sub):
                        raise QueryNotAllowed("Terms lookups are not allowed in a search.")
            _check_keys(item, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for item in value:
            _check_keys(item, path)


def _check_aggregations(aggs: Any, path: str) -> None:
    if not isinstance(aggs, dict):
        raise QueryNotAllowed(f"'{path}' must be an object.")
    for name, node in aggs.items():
        where = f"{path}.{name}"
        if not isinstance(node, dict):
            raise QueryNotAllowed(f"Aggregation '{where}' must be an object.")
        types = [key for key in node if key not in _AGGREGATION_META_KEYS]
        for agg_type in types:
            if agg_type not in ALLOWED_AGGREGATIONS:
                raise QueryNotAllowed(f"Aggregation type '{agg_type}' is not allowed ({where}).")
            body = node[agg_type]
            if (
                agg_type in {"terms", "multi_terms"}
                and isinstance(body, dict)
                and body.get("min_doc_count") in (0, "0")
            ):
                raise QueryNotAllowed(f"'min_doc_count: 0' is not allowed ({where}).")
        for sub_key in ("aggs", "aggregations"):
            if sub_key in node:
                _check_aggregations(node[sub_key], f"{where}.{sub_key}")


def validate_client_query(data: dict[str, Any]) -> None:
    """Raise :class:`QueryNotAllowed` when ``data`` could read past the filter."""
    unknown = sorted(set(data) - ALLOWED_TOP_LEVEL_KEYS)
    if unknown:
        raise QueryNotAllowed(f"Unsupported search option(s): {', '.join(unknown)}.")
    _check_keys(data)
    for key in ("aggs", "aggregations"):
        if key in data:
            _check_aggregations(data[key], key)


def _drop_missing_bucket(value: Any, *, in_composite_sources: bool = False) -> Any:
    """Remove ``missing_bucket`` wherever Elasticsearch would reject it.

    Composite aggregation *sources* accept it (and need it: without it a
    document with no value for one source is dropped from every bucket, so the
    dashboard under-counts whenever an optional field is empty). Everywhere
    else — a plain ``terms`` aggregation, say — it is an Arranger flag that
    Elasticsearch refuses, so it goes.
    """
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if key == "missing_bucket" and not in_composite_sources:
                continue
            if key == "composite" and isinstance(item, dict):
                cleaned[key] = {
                    sub_key: (
                        _drop_missing_bucket(sub_item, in_composite_sources=True)
                        if sub_key == "sources"
                        else _drop_missing_bucket(sub_item)
                    )
                    for sub_key, sub_item in item.items()
                }
                continue
            cleaned[key] = _drop_missing_bucket(item, in_composite_sources=in_composite_sources)
        return cleaned
    if isinstance(value, list):
        return [
            _drop_missing_bucket(item, in_composite_sources=in_composite_sources) for item in value
        ]
    return value


def normalize_client_query(data: Any) -> Any:
    """Rewrite a client query body into the dialect Elasticsearch understands.

    The SPA speaks the legacy Arranger dialect, which differs in two ways:

    * field names carry the ``.keyword`` analyser suffix. The index is dynamic,
      so the suffix is stripped - kept verbatim from the legacy handler,
      including the round-trip through a JSON string;
    * ``missing_bucket`` ("also bucket the documents that have no value") is
      kept inside composite aggregation sources, which accept it, and dropped
      everywhere else, where Elasticsearch would refuse the query.

    Raises ``ValueError`` when the body is not JSON-serialisable.
    """
    data = json.loads(json.dumps(data).replace(".keyword", ""))
    return _drop_missing_bucket(data)


def apply_access_filter(
    query_body: dict[str, Any], user, *, rows: bool | None = None
) -> dict[str, Any]:
    """Return ``query_body`` with the access filter merged into its query.

    Three cases, matching the legacy service:

    * a ``bool`` query already exists → the filter joins its ``filter`` list;
    * some other query exists → it becomes ``bool.must`` next to the filter;
    * no query at all → the filter *is* the query.

    ``rows`` says whether the caller gets documents back; by default it is
    worked out from the body (:func:`returns_rows`).
    """
    body = dict(query_body)
    rule = access_filter(user, rows=returns_rows(body) if rows is None else rows)
    user_query = body.get("query")

    if isinstance(user_query, dict) and isinstance(user_query.get("bool"), dict):
        bool_query = dict(user_query["bool"])
        filters = bool_query.get("filter")
        if isinstance(filters, list):
            bool_query["filter"] = [*filters, rule]
        elif filters is None:
            bool_query["filter"] = [rule]
        else:
            bool_query["filter"] = [filters, rule]
        body["query"] = {"bool": bool_query}
    elif user_query:
        body["query"] = {"bool": {"must": user_query, "filter": rule}}
    else:
        body["query"] = rule
    return body


class SearchView(AgariPermissionMixin, APIView):
    """``POST /search/`` — query the isolate index."""

    authentication_required = True

    def post(self, request: Request) -> Response:
        data = request.data
        if not data:
            return Response({"error": "No JSON data provided"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            data = normalize_client_query(data)
        except (TypeError, ValueError):
            return Response({"error": "Invalid query body"}, status=status.HTTP_400_BAD_REQUEST)

        if not isinstance(data, dict):
            return Response({"error": "Invalid query body"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            validate_client_query(data)
        except QueryNotAllowed as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        try:
            body = apply_access_filter(data, request.user)
            results = get_backend().search(body)
        except SearchUnavailable as exc:
            logger.warning("Search unavailable: %s", exc)
            return Response(
                {"error": f"Search error: {exc}"}, status=status.HTTP_503_SERVICE_UNAVAILABLE
            )
        except Exception as exc:
            logger.exception("Error searching samples")
            return Response(
                {"error": f"Search error: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        return Response(results)


class ReindexView(AgariPermissionMixin, APIView):
    """``POST /search/reindex`` — rebuild the index one batch at a time.

    Paged rather than one long request so an operator (or the ``reindex.py``
    client) can watch progress and resume: pass the ``next_offset`` back in.
    """

    agari_permission = "system_admin_access"

    def post(self, request: Request) -> Response:
        try:
            batch_size = min(int(request.GET.get("batch_size", DEFAULT_BATCH_SIZE)), MAX_BATCH_SIZE)
            offset = int(request.GET.get("offset", 0))
        except (TypeError, ValueError):
            return Response(
                {"error": "Invalid batch_size or offset parameter"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if batch_size < 1 or offset < 0:
            return Response(
                {"error": "Invalid batch_size or offset parameter"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            return Response(self._reindex_batch(batch_size, offset))
        except SearchUnavailable as exc:
            return Response(
                {"error": f"Reindexing error: {exc}"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except Exception as exc:
            logger.exception("Error during reindexing")
            return Response(
                {"error": f"Reindexing error: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def _queryset(self):
        # Same join as the legacy SQL: isolates of submissions of live projects.
        return Isolate.objects.filter(
            deleted_at__isnull=True,
            submission__project__deleted_at__isnull=True,
        ).order_by("pk")

    def _reindex_batch(self, batch_size: int, offset: int) -> dict[str, Any]:
        backend = get_backend()
        backend.require_available()
        queryset = self._queryset()
        total = queryset.count()
        batch = list(
            queryset.select_related(
                "submission", "submission__project", "submission__project__pathogen"
            )[offset : offset + batch_size]
        )

        # One existence check for the whole batch (``terms`` on the document id)
        # instead of the legacy per-isolate search request.
        already_indexed = self._indexed_ids([str(isolate.pk) for isolate in batch])

        from .backend import isolate_document

        documents = [
            isolate_document(isolate) for isolate in batch if str(isolate.pk) not in already_indexed
        ]
        indexed = backend.index_isolates(documents) if documents else True

        failures = []
        if not indexed:
            failures = [
                {
                    "isolate_id": str(isolate.pk),
                    "error": "Failed to index isolate in Elasticsearch",
                }
                for isolate in batch
            ]

        reindexed = len(documents) if indexed else 0
        next_offset = offset + batch_size
        has_more = next_offset < total
        return {
            "message": f"Batch completed. {reindexed} isolates reindexed.",
            "processed": len(batch),
            "reindexed": reindexed,
            "progress": {
                "current_offset": offset,
                "next_offset": next_offset if has_more else None,
                "total": total,
                "completed": min(next_offset, total),
                "percent": round(min(next_offset, total) / total * 100, 2) if total else 100.0,
            },
            "has_more": has_more,
            "failures": failures,
        }

    def _indexed_ids(self, isolate_ids: list[str]) -> set[str]:
        if not isolate_ids:
            return set()
        try:
            response = get_backend().client.search(
                index=settings.ELASTICSEARCH_INDEX,
                query={"terms": {"id": isolate_ids}},
                size=len(isolate_ids),
                _source=False,
            )
        except Exception as exc:
            logger.warning("Could not check which isolates are already indexed: %s", exc)
            return set()
        return {hit["_id"] for hit in response.get("hits", {}).get("hits", [])}


class ReindexSingleView(AgariPermissionMixin, APIView):
    """``POST /search/reindex/<submission_id>`` — reindex one submission."""

    agari_permission = "system_admin_access"

    def post(self, request: Request, submission_id: str) -> Response:
        from .sync import indexable_isolates, sync_submission

        isolates = indexable_isolates().filter(submission_id=submission_id).count()
        try:
            get_backend().require_available()
            sync_submission(submission_id)
        except Exception as exc:
            logger.exception("Reindexing submission %s failed", submission_id)
            return Response(
                {"error": f"Reindexing error: {exc}"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(
            {
                "message": f"Reindexed {isolates} isolates of submission {submission_id}.",
                "submission_id": str(submission_id),
                "isolates": isolates,
                "reindexed": isolates,
                "batch_size": BULK_SIZE,
            }
        )

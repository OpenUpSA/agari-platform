"""Elasticsearch access, behind one interface.

The legacy app called Elasticsearch with ``requests`` from every handler, each
time re-reading the URL and repeating the ``agari-samples`` index name. Here
there is a single :class:`SearchBackend` protocol and one implementation; if the
deployment ever swaps Elasticsearch for OpenSearch or Postgres full-text search,
only this module changes.

Document shape (unchanged from the legacy ``bulk_send_to_elastic``): the isolate
row, with ``isolate_data`` flattened into the top-level document and the project
annotations (``project_id``, ``project_name``, ``pathogen_id``, ``pathogen_name``,
``visibility``) alongside it. The document ``_id`` is the isolate id, so
re-indexing the same isolate is idempotent.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Sequence
from typing import Any, Protocol

from django.conf import settings

logger = logging.getLogger(__name__)

__all__ = [
    "ElasticsearchBackend",
    "SearchBackend",
    "SearchUnavailable",
    "get_backend",
    "isolate_document",
]


class SearchUnavailable(RuntimeError):
    """Raised when the search cluster is not configured or not reachable."""


class SearchBackend(Protocol):
    """What the rest of the platform needs from a search cluster."""

    @property
    def available(self) -> bool: ...

    def index_isolates(self, documents: Sequence[dict[str, Any]]) -> bool: ...

    def delete_submission(self, submission_id) -> bool: ...

    def delete_isolates(self, isolate_ids: Iterable) -> bool: ...

    def update_project_visibility(self, project_id, visibility: str) -> bool: ...

    def search(self, body: dict[str, Any]) -> dict[str, Any]: ...

    def ensure_index(self) -> bool: ...

    def reindex(self, documents: Sequence[dict[str, Any]], *, recreate: bool) -> bool: ...

    def require_available(self) -> None: ...


def _iso(value):
    """Serialise dates/UUIDs/Decimals the way the API does."""
    from apps.core.renderers import AgariJSONEncoder

    return AgariJSONEncoder().default(value)


def isolate_document(isolate, project=None, pathogen=None) -> dict[str, Any]:
    """Build the search document for one isolate.

    Accepts an ``Isolate`` instance; the project and pathogen annotations are
    read through ``isolate.submission.project`` when not supplied, so callers can
    pass pre-fetched objects to avoid a query per row.
    """
    submission = isolate.submission
    project = project or submission.project
    pathogen = pathogen if pathogen is not None else project.pathogen

    document: dict[str, Any] = {
        "id": str(isolate.pk),
        "isolate_id": isolate.isolate_id,
        "submission_id": str(isolate.submission_id),
        "object_id": str(isolate.object_id) if isolate.object_id else None,
        "tsv_row": isolate.tsv_row,
        "status": isolate.status,
        "error": isolate.error,
        "seq_error": isolate.seq_error,
        "created_at": isolate.created_at,
        "updated_at": isolate.updated_at,
        "deleted_at": isolate.deleted_at,
        "project_id": str(project.pk) if project else None,
        "project_name": project.name if project else None,
        "visibility": project.privacy if project else None,
        "pathogen_id": str(pathogen.pk) if pathogen else None,
        "pathogen_name": pathogen.name if pathogen else None,
    }

    isolate_data = isolate.isolate_data or {}
    if isinstance(isolate_data, str):  # legacy rows stored JSON text
        import json

        try:
            isolate_data = json.loads(isolate_data)
        except ValueError:
            logger.warning("Isolate %s has unparsable isolate_data", isolate.pk)
            isolate_data = {}
    for key, value in (isolate_data or {}).items():
        document.setdefault(key, value)

    return {key: value for key, value in document.items() if key is not None}


class ElasticsearchBackend:
    """``elasticsearch-py`` client wrapper.

    The client is created lazily and cached, so importing this module never
    touches the network and a missing cluster only fails the call that needs it.
    """

    def __init__(self, *, index: str | None = None, client=None) -> None:
        self._index = index or settings.ELASTICSEARCH_INDEX
        self._client = client
        self._client_built = client is not None

    # -- plumbing ---------------------------------------------------------
    @property
    def index(self) -> str:
        return self._index

    def _build_client(self):
        from elasticsearch import Elasticsearch

        kwargs: dict[str, Any] = {"request_timeout": settings.ELASTICSEARCH_REQUEST_TIMEOUT}
        if settings.ELASTICSEARCH_USERNAME:
            kwargs["basic_auth"] = (
                settings.ELASTICSEARCH_USERNAME,
                settings.ELASTICSEARCH_PASSWORD,
            )
        return Elasticsearch(settings.ELASTICSEARCH_URL, **kwargs)

    @property
    def client(self):
        if self._client is None and not self._client_built:
            self._client = self._build_client()
            self._client_built = True
        return self._client

    @property
    def available(self) -> bool:
        return bool(settings.ELASTICSEARCH_URL) and self.client is not None

    def ping(self) -> bool:
        if not settings.ELASTICSEARCH_URL:
            return False
        try:
            return bool(self.client.ping())
        except Exception as exc:  # pragma: no cover - network dependent
            logger.warning("Elasticsearch ping failed: %s", exc)
            return False

    def _require(self):
        if not self.available:
            raise SearchUnavailable("ELASTICSEARCH_URL is not configured")
        return self.client

    def require_available(self) -> None:
        """Fail loudly when the cluster is unusable, without touching it.

        Used by callers that may have no documents to write (an empty reindex
        batch): without this they would report success while the cluster is
        unconfigured.
        """
        self._require()

    @staticmethod
    def _ok(response) -> bool:
        """A bulk response reports per-item errors in the body, not by status."""
        if isinstance(response, dict) and response.get("errors"):
            logger.error("Bulk indexing reported errors: %s", response.get("items", [])[:3])
            return False
        return True

    # -- writes -----------------------------------------------------------
    def index_isolates(self, documents: Sequence[dict[str, Any]]) -> bool:
        """Upsert ``documents`` into the index, one bulk request."""
        if not documents:
            return True
        client = self._require()
        operations: list[dict[str, Any]] = []
        for document in documents:
            doc_id = document.get("id")
            action = (
                {"index": {"_index": self.index, "_id": doc_id}}
                if doc_id
                else {"index": {"_index": self.index}}
            )
            operations.append(action)
            operations.append(document)
        try:
            response = client.bulk(operations=operations, refresh=True)
        except Exception as exc:
            logger.error("Bulk index of %s documents failed: %s", len(documents), exc)
            return False
        return self._ok(response)

    def delete_submission(self, submission_id) -> bool:
        return self._delete_by_term("submission_id", str(submission_id))

    def delete_isolates(self, isolate_ids: Iterable) -> bool:
        ids = [str(isolate_id) for isolate_id in isolate_ids]
        if not ids:
            return True
        client = self._require()
        try:
            response = client.delete_by_query(
                index=self.index,
                query={"terms": {"id": ids}},
                refresh=True,
                conflicts="proceed",
            )
        except Exception as exc:
            logger.error("Deleting isolates %s from the index failed: %s", ids, exc)
            return False
        return bool(response.get("deleted", 0) >= 0)

    def _delete_by_term(self, field: str, value: str) -> bool:
        client = self._require()
        try:
            client.delete_by_query(
                index=self.index,
                query={"term": {field: value}},
                refresh=True,
                conflicts="proceed",
            )
        except Exception as exc:
            logger.error("Delete by %s=%s from the index failed: %s", field, value, exc)
            return False
        return True

    def update_project_visibility(self, project_id, visibility: str) -> bool:
        """Re-stamp ``visibility`` on every document of a project.

        A no-op if the project has never been indexed (``updated`` == 0), which
        is the normal case for a project with no validated isolates.
        """
        client = self._require()
        try:
            response = client.update_by_query(
                index=self.index,
                query={"term": {"project_id": str(project_id)}},
                script={
                    "source": "ctx._source.visibility = params.visibility",
                    "lang": "painless",
                    "params": {"visibility": visibility},
                },
                refresh=True,
                conflicts="proceed",
            )
        except Exception as exc:
            logger.error("Updating visibility for project %s failed: %s", project_id, exc)
            return False
        logger.info(
            "Updated visibility for project %s to %r on %s documents",
            project_id,
            visibility,
            response.get("updated", 0),
        )
        return True

    # -- reads ------------------------------------------------------------
    def search(self, body: dict[str, Any]) -> dict[str, Any]:
        """Run a raw ES query body and return the cluster's response verbatim.

        The query body comes from the client, so the response shape is passed
        through unchanged — ``/search/`` is a thin proxy by design, and the
        frontend already parses Elasticsearch's own JSON.
        """
        client = self._require()
        try:
            response = client.search(index=self.index, body=body)
        except Exception as exc:
            raise SearchUnavailable(f"Search failed: {exc}") from exc
        # ``client.search`` returns an ``ObjectApiResponse``, a Mapping wrapper
        # the JSON renderer cannot serialise. ``dict()`` is a shallow copy of the
        # parsed body — nested values are already plain dicts/lists.
        return dict(response)

    def ensure_index(self) -> bool:
        """Create the index when it is missing, best-effort.

        Dashboards search it directly, so a system without it 503s instead of
        reporting "no data". The field mapping comes from the cluster's index
        template (the chart applies it to indices that already exist too).
        Returns ``False`` when there is no cluster to talk to — callers treat
        that as "nothing to do", never as a failure.
        """
        if not self.available:
            return False
        try:
            if not self.client.indices.exists(index=self.index):
                self.client.indices.create(index=self.index)
        except Exception as exc:
            logger.warning("Could not ensure index %s exists: %s", self.index, exc)
            return False
        return True

    def reindex(self, documents: Sequence[dict[str, Any]], *, recreate: bool = False) -> bool:
        """Rebuild the index from the database.

        ``recreate=True`` deletes and recreates the index first: the legacy
        reindex script did the same, and the index has no mapping to preserve
        (documents are dynamic).
        """
        client = self._require()
        if recreate:
            try:
                client.indices.delete(index=self.index, ignore_unavailable=True)
                client.indices.create(index=self.index)
            except Exception as exc:
                logger.error("Recreating index %s failed: %s", self.index, exc)
                return False
        return self.index_isolates(documents)


def get_backend() -> SearchBackend:
    """The configured backend.

    One implementation today; the indirection exists so callers never import
    ``elasticsearch`` directly.
    """
    return ElasticsearchBackend()


def iter_batches(items: Iterable, size: int = 500) -> Iterator[list]:
    """Chunk an iterable so bulk requests stay a sensible size."""
    batch: list = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch

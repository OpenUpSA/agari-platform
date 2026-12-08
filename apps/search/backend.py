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

    def delete_by_query(self, query: dict[str, Any]) -> bool: ...

    def delete_documents(self, document_ids: Iterable) -> bool: ...

    def iter_documents(
        self, batch_size: int = 1000, *, fields: Sequence[str] | None = None
    ) -> Iterator[tuple[str, dict[str, Any]]]: ...

    def fetch_documents(self, document_ids: Sequence[str]) -> dict[str, dict[str, Any]]: ...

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

    def delete_by_query(self, query: dict[str, Any]) -> bool:
        """Delete every document ``query`` matches; ``False`` when refused."""
        client = self._require()
        try:
            client.delete_by_query(index=self.index, query=query, refresh=True, conflicts="proceed")
        except Exception as exc:
            logger.error("Delete by query %s failed: %s", query, exc)
            return False
        return True

    def delete_documents(self, document_ids: Iterable) -> bool:
        """Delete documents by ``_id``, one bulk request."""
        ids = [str(document_id) for document_id in document_ids]
        if not ids:
            return True
        client = self._require()
        operations = [{"delete": {"_index": self.index, "_id": doc_id}} for doc_id in ids]
        try:
            response = client.bulk(operations=operations, refresh=True)
        except Exception as exc:
            logger.error("Bulk delete of %s documents failed: %s", len(ids), exc)
            return False
        # Deleting a document that is already gone is reported as an item
        # error (404), which is the outcome we wanted.
        if isinstance(response, dict) and response.get("errors"):
            failed = [
                item
                for item in response.get("items", [])
                if item.get("delete", {}).get("status") not in (200, 404)
            ]
            if failed:
                logger.error("Bulk delete reported errors: %s", failed[:3])
                return False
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

    def fetch_documents(self, document_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """``{_id: _source}`` for those of ``document_ids`` the index holds."""
        ids = [str(document_id) for document_id in document_ids]
        if not ids:
            return {}
        client = self._require()
        try:
            response = client.search(
                index=self.index, query={"ids": {"values": ids}}, size=len(ids)
            )
        except Exception as exc:
            raise SearchUnavailable(f"Reading the index failed: {exc}") from exc
        return {
            str(hit["_id"]): hit.get("_source") or {}
            for hit in response.get("hits", {}).get("hits", [])
        }

    def iter_documents(
        self, batch_size: int = 1000, *, fields: Sequence[str] | None = None
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        """Every document in the index, as ``(_id, _source)``, in ``id`` order.

        ``fields`` limits ``_source`` to those fields. Pages with
        ``search_after`` on the ``id`` keyword, so no scroll context is held
        open. Raises :class:`SearchUnavailable` when a page fails.
        """
        client = self._require()
        after: list[Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "index": self.index,
                "query": {"match_all": {}},
                "sort": [{"id": "asc"}],
                "size": batch_size,
            }
            if fields is not None:
                kwargs["source_includes"] = list(fields)
            if after is not None:
                kwargs["search_after"] = after
            try:
                response = client.search(**kwargs)
            except Exception as exc:
                raise SearchUnavailable(f"Reading the index failed: {exc}") from exc
            hits = response.get("hits", {}).get("hits", [])
            for hit in hits:
                yield str(hit["_id"]), hit.get("_source") or {}
            if len(hits) < batch_size:
                return
            after = hits[-1]["sort"]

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

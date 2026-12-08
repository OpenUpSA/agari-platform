"""The search backend without a cluster: configuration and a dead endpoint."""

from __future__ import annotations

import pytest

from apps.search.backend import ElasticsearchBackend, SearchUnavailable


def test_an_unconfigured_cluster_is_unavailable(settings):
    settings.ELASTICSEARCH_URL = ""
    backend = ElasticsearchBackend()

    assert backend.ensure_index() is False
    assert backend.index_isolates([]) is True  # nothing to write is not an error
    with pytest.raises(SearchUnavailable, match="not configured"):
        backend.require_available()


def test_credentials_are_sent_as_basic_auth(settings):
    settings.ELASTICSEARCH_URL = "http://elasticsearch.test:9200"
    settings.ELASTICSEARCH_USERNAME = "agari"
    settings.ELASTICSEARCH_PASSWORD = "secret"

    client = ElasticsearchBackend().client

    assert client._headers["authorization"].startswith("Basic ")  # noqa: SLF001


def test_an_unreachable_cluster_fails_writes_instead_of_raising(settings):
    # Nothing listens on the discard port: the connection is refused at once.
    settings.ELASTICSEARCH_URL = "http://127.0.0.1:9"
    settings.ELASTICSEARCH_REQUEST_TIMEOUT = 1
    backend = ElasticsearchBackend()

    assert backend.index_isolates([{"id": "x"}]) is False
    assert backend.delete_documents(["x"]) is False
    assert backend.ensure_index() is False

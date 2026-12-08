"""Fixtures that talk to real services instead of fakes.

The rest of the suite replaces Elasticsearch and the object store with
in-memory fakes. The tests in this package run against the real thing, when it
is there:

* ``AGARI_TEST_ELASTICSEARCH_URL`` - an Elasticsearch the tests may create and
  delete ``agari-test-*`` indices in (CI: a service container running the
  version the stack chart ships);
* ``AGARI_TEST_S3_ENDPOINT`` (+ ``AGARI_TEST_S3_ACCESS_KEY`` and
  ``AGARI_TEST_S3_SECRET_KEY``) - an S3-compatible server the tests may create
  and delete ``agari-test-*`` buckets in (CI: MinIO).

Without them the tests skip, unless ``AGARI_REQUIRE_INTEGRATION`` is set (CI
sets it, so a missing service fails the build instead of passing quietly).
Run them locally with, for example::

    AGARI_TEST_ELASTICSEARCH_URL=http://localhost:9200 \\
    AGARI_TEST_S3_ENDPOINT=http://localhost:9000 \\
    AGARI_TEST_S3_ACCESS_KEY=agari AGARI_TEST_S3_SECRET_KEY=agari-secret \\
    pytest tests/integration

Every test gets its own index and bucket, so runs never see each other.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest

MAPPING = Path(__file__).resolve().parent.parent / "fixtures" / "agari-index-mapping.json"
TEMPLATE = "agari-test-template"


def _require(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        if os.environ.get("AGARI_REQUIRE_INTEGRATION"):
            pytest.fail(f"{name} is not set, and AGARI_REQUIRE_INTEGRATION says it must be")
        pytest.skip(f"{name} is not set")
    return value


@pytest.fixture(scope="session")
def elasticsearch_url() -> str:
    return _require("AGARI_TEST_ELASTICSEARCH_URL")


@pytest.fixture(scope="session")
def index_template(elasticsearch_url):
    """Install the stack chart's index template for ``agari-test-*``.

    The chart's Job does the same for the real index, so an index the platform
    creates here gets the production mapping (``tests/fixtures`` holds a copy of
    the chart's file, with ``visibility`` pinned to keyword as the Job pins it).
    """
    from elasticsearch import Elasticsearch

    body = json.loads(MAPPING.read_text())
    body["settings"]["number_of_replicas"] = 0  # a single test node
    client = Elasticsearch(elasticsearch_url)
    client.indices.put_index_template(
        name=TEMPLATE, index_patterns=["agari-test-*"], template=body, priority=500
    )
    yield client
    client.indices.delete_index_template(name=TEMPLATE)


@pytest.fixture
def live_search(settings, index_template, monkeypatch):
    """A fresh index in a real cluster, wired in wherever the platform looks.

    Returns the backend. Search syncs run as soon as they are scheduled (the
    test transaction never commits); the worker tests use real transactions.
    """
    from apps.search.backend import ElasticsearchBackend

    settings.ELASTICSEARCH_URL = os.environ["AGARI_TEST_ELASTICSEARCH_URL"]
    settings.ELASTICSEARCH_INDEX = f"agari-test-{uuid.uuid4().hex[:12]}"
    monkeypatch.setattr("apps.search.sync.on_commit", lambda func, robust=False: func())
    backend = ElasticsearchBackend()
    assert backend.ensure_index(), "the platform creates its index from the template"
    yield backend
    index_template.indices.delete(index=settings.ELASTICSEARCH_INDEX, ignore_unavailable=True)


def refresh(backend) -> None:
    backend.client.indices.refresh(index=backend.index)


def stored(backend) -> dict[str, dict]:
    """Every document in the index, ``{_id: _source}``."""
    refresh(backend)
    return dict(backend.iter_documents())


@pytest.fixture
def live_storage(settings):
    """A fresh bucket on a real S3-compatible server."""
    from apps.storage import s3

    settings.OBJECT_STORAGE_ENDPOINT = _require("AGARI_TEST_S3_ENDPOINT")
    settings.OBJECT_STORAGE_PUBLIC_ENDPOINT = ""
    settings.OBJECT_STORAGE_ACCESS_KEY = os.environ.get("AGARI_TEST_S3_ACCESS_KEY", "")
    settings.OBJECT_STORAGE_SECRET_KEY = os.environ.get("AGARI_TEST_S3_SECRET_KEY", "")
    bucket = settings.OBJECT_STORAGE_BUCKET = f"agari-test-{uuid.uuid4().hex[:12]}"
    s3.storage_client.cache_clear()
    s3.ensure_bucket()
    yield s3
    # By name: a test may have pointed the setting elsewhere.
    client = s3.storage_client()
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket):
        for item in page.get("Contents", []):
            client.delete_object(Bucket=bucket, Key=item["Key"])
    client.delete_bucket(Bucket=bucket)
    s3.storage_client.cache_clear()

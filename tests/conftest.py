"""Shared fixtures.

The suite runs on SQLite with no external services (see
``config.settings.test``): the object store is replaced by a dict, Elasticsearch
by a fake client, and the task queue by the immediate backend. Nothing here
reaches the network.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.core.enums import OrgRole, Privacy, ProjectRole
from apps.organisations.models import Organisation, OrganisationMembership
from apps.pathogens.models import Pathogen, Schema
from apps.projects.models import Project, ProjectMembership

User = get_user_model()

#: A minimal schema in the same shape the legacy ``schemas.schema`` column held.
SIMPLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["isolate_id", "sample_id"],
    "properties": {
        "isolate_id": {"type": "string", "x-hint": "Unique isolate identifier"},
        "sample_id": {"type": "string"},
        "collection_date": {"type": "string", "format": "date", "x-optional": True},
        "host": {"type": "string", "x-optional": True},
    },
}


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------
def _contains_upload(data: Any) -> bool:
    """True when ``data`` holds a file-like object (i.e. needs multipart)."""

    if hasattr(data, "read"):
        return True
    if isinstance(data, dict):
        return any(_contains_upload(value) for value in data.values())
    if isinstance(data, (list, tuple)):
        return any(_contains_upload(value) for value in data)
    return False


class PlatformAPIClient(APIClient):
    """``APIClient`` that speaks JSON by default, like the React frontend.

    DRF's default is ``multipart``; the legacy frontend posts JSON, so the tests
    would otherwise exercise a content type the real client never sends. Bodies
    that carry a file fall back to multipart automatically.
    """

    default_format = "json"

    def _formats(self, data: Any, format: str | None) -> str | None:
        if format is None and _contains_upload(data):
            return "multipart"
        return format

    def post(self, path, data=None, format=None, content_type=None, **extra):
        return super().post(path, data, self._formats(data, format), content_type, **extra)

    def put(self, path, data=None, format=None, content_type=None, **extra):
        return super().put(path, data, self._formats(data, format), content_type, **extra)

    def patch(self, path, data=None, format=None, content_type=None, **extra):
        return super().patch(path, data, self._formats(data, format), content_type, **extra)

    def delete(self, path, data=None, format=None, content_type=None, **extra):
        return super().delete(path, data, self._formats(data, format), content_type, **extra)


@pytest.fixture
def api() -> APIClient:
    return PlatformAPIClient()


@pytest.fixture
def authenticate(api):
    """Sign a request in without going through the token endpoint.

    Used by tests that are about authorisation, not authentication. Endpoint
    tests that care about the token flow call ``/protocol/openid-connect/token``.
    """

    def _authenticate(user):
        api.force_authenticate(user=user)
        return api

    yield _authenticate
    # ``APIClient.force_authenticate(None)`` calls ``logout()``, which touches the
    # session table after the ``db`` fixture has already rolled back. Clear the
    # handler's forced user directly instead.
    api.handler._force_user = None
    api.handler._force_auth_token = None


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
def make_user(email: str, **kwargs) -> User:
    password = kwargs.pop("password", "agari-test-password")
    user = User.objects.create_user(email=email, password=password, **kwargs)
    return user


@pytest.fixture
def user_factory(db):
    def _factory(email: str | None = None, **kwargs) -> User:
        return make_user(email or f"user-{uuid.uuid4().hex[:8]}@example.org", **kwargs)

    return _factory


@pytest.fixture
def plain_user(user_factory) -> User:
    return user_factory("plain@example.org")


@pytest.fixture
def roles_synced(db):
    """Run ``sync_roles`` so the registry exists as Django groups/permissions."""
    from apps.core.roles import sync_roles

    return sync_roles()


@pytest.fixture
def system_admin(roles_synced, user_factory) -> User:
    """A user holding the ``system-admin`` group, as ``sync_roles`` grants it."""
    from django.contrib.auth.models import Group

    from apps.core.roles import SYSTEM_ADMIN_GROUP

    user = user_factory("admin@example.org", is_staff=True)
    user.groups.add(Group.objects.get(name=SYSTEM_ADMIN_GROUP))
    return User.objects.get(pk=user.pk)


@pytest.fixture
def superuser(user_factory) -> User:
    """A Django superuser: the other way to reach ``is_system_admin``."""
    return user_factory("super@example.org", is_superuser=True, is_staff=True)


@pytest.fixture
def pathogen(db) -> Pathogen:
    pathogen = Pathogen.objects.create(name="Escherichia coli", scientific_name="E. coli")
    schema = Schema.objects.create(pathogen=pathogen, name="default", schema=SIMPLE_SCHEMA)
    # ``Pathogen.schema`` is a forward FK to the version currently in force, so
    # both sides have to be wired up.
    pathogen.schema = schema
    pathogen.save(update_fields=["schema"])
    pathogen.refresh_from_db()
    return pathogen


# ---------------------------------------------------------------------------
# Organisations, projects, memberships
# ---------------------------------------------------------------------------
def add_org_member(organisation: Organisation, user: User, role: str) -> OrganisationMembership:
    return OrganisationMembership.objects.create(organisation=organisation, user=user, role=role)


def add_project_member(project: Project, user: User, role: str) -> ProjectMembership:
    return ProjectMembership.objects.create(project=project, user=user, role=role)


@pytest.fixture
def organisation(db) -> Organisation:
    return Organisation.objects.create(name="OpenUp", abbreviation="OU")


@pytest.fixture
def org_owner(organisation, user_factory) -> User:
    user = user_factory("owner@example.org")
    organisation.owner = user
    organisation.save(update_fields=["owner"])
    add_org_member(organisation, user, OrgRole.OWNER)
    return user


@pytest.fixture
def project(organisation, pathogen, user_factory) -> Project:
    return Project.objects.create(
        name="Cholera surveillance",
        organisation=organisation,
        pathogen=pathogen,
        privacy=Privacy.PRIVATE,
        user=user_factory("creator@example.org"),
    )


@pytest.fixture
def project_admin(project, user_factory) -> User:
    user = user_factory("project-admin@example.org")
    add_project_member(project, user, ProjectRole.ADMIN)
    return user


# ---------------------------------------------------------------------------
# Object storage
# ---------------------------------------------------------------------------
class FakeObjectStore:
    """In-memory stand-in for :mod:`apps.storage.s3`."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_object(self, object_id, fileobj, content_type=None) -> str:
        key = str(object_id)
        data = fileobj.read() if hasattr(fileobj, "read") else bytes(fileobj)
        self.objects[key] = data
        return key

    def get_object_bytes(self, object_id) -> bytes:
        from apps.storage.s3 import ObjectStorageError

        key = str(object_id)
        if key not in self.objects:
            raise ObjectStorageError(f"Object {key} not found")
        return self.objects[key]

    def get_object_to_file(self, object_id, target) -> None:
        target.write(self.get_object_bytes(object_id))

    def delete_object(self, object_id) -> None:
        self.objects.pop(str(object_id), None)

    def object_exists(self, object_id) -> bool:
        return str(object_id) in self.objects

    def presigned_get_url(self, object_id, *, expires_in=None) -> str:
        return f"http://object-store.test/{object_id}"

    def md5_of_file(self, fileobj) -> tuple[str, int]:
        import hashlib

        if hasattr(fileobj, "read"):
            position = fileobj.tell() if hasattr(fileobj, "tell") else None
            data = fileobj.read()
            if position is not None:
                fileobj.seek(position)
        else:
            data = bytes(fileobj)
        if isinstance(data, str):
            data = data.encode()
        return hashlib.md5(data).hexdigest(), len(data)

    def ensure_bucket(self) -> None:
        return None

    def bucket_exists(self) -> bool:
        return True


@pytest.fixture
def object_store(monkeypatch) -> FakeObjectStore:
    """Patch the whole storage module so no boto3 client is ever built."""
    store = FakeObjectStore()
    for name in (
        "put_object",
        "get_object_bytes",
        "get_object_to_file",
        "delete_object",
        "object_exists",
        "presigned_get_url",
        "md5_of_file",
        "ensure_bucket",
        "bucket_exists",
    ):
        monkeypatch.setattr(f"apps.storage.s3.{name}", getattr(store, name))
    return store


# ---------------------------------------------------------------------------
# Elasticsearch
# ---------------------------------------------------------------------------
def _query_matches(query: dict, doc: dict) -> bool:
    """Evaluate the subset of the query DSL the platform's own writes use."""
    ((kind, body),) = query.items()
    if kind == "match_all":
        return True
    if kind == "ids":
        return str(doc.get("_id")) in {str(value) for value in body["values"]}
    if kind == "term":
        ((field, value),) = body.items()
        return str(doc.get(field)) == str(value)
    if kind == "terms":
        ((field, values),) = body.items()
        return str(doc.get(field)) in {str(value) for value in values}
    if kind == "bool":

        def listed(key):
            clauses = body.get(key, [])
            return clauses if isinstance(clauses, list) else [clauses]

        ok = all(_query_matches(c, doc) for c in listed("filter") + listed("must"))
        ok = ok and not any(_query_matches(c, doc) for c in listed("must_not"))
        should = listed("should")
        if should:
            needed = body.get("minimum_should_match", 1)
            ok = ok and sum(_query_matches(c, doc) for c in should) >= needed
        return ok
    raise AssertionError(f"unexpected clause {kind}")


class FakeSearchClient:
    """Minimal Elasticsearch client: records what was indexed/deleted."""

    def __init__(self) -> None:
        self.documents: dict[str, dict] = {}
        self.deleted: list[str] = []
        self.index_calls: list[str] = []
        self.search_body: dict | None = None
        self.search_response: dict = {"hits": {"total": {"value": 0}, "hits": []}}

    def ping(self) -> bool:
        return True

    def index(self, index, id, document):  # noqa: A002 - ES client signature
        self.index_calls.append(index)
        self.documents[str(id)] = document
        return {"result": "created"}

    def bulk(self, operations, **kwargs):
        """``operations`` is the flat ``[action, body, action, body, ...]`` list."""
        self.index_calls.append("bulk")
        pending_action: dict | None = None
        for operation in operations:
            if "index" in operation or "create" in operation:
                pending_action = operation.get("index") or operation.get("create")
                continue
            if "delete" in operation:
                doc_id = str(operation["delete"]["_id"])
                if self.documents.pop(doc_id, None) is not None:
                    self.deleted.append(doc_id)
                continue
            if pending_action is not None:
                self.documents[str(pending_action["_id"])] = operation
                pending_action = None
        return {"errors": False, "items": []}

    def search(self, index, body=None, **kwargs):  # noqa: A002 - ES client signature
        if body is not None:
            self.search_body = body
            return self.search_response
        # ``fetch_documents`` / ``iter_documents``: answer from ``documents``.
        query = kwargs.get("query") or {"match_all": {}}
        hits = sorted(
            (
                {"_id": doc_id, "_source": doc, "sort": [doc_id]}
                for doc_id, doc in self.documents.items()
                if _query_matches(query, {**doc, "_id": doc_id})
            ),
            key=lambda hit: hit["_id"],
        )
        if after := kwargs.get("search_after"):
            hits = [hit for hit in hits if hit["_id"] > after[0]]
        return {"hits": {"hits": hits[: kwargs.get("size", 10)]}}

    def delete_by_query(self, index, query=None, **kwargs):  # noqa: A002
        self.index_calls.append("delete_by_query")
        doomed = [
            doc_id
            for doc_id, doc in self.documents.items()
            if _query_matches(query, {**doc, "_id": doc_id})
        ]
        for doc_id in doomed:
            del self.documents[doc_id]
            self.deleted.append(doc_id)
        return {"deleted": len(doomed)}

    class indices:  # noqa: N801 - mirrors the ES client attribute
        @staticmethod
        def delete(index, ignore_unavailable=False):  # noqa: A002
            return {"acknowledged": True}

        @staticmethod
        def create(index):  # noqa: A002
            return {"acknowledged": True}

        @staticmethod
        def exists(index):  # noqa: A002
            return True


@pytest.fixture
def search(monkeypatch, settings) -> FakeSearchClient:
    """Install a fake Elasticsearch backend everywhere it is looked up."""
    client = FakeSearchClient()
    settings.ELASTICSEARCH_URL = "http://elasticsearch.test:9200"

    from apps.search.backend import ElasticsearchBackend

    backend = ElasticsearchBackend(client=client)
    backend._client_built = True  # noqa: SLF001 - skip client construction

    for target in (
        "apps.search.backend.get_backend",
        "apps.search.views.get_backend",
        "apps.search.tasks.get_backend",
        "apps.search.sync.get_backend",
        "apps.search.reconcile.get_backend",
        "apps.submissions.views.get_backend",
    ):
        monkeypatch.setattr(target, lambda backend=backend: backend)
    # Tests run inside a transaction that never commits, so ``on_commit``
    # callbacks would never fire: run search syncs at once instead. The
    # commit-time behaviour has its own test (``test_search_sync.py``).
    monkeypatch.setattr("apps.search.sync.on_commit", lambda func, robust=False: func())
    return client

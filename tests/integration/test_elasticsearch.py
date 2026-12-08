"""The search layer against a real Elasticsearch with the production mapping.

The fakes in ``tests/conftest.py`` evaluate a small subset of the query DSL;
these tests check that what the platform sends means the same to the real
cluster: the access filter, the syncs' delete-by-query, paging, the
reconciler's document comparison, and the queries the SPA sends.
"""

from __future__ import annotations

import uuid

import pytest

from apps.core.enums import IsolateStatus, Privacy, SubmissionStatus
from apps.projects.models import Project
from apps.search import sync
from apps.search.reconcile import reconcile
from apps.search.views import apply_access_filter
from apps.submissions.models import Isolate, Submission
from tests.integration.conftest import refresh, stored

pytestmark = pytest.mark.django_db


def _project(organisation, pathogen, name, privacy) -> Project:
    return Project.objects.create(
        name=name, organisation=organisation, pathogen=pathogen, privacy=privacy
    )


def _submission(project, status=SubmissionStatus.VALIDATED, rows=2, country="South Africa"):
    submission = Submission.objects.create(
        project=project, submission_name=f"S-{uuid.uuid4().hex[:6]}", status=status
    )
    isolate_status = (
        IsolateStatus.PUBLISHED if status == SubmissionStatus.PUBLISHED else IsolateStatus.VALIDATED
    )
    for row in range(1, rows + 1):
        isolate_id = f"{submission.submission_name}-{row}"
        Isolate.objects.create(
            submission=submission,
            tsv_row=row,
            isolate_id=isolate_id,
            isolate_data={
                "isolate_id": isolate_id,
                "geo_loc_name_country": country,
                "sample_collection_date": "2024-03-01",
                "host_age": 42,
            },
            object_id=uuid.uuid4(),
            status=isolate_status,
        )
    sync.sync_submission(submission.pk)
    return submission


def _hits(backend, user, body=None, *, rows=None) -> set[str]:
    """Submission ids of the documents ``user`` gets back for ``body``."""
    refresh(backend)
    response = backend.search(
        apply_access_filter(body or {"query": {"match_all": {}}, "size": 100}, user, rows=rows)
    )
    return {hit["_source"]["submission_id"] for hit in response["hits"]["hits"]}


@pytest.fixture
def world(organisation, pathogen, project):
    """Published and draft data in a public, a semi-private and a private project."""
    public = _project(organisation, pathogen, "Open", Privacy.PUBLIC)
    semi = _project(organisation, pathogen, "Semi", Privacy.SEMI_PRIVATE)
    return {
        "public": _submission(public, SubmissionStatus.PUBLISHED),
        "public_draft": _submission(public),
        "semi": _submission(semi, SubmissionStatus.PUBLISHED, country="Kenya"),
        "private": _submission(project, SubmissionStatus.PUBLISHED),
        "private_draft": _submission(project),
    }


def _ids(world, *names) -> set[str]:
    return {str(world[name].pk) for name in names}


# ---------------------------------------------------------------------------
# mapping
# ---------------------------------------------------------------------------
def test_the_index_gets_the_production_mapping(live_search, project):
    _submission(project)
    mapping = live_search.client.indices.get_mapping(index=live_search.index)
    properties = mapping[live_search.index]["mappings"]["properties"]

    for field in ("id", "submission_id", "project_id", "visibility", "status"):
        assert properties[field]["type"] == "keyword", field
    assert properties["created_at"]["type"] == "date"


# ---------------------------------------------------------------------------
# access
# ---------------------------------------------------------------------------
def test_a_stranger_reads_public_rows_and_counts_semi_private_data(live_search, world, plain_user):
    assert _hits(live_search, plain_user) == _ids(world, "public")

    counts = live_search.search(
        apply_access_filter(
            {"size": 0, "aggs": {"c": {"terms": {"field": "submission_id"}}}}, plain_user
        )
    )
    counted = {bucket["key"] for bucket in counts["aggregations"]["c"]["buckets"]}
    assert counted == _ids(world, "public", "semi")


def test_a_project_admin_reads_their_drafts_and_nobody_elses(live_search, world, project_admin):
    assert _hits(live_search, project_admin) == _ids(world, "public", "private", "private_draft")


def test_unpublishing_hides_rows_the_index_still_marks_published(live_search, world, plain_user):
    # The database changes and no sync runs: the stored documents still say
    # "published".
    Submission.objects.filter(pk=world["public"].pk).update(status=SubmissionStatus.VALIDATED)
    assert {doc["status"] for doc in stored(live_search).values()} >= {"published"}

    assert _hits(live_search, plain_user) == set()


def test_a_privacy_change_takes_effect_before_any_sync(live_search, world, plain_user):
    Project.objects.filter(pk=world["public"].project_id).update(privacy=Privacy.PRIVATE)
    Project.objects.filter(pk=world["private"].project_id).update(privacy=Privacy.PUBLIC)

    assert _hits(live_search, plain_user) == _ids(world, "private")


# ---------------------------------------------------------------------------
# syncs
# ---------------------------------------------------------------------------
def test_publish_restamps_documents_in_the_cluster(live_search, project):
    from apps.submissions import services

    submission = _submission(project)
    services.publish_isolates(submission)

    assert {doc["status"] for doc in stored(live_search).values()} == {"published"}


def test_a_project_delete_and_restore_round_trip(live_search, world):
    project = Project.objects.get(pk=world["public"].project_id)
    project.delete()
    sync.sync_project(project.pk)  # queued in production; run it here
    remaining = {doc["submission_id"] for doc in stored(live_search).values()}
    assert remaining == _ids(world, "semi", "private", "private_draft")

    project.deleted_at = None
    project.save()
    sync.sync_project(project.pk)
    remaining = {doc["submission_id"] for doc in stored(live_search).values()}
    assert remaining == _ids(world, *world)


def test_resyncing_a_submission_drops_isolates_that_are_gone(live_search, project):
    submission = _submission(project, rows=3)
    keep = submission.isolates.order_by("tsv_row").first()
    submission.isolates.exclude(pk=keep.pk).delete()

    sync.sync_submission(submission.pk)

    assert set(stored(live_search)) == {str(keep.pk)}


# ---------------------------------------------------------------------------
# reconcile and paging
# ---------------------------------------------------------------------------
def test_reconcile_finds_no_drift_in_a_freshly_synced_index(live_search, world):
    """The reconciler's comparison must match what the cluster stores, dates
    and numbers included, or it would re-index every document every night."""
    report = reconcile(dry_run=True)

    assert report.checked == 10
    assert report.drift == 0, (report.missing, report.stale, report.orphaned)


def test_reconcile_repairs_a_damaged_index(live_search, world):
    victim = str(Isolate.objects.filter(submission=world["public"]).first().pk)
    live_search.client.update(
        index=live_search.index, id=victim, doc={"project_name": "wrong"}, refresh=True
    )
    live_search.client.index(
        index=live_search.index, id="orphan", document={"id": "orphan"}, refresh=True
    )
    missing = Isolate.objects.filter(submission=world["semi"]).first()
    live_search.delete_documents([str(missing.pk)])

    report = reconcile()

    assert (report.missing_count, report.stale_count, report.orphaned_count) == (1, 1, 1)
    refresh(live_search)
    assert reconcile(dry_run=True).drift == 0


def test_iter_documents_pages_through_the_whole_index(live_search, project):
    _submission(project, rows=7)
    refresh(live_search)

    pages = list(live_search.iter_documents(batch_size=3))

    assert len(pages) == 7
    assert [doc_id for doc_id, _ in pages] == sorted(doc_id for doc_id, _ in pages)


# ---------------------------------------------------------------------------
# what the SPA sends
# ---------------------------------------------------------------------------
def test_spa_queries_work_through_the_search_endpoint(
    api, authenticate, live_search, world, project_admin
):
    """The SPA speaks the legacy dialect: ``.keyword`` suffixes, composite
    aggregations with ``missing_bucket``, filters on ``submission_id``."""
    authenticate(project_admin)
    draft = str(world["private_draft"].pk)
    refresh(live_search)

    rows = api.post(
        "/search/",
        {
            "query": {
                "bool": {
                    "must": [
                        {"term": {"submission_id.keyword": draft}},
                        {"term": {"status.keyword": "validated"}},
                    ]
                }
            }
        },
        format="json",
    )
    assert rows.status_code == 200, rows.data
    assert rows.data["hits"]["total"]["value"] == 2

    dashboard = api.post(
        "/search/",
        {
            "size": 0,
            "aggs": {
                "dash": {
                    "composite": {
                        "sources": [
                            {
                                "country": {
                                    "terms": {
                                        "field": "geo_loc_name_country.keyword",
                                        "missing_bucket": True,
                                    }
                                }
                            }
                        ]
                    }
                }
            },
        },
        format="json",
    )
    assert dashboard.status_code == 200, dashboard.data
    buckets = {
        bucket["key"]["country"]: bucket["doc_count"]
        for bucket in dashboard.data["aggregations"]["dash"]["buckets"]
    }
    # Published public + private + the admin's draft; semi-private counts too.
    assert buckets == {"South Africa": 6, "Kenya": 2}


# ---------------------------------------------------------------------------
# What the cluster refuses
# ---------------------------------------------------------------------------
def test_a_document_the_mapping_rejects_fails_the_bulk_request(live_search):
    """Bulk errors arrive in the body with a 200; they must still fail the sync."""
    good = {"id": str(uuid.uuid4()), "created_at": "2024-03-05 10:00:00"}
    bad = {"id": str(uuid.uuid4()), "created_at": "not a date"}

    assert live_search.index_isolates([good]) is True
    assert live_search.index_isolates([good, bad]) is False


def test_operations_on_a_missing_index_fail_cleanly(live_search, settings):
    from apps.search.backend import ElasticsearchBackend, SearchUnavailable

    # A name the cluster refuses outright (indices must be lowercase).
    broken = ElasticsearchBackend(index="Agari-Not-Valid")

    assert broken.ensure_index() is False
    assert broken.delete_by_query({"match_all": {}}) is False
    assert broken.index_isolates([{"id": "x"}]) is False
    # Item 404s mean "already gone", which is what a delete wants.
    assert broken.delete_documents(["x"]) is True
    with pytest.raises(SearchUnavailable, match="Search failed"):
        broken.search({"query": {"match_all": {}}})
    with pytest.raises(SearchUnavailable, match="Reading the index failed"):
        broken.fetch_documents(["x"])
    with pytest.raises(SearchUnavailable, match="Reading the index failed"):
        list(broken.iter_documents())


def test_deleting_documents_that_are_already_gone_succeeds(live_search):
    assert live_search.ensure_index() is True  # already there: left alone
    assert live_search.delete_documents([str(uuid.uuid4())]) is True
    assert live_search.delete_documents([]) is True
    assert live_search.fetch_documents([]) == {}


# ---------------------------------------------------------------------------
# operator reindex
# ---------------------------------------------------------------------------
def test_the_operator_reindex_fills_an_empty_index_in_pages(
    live_search, world, api, authenticate, system_admin
):
    live_search.client.delete_by_query(
        index=live_search.index, query={"match_all": {}}, refresh=True
    )
    authenticate(system_admin)

    first = api.post("/search/reindex?batch_size=6").json()
    second = api.post(f"/search/reindex?batch_size=6&offset={first['progress']['next_offset']}")

    assert (first["reindexed"], first["has_more"]) == (6, True)
    assert second.json()["reindexed"] == 4
    assert len(stored(live_search)) == 10
    # Documents already in the index are left as they are.
    again = api.post("/search/reindex?batch_size=20").json()
    assert (again["processed"], again["reindexed"]) == (10, 0)


def test_the_operator_reindex_reports_refused_documents(
    live_search, world, api, authenticate, system_admin, monkeypatch
):
    live_search.client.delete_by_query(
        index=live_search.index, query={"match_all": {}}, refresh=True
    )
    monkeypatch.setattr(type(live_search), "index_isolates", lambda self, docs: False)
    authenticate(system_admin)

    payload = api.post("/search/reindex?batch_size=3").json()

    assert payload["reindexed"] == 0
    assert len(payload["failures"]) == 3


def test_reindexing_one_submission_reports_a_refused_sync(
    live_search, world, api, authenticate, system_admin, monkeypatch
):
    monkeypatch.setattr(type(live_search), "delete_by_query", lambda self, query: False)
    authenticate(system_admin)

    response = api.post(f"/search/reindex/{world['public'].pk}")

    assert response.status_code == 503
    assert "Reindexing error" in response.json()["error"]

"""Search access control: who may query what, and what the filter admits.

Ported from the legacy suite's ``test_search.py`` access-control block. The
platform appends ``access_filter(user)`` to every query; these tests pin its
contents at the HTTP boundary — a caller must never be able to widen their own
visibility, and the open visibilities stay readable by everyone signed in.
"""

from __future__ import annotations

import pytest

from apps.core.enums import Privacy, SubmissionStatus
from apps.submissions.models import Submission
from tests.conftest import add_project_member

pytestmark = pytest.mark.django_db


def test_search_requires_authentication(api, search):
    response = api.post("/search/", {"query": {"match_all": {}}})

    assert response.status_code == 401


def test_reindex_requires_authentication(api):
    response = api.post("/search/reindex")

    assert response.status_code == 401


@pytest.mark.critical
def test_a_strangers_search_excludes_private_projects(
    api, authenticate, plain_user, project, search
):
    authenticate(plain_user)

    response = api.post("/search/", {"query": {"match_all": {}}})

    assert response.status_code == 200
    body = str(search.search_body)
    assert str(project.pk) not in body, "a private project must leave a stranger's filter"
    # Fails closed to published public documents: this query returns rows.
    access = search.search_body["query"]["bool"]["filter"]
    assert access == {
        "bool": {
            "filter": [
                {"term": {"status": "published"}},
                {"terms": {"submission_id": []}},
            ]
        }
    }


@pytest.mark.critical
def test_a_project_member_searches_their_private_project(
    api, authenticate, project_admin, project, search
):
    authenticate(project_admin)

    response = api.post("/search/", {"query": {"match_all": {}}})

    assert response.status_code == 200
    assert str(project.pk) in str(search.search_body)


@pytest.mark.critical
def test_an_org_manager_searches_the_projects_of_their_org(
    api, authenticate, org_owner, project, search
):
    authenticate(org_owner)

    response = api.post("/search/", {"query": {"match_all": {}}})

    assert response.status_code == 200
    assert str(project.pk) in str(search.search_body)


@pytest.mark.critical
def test_semi_private_records_stay_with_members_but_count_for_everyone(
    api, authenticate, plain_user, project, search
):
    """UAT RBAC-06: semi-private rows are for members; aggregations (the
    dashboard) include semi-private data for everyone."""
    project.privacy = Privacy.SEMI_PRIVATE
    project.save(update_fields=["privacy"])
    published = Submission.objects.create(
        project=project, submission_name="Done", status=SubmissionStatus.PUBLISHED
    )
    authenticate(plain_user)

    api.post("/search/", {"query": {"match_all": {}}})
    assert str(published.pk) not in str(search.search_body), "a row query"

    api.post("/search/", {"size": 0, "aggs": {"c": {"terms": {"field": "country"}}}})
    assert str(published.pk) in str(search.search_body), "an aggregation-only query"

    api.post(
        "/search/",
        {"size": 0, "aggs": {"c": {"terms": {"field": "x"}, "aggs": {"h": {"top_hits": {}}}}}},
    )
    assert str(published.pk) not in str(search.search_body), "top_hits returns rows"


@pytest.mark.critical
def test_a_contributor_searches_their_own_drafts_only(
    api, authenticate, project, user_factory, search
):
    """The submission page reads a draft's isolates through search, so a
    contributor's own drafts are admitted by submission; other people's drafts
    and the project's drafts as a whole are not (UAT SUBM-06)."""
    contributor = user_factory("contrib@example.org")
    add_project_member(project, contributor, "project-contributor")
    other = user_factory("other@example.org")
    add_project_member(project, other, "project-contributor")
    mine = Submission.objects.create(project=project, submission_name="Mine", user=contributor)
    theirs = Submission.objects.create(project=project, submission_name="Theirs", user=other)
    published = Submission.objects.create(
        project=project,
        submission_name="Done",
        user=contributor,
        status=SubmissionStatus.PUBLISHED,
    )
    authenticate(contributor)

    api.post("/search/", {"query": {"match_all": {}}})

    should = search.search_body["query"]["bool"]["filter"]["bool"]["should"]
    drafts, published_clause = should
    assert drafts == {"terms": {"submission_id": [str(mine.pk)]}}
    assert str(theirs.pk) not in str(search.search_body)
    assert str(published.pk) in str(published_clause), "published rows come through here"


@pytest.mark.critical
def test_a_viewer_gets_no_draft_clause(api, authenticate, project, user_factory, search):
    viewer = user_factory("viewer@example.org")
    add_project_member(project, viewer, "project-viewer")
    draft = Submission.objects.create(project=project, submission_name="Old", user=viewer)
    authenticate(viewer)

    api.post("/search/", {"query": {"match_all": {}}})

    assert str(draft.pk) not in str(search.search_body)


def test_the_access_filter_joins_a_callers_bool_query(
    api, authenticate, plain_user, project, search
):
    """A pre-existing bool query keeps its filters and gains the access filter."""
    authenticate(plain_user)

    response = api.post(
        "/search/", {"query": {"bool": {"filter": [{"term": {"isolate_id": "ISO-1"}}]}}}
    )

    assert response.status_code == 200
    filters = search.search_body["query"]["bool"]["filter"]
    assert {"term": {"isolate_id": "ISO-1"}} in filters
    assert len(filters) == 2, "the client's filter stays, the access filter is appended"
    assert str(project.pk) not in str(filters[-1])

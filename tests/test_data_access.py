"""Who may read project data: projects, submissions, isolates, search, downloads.

Regression tests for the second security review:

* **project visibility** — an ``org-partial`` membership (added automatically
  when someone accepts a project invite) and a stale ``primary_organisation``
  showed every private project of the organisation;
* **4** — ``POST /download/isolates`` served any published isolate, private
  projects included, to anyone signed in;
* **5** — unpublished submissions and isolates (validated, error, ...) were
  visible to anyone who could see the project, and search returned unpublished
  documents;
* **6** — the search body is a pass-through, and Elasticsearch features such as
  a ``global`` aggregation read past the access filter;
* **7** — an email change was confirmed from the *old* mailbox (or not at all,
  through the profile edit), so anyone could claim an address they do not own.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import pytest

from apps.accounts.models import User
from apps.core.enums import IsolateStatus, OrgRole, Privacy, ProjectRole, SubmissionStatus
from apps.projects.models import Project
from apps.search.views import access_filter
from apps.submissions.models import Isolate, Submission
from tests.conftest import add_org_member, add_project_member

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _project(organisation, pathogen, name: str, privacy: str) -> Project:
    return Project.objects.create(
        name=name, organisation=organisation, pathogen=pathogen, privacy=privacy
    )


def _submission(project: Project, status: str, *isolate_statuses: str) -> Submission:
    submission = Submission.objects.create(
        project=project, submission_name=f"{project.name} {status}", status=status
    )
    for row, isolate_status in enumerate(isolate_statuses, start=1):
        Isolate.objects.create(
            submission=submission,
            tsv_row=row,
            isolate_id=f"{project.name}-{row}",
            isolate_data={"isolate_id": f"{project.name}-{row}"},
            object_id=uuid.uuid4(),
            status=isolate_status,
        )
    return submission


def _project_names(response) -> set[str]:
    body = response.json()
    rows = body.get("projects") or body.get("results") or body.get("data") or []
    return {row["name"] for row in rows}


def _matches(clause: dict[str, Any], doc: dict[str, Any]) -> bool:
    """Evaluate the subset of the query DSL ``access_filter`` emits."""
    ((kind, body),) = clause.items()
    if kind == "term":
        ((field, value),) = body.items()
        return doc.get(field) == value
    if kind == "terms":
        ((field, values),) = body.items()
        return doc.get(field) in values
    if kind == "bool":
        filters = body.get("filter", [])
        filters = filters if isinstance(filters, list) else [filters]
        should = body.get("should", [])
        ok = all(_matches(f, doc) for f in filters)
        if should:
            needed = body.get("minimum_should_match", 1)
            ok = ok and sum(_matches(s, doc) for s in should) >= needed
        return ok
    raise AssertionError(f"unexpected clause {kind}")


@pytest.fixture
def private_b(organisation, pathogen) -> Project:
    """A second private project of the same organisation."""
    return _project(organisation, pathogen, "Private B", Privacy.PRIVATE)


@pytest.fixture
def partial_member(project, organisation, user_factory) -> User:
    """Invited to ``project`` only — the invite added an org-partial membership."""
    user = user_factory("partial@example.org")
    add_project_member(project, user, ProjectRole.VIEWER)
    add_org_member(organisation, user, OrgRole.PARTIAL)
    user.primary_organisation = organisation
    user.save(update_fields=["primary_organisation"])
    return user


# ---------------------------------------------------------------------------
# project visibility
# ---------------------------------------------------------------------------
@pytest.mark.critical
def test_a_partial_member_sees_only_the_projects_they_were_invited_to(
    api, authenticate, project, private_b, partial_member
):
    authenticate(partial_member)

    names = _project_names(api.get("/projects/?limit=100"))

    assert project.name in names
    assert private_b.name not in names
    assert api.get(f"/projects/{private_b.pk}").status_code in (403, 404)
    assert api.get(f"/projects/{project.pk}").status_code == 200


@pytest.mark.critical
def test_a_removed_member_loses_the_organisations_private_projects(
    api, authenticate, organisation, project, user_factory
):
    """``primary_organisation`` outlives the membership; it must not grant access."""
    former = user_factory("former@example.org")
    membership = add_org_member(organisation, former, OrgRole.VIEWER)
    former.primary_organisation = organisation
    former.save(update_fields=["primary_organisation"])
    from django.utils import timezone

    membership.deleted_at = timezone.now()
    membership.save(update_fields=["deleted_at"])
    authenticate(former)

    assert project.name not in _project_names(api.get("/projects/?limit=100"))
    assert api.get(f"/projects/{project.pk}").status_code in (403, 404)


@pytest.mark.parametrize(
    "role", [OrgRole.VIEWER, OrgRole.CONTRIBUTOR, OrgRole.ADMIN, OrgRole.OWNER]
)
def test_a_full_org_member_still_sees_every_private_project(
    api, authenticate, organisation, project, private_b, user_factory, role
):
    user = user_factory(f"{role}@example.org")
    add_org_member(organisation, user, role)
    authenticate(user)

    names = _project_names(api.get("/projects/?limit=100"))

    assert {project.name, private_b.name} <= names


# ---------------------------------------------------------------------------
# 4. /download/isolates
# ---------------------------------------------------------------------------
@pytest.fixture
def published(project) -> Submission:
    return _submission(project, SubmissionStatus.PUBLISHED, IsolateStatus.PUBLISHED)


def _ids(submission: Submission) -> list[str]:
    return [str(pk) for pk in submission.isolates.values_list("pk", flat=True)]


@pytest.mark.critical
def test_a_stranger_cannot_download_a_private_projects_isolates(
    api, authenticate, plain_user, published, object_store
):
    authenticate(plain_user)

    response = api.post("/download/isolates", {"isolates": _ids(published)}, format="json")

    assert response.status_code == 404
    assert "tsv_data" not in response.json()


@pytest.mark.critical
def test_a_partial_member_cannot_download_another_private_project(
    api, authenticate, private_b, partial_member, object_store
):
    other = _submission(private_b, SubmissionStatus.PUBLISHED, IsolateStatus.PUBLISHED)
    authenticate(partial_member)

    response = api.post("/download/isolates", {"isolates": _ids(other)}, format="json")

    assert response.status_code == 404


@pytest.mark.critical
def test_a_member_downloads_their_projects_isolates(
    api, authenticate, project_admin, published, object_store
):
    authenticate(project_admin)

    response = api.post("/download/isolates", {"isolates": _ids(published)}, format="json")

    assert response.status_code == 200
    assert len(response.json()["download_links"]) == 1


@pytest.mark.critical
def test_anyone_signed_in_downloads_a_public_projects_isolates(
    api, authenticate, plain_user, project, published, object_store
):
    project.privacy = Privacy.PUBLIC
    project.save(update_fields=["privacy"])
    authenticate(plain_user)

    response = api.post("/download/isolates", {"isolates": _ids(published)}, format="json")

    assert response.status_code == 200


@pytest.mark.critical
def test_a_mixed_request_returns_only_what_the_caller_may_read(
    api, authenticate, plain_user, organisation, pathogen, published, object_store
):
    public = _project(organisation, pathogen, "Open", Privacy.PUBLIC)
    open_submission = _submission(public, SubmissionStatus.PUBLISHED, IsolateStatus.PUBLISHED)
    authenticate(plain_user)

    response = api.post(
        "/download/isolates",
        {"isolates": _ids(published) + _ids(open_submission)},
        format="json",
    )

    assert response.status_code == 200
    assert {link["project_id"] for link in response.json()["download_links"]} == {str(public.pk)}


# ---------------------------------------------------------------------------
# 5. unpublished data
# ---------------------------------------------------------------------------
@pytest.fixture
def public_project(project) -> Project:
    project.privacy = Privacy.PUBLIC
    project.save(update_fields=["privacy"])
    return project


@pytest.mark.parametrize(
    "status",
    [
        SubmissionStatus.DRAFT,
        SubmissionStatus.VALIDATING,
        SubmissionStatus.VALIDATED,
        SubmissionStatus.ERROR,
        SubmissionStatus.FINALISED,
    ],
)
def test_a_non_member_sees_no_unpublished_submission(
    api, authenticate, plain_user, public_project, status
):
    hidden = _submission(public_project, status, IsolateStatus.VALIDATED)
    base = f"/projects/{public_project.pk}"
    authenticate(plain_user)

    listed = api.get(f"{base}/submissions").json()["submissions"]
    assert str(hidden.pk) not in {row["id"] for row in listed}
    assert api.get(f"{base}/submissions/{hidden.pk}").status_code == 404
    isolates = api.get(f"{base}/submissions/{hidden.pk}/isolates")
    assert isolates.status_code != 200 or isolates.json()["isolates"] == []
    pk = hidden.isolates.get().pk
    assert api.get(f"{base}/submissions/{hidden.pk}/isolates/{pk}").status_code == 404


@pytest.mark.critical
def test_a_non_member_sees_only_the_published_isolates_of_a_published_submission(
    api, authenticate, plain_user, public_project
):
    mixed = _submission(
        public_project,
        SubmissionStatus.PUBLISHED,
        IsolateStatus.PUBLISHED,
        IsolateStatus.ERROR,
    )
    base = f"/projects/{public_project.pk}/submissions/{mixed.pk}/isolates"
    authenticate(plain_user)

    rows = api.get(base).json()["isolates"]
    assert [row["status"] for row in rows] == [IsolateStatus.PUBLISHED]
    error_pk = mixed.isolates.get(status=IsolateStatus.ERROR).pk
    assert api.get(f"{base}/{error_pk}").status_code == 404


def test_project_members_still_see_unpublished_work(api, authenticate, project_admin, project):
    validated = _submission(project, SubmissionStatus.VALIDATED, IsolateStatus.VALIDATED)
    base = f"/projects/{project.pk}"
    authenticate(project_admin)

    listed = api.get(f"{base}/submissions").json()["submissions"]
    assert str(validated.pk) in {row["id"] for row in listed}
    assert api.get(f"{base}/submissions/{validated.pk}").status_code == 200
    assert len(api.get(f"{base}/submissions/{validated.pk}/isolates").json()["isolates"]) == 1


def _doc(submission: Submission, status: str | None = None) -> dict[str, Any]:
    """A search document of ``submission``, as the index would hold it.

    ``visibility`` is deliberately wrong: the filter must not read it.
    """
    return {
        "project_id": str(submission.project_id),
        "submission_id": str(submission.pk),
        "visibility": "public",
        "status": status or submission.status,
    }


@pytest.mark.critical
def test_search_admits_only_published_documents_to_outsiders(
    plain_user, organisation, pathogen, project
):
    public = _submission(
        _project(organisation, pathogen, "Open", Privacy.PUBLIC), SubmissionStatus.PUBLISHED
    )
    public_draft = _submission(public.project, SubmissionStatus.VALIDATED)
    semi = _submission(
        _project(organisation, pathogen, "Semi", Privacy.SEMI_PRIVATE), SubmissionStatus.PUBLISHED
    )
    semi_draft = _submission(semi.project, SubmissionStatus.VALIDATED)
    private = _submission(project, SubmissionStatus.PUBLISHED)
    rule = access_filter(plain_user)
    counts = access_filter(plain_user, rows=False)

    assert _matches(rule, _doc(public))
    assert not _matches(rule, _doc(semi)), "semi-private rows: members only"
    assert _matches(counts, _doc(semi)), "but they count in aggregations"
    assert not _matches(counts, _doc(semi_draft))
    assert not _matches(rule, _doc(public_draft))
    assert not _matches(rule, _doc(public, "error")), "a row left out of a publish"
    assert not _matches(rule, _doc(private))
    # The index is not trusted: a draft whose document still says "published"
    # (an unpublish the index has not caught up with) stays hidden.
    assert not _matches(rule, _doc(public_draft, "published"))


def test_search_admits_unpublished_documents_to_the_people_who_run_the_project(
    project_admin, org_owner, organisation, pathogen, project, user_factory
):
    public = _project(organisation, pathogen, "Open", Privacy.PUBLIC)
    draft = _submission(project, SubmissionStatus.VALIDATED)
    published = _submission(project, SubmissionStatus.PUBLISHED)
    elsewhere = _submission(public, SubmissionStatus.VALIDATED)
    viewer = user_factory("org-viewer@example.org")
    add_org_member(organisation, viewer, OrgRole.VIEWER)

    for runner in (project_admin, org_owner):
        assert _matches(access_filter(runner), _doc(draft))
    # An org viewer reads the organisation's published data, not its drafts.
    assert _matches(access_filter(viewer), _doc(published))
    assert not _matches(access_filter(viewer), _doc(draft))
    # A project admin elsewhere gains nothing on another project's drafts.
    assert not _matches(access_filter(project_admin), _doc(elsewhere))


def test_search_follows_the_database_not_the_index(
    plain_user, project_admin, organisation, pathogen, project
):
    """Unpublish, privacy and deletion take effect on the next query, whatever
    the index still says."""
    open_project = _project(organisation, pathogen, "Open", Privacy.PUBLIC)
    submission = _submission(open_project, SubmissionStatus.PUBLISHED)
    stale = _doc(submission)  # what the index holds until a sync lands
    assert _matches(access_filter(plain_user), stale)

    Submission.objects.filter(pk=submission.pk).update(status=SubmissionStatus.VALIDATED)
    assert not _matches(access_filter(plain_user), stale), "unpublished"

    Submission.objects.filter(pk=submission.pk).update(status=SubmissionStatus.PUBLISHED)
    Project.objects.filter(pk=open_project.pk).update(privacy=Privacy.PRIVATE)
    assert not _matches(access_filter(plain_user), stale), "made private"

    Project.objects.filter(pk=open_project.pk).update(privacy=Privacy.PUBLIC)
    open_project.refresh_from_db()
    open_project.delete()
    assert not _matches(access_filter(plain_user), stale), "project soft-deleted"

    draft = _submission(project, SubmissionStatus.VALIDATED)
    assert _matches(access_filter(project_admin), _doc(draft))
    project.delete()
    assert not _matches(access_filter(project_admin), _doc(draft)), "admin of a deleted project"

    other = _project(organisation, pathogen, "Other", Privacy.PUBLIC)
    gone = _doc(_submission(other, SubmissionStatus.PUBLISHED))
    assert _matches(access_filter(plain_user), gone)
    Submission.objects.filter(pk=gone["submission_id"]).delete()
    assert not _matches(access_filter(plain_user), gone), "submission deleted"


# ---------------------------------------------------------------------------
# 6. search bodies that read past the access filter
# ---------------------------------------------------------------------------
REJECTED = {
    "global aggregation": {
        "size": 0,
        "aggs": {"all": {"global": {}, "aggs": {"d": {"top_hits": {"size": 100}}}}},
    },
    "nested global aggregation": {
        "size": 0,
        "aggs": {"a": {"terms": {"field": "x"}, "aggs": {"b": {"global": {}}}}},
    },
    "min_doc_count 0": {"aggs": {"p": {"terms": {"field": "project_name", "min_doc_count": 0}}}},
    "significant terms": {"aggs": {"p": {"significant_terms": {"field": "project_name"}}}},
    "script field": {"script_fields": {"x": {"script": "doc['a']"}}},
    "script in a query": {"query": {"script": {"script": "true"}}},
    "suggester": {"suggest": {"s": {"text": "a", "term": {"field": "project_name"}}}},
    "runtime mappings": {"runtime_mappings": {"x": {"type": "keyword"}}},
    "terms lookup": {
        "query": {"terms": {"project_id": {"index": "users", "id": "1", "path": "p"}}}
    },
    "unknown option": {"profile": True},
}


@pytest.mark.parametrize("body", REJECTED.values(), ids=REJECTED.keys())
@pytest.mark.parametrize("path", ["/search/", "/download/query"])
def test_bodies_that_bypass_the_filter_are_refused(
    api, authenticate, plain_user, search, body, path
):
    authenticate(plain_user)

    response = api.post(path, body, format="json")

    assert response.status_code == 400
    assert search.search_body is None, "nothing may reach Elasticsearch"


SPA_BODIES = {
    "table page": {
        "from": 0,
        "size": 25,
        "track_total_hits": True,
        "sort": [{"sample_collection_date": {"order": "desc"}}],
        "_source": ["isolate_id"],
        "query": {"bool": {"must": [{"term": {"status.keyword": "published"}}]}},
    },
    "bucket counts": {
        "size": 0,
        "aggs": {"kenya": {"filter": {"bool": {"must": [{"match_all": {}}]}}}},
    },
    "facet values": {"size": 0, "aggs": {"country": {"terms": {"field": "c.keyword", "size": 50}}}},
    "bounds": {"size": 0, "aggs": {"age": {"stats": {"field": "host_age"}}}},
    "dashboard": {
        "size": 0,
        "query": {"bool": {"must": [{"term": {"status.keyword": "published"}}]}},
        "aggs": {
            "dash": {
                "composite": {
                    "size": 500,
                    "sources": [
                        {
                            "m": {
                                "date_histogram": {
                                    "field": "sample_collection_date",
                                    "calendar_interval": "month",
                                    "missing_bucket": True,
                                }
                            }
                        },
                        {"c": {"terms": {"field": "country.keyword", "missing_bucket": True}}},
                    ],
                }
            }
        },
    },
}


@pytest.mark.parametrize("body", SPA_BODIES.values(), ids=SPA_BODIES.keys())
def test_the_queries_the_spa_sends_still_work(api, authenticate, plain_user, search, body):
    authenticate(plain_user)

    response = api.post("/search/", body, format="json")

    assert response.status_code == 200, response.json()
    assert search.search_body is not None


# ---------------------------------------------------------------------------
# 7. email changes are confirmed from the new mailbox
# ---------------------------------------------------------------------------
def _token_in(message) -> str:
    match = re.search(r"token=([\w-]+)", message.body)
    assert match, message.body
    return match.group(1)


def test_editing_your_own_email_waits_for_the_new_mailbox(
    api, authenticate, plain_user, mailoutbox
):
    authenticate(plain_user)

    response = api.put(f"/users/{plain_user.pk}", {"email": "claimed@example.org", "bio": "hello"})

    assert response.status_code == 200
    assert response.json()["pending_email"] == "claimed@example.org"
    plain_user.refresh_from_db()
    assert plain_user.email == "plain@example.org", "nothing changes until confirmed"
    assert plain_user.bio == "hello", "the rest of the edit is saved"
    assert [m.to for m in mailoutbox] == [["claimed@example.org"]]

    confirmed = api.post(f"/invites/email/{_token_in(mailoutbox[0])}/confirm")

    assert confirmed.status_code == 200
    plain_user.refresh_from_db()
    assert plain_user.email == "claimed@example.org"


def test_resending_your_current_email_changes_nothing(api, authenticate, plain_user, mailoutbox):
    authenticate(plain_user)

    response = api.put(f"/users/{plain_user.pk}", {"email": "Plain@Example.org", "title": "Dr"})

    assert response.status_code == 200
    assert "pending_email" not in response.json()
    assert mailoutbox == []


def test_a_taken_or_invalid_address_is_refused(
    api, authenticate, plain_user, user_factory, mailoutbox
):
    user_factory("taken@example.org")
    authenticate(plain_user)

    taken = api.put(f"/users/{plain_user.pk}", {"email": "taken@example.org", "bio": "x"})
    assert taken.status_code == 400
    assert api.put(f"/users/{plain_user.pk}", {"email": "not-an-address"}).status_code == 400
    assert mailoutbox == []
    plain_user.refresh_from_db()
    assert plain_user.bio != "x", "a refused address saves nothing"


def test_the_email_change_endpoint_refuses_a_malformed_address(
    api, authenticate, plain_user, mailoutbox
):
    """UAT PROF-01: an invalid address is refused, not sent and failed."""
    authenticate(plain_user)

    response = api.put("/users/email", {"new_email": "not-an-email-at-all"})

    assert response.status_code == 400
    assert response.json()["error"] == "Enter a valid email address."
    assert mailoutbox == []

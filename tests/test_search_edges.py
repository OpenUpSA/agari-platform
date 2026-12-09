"""Search request shapes the access tests do not send."""

from __future__ import annotations

import pytest

from apps.search.views import (
    QueryNotAllowed,
    apply_access_filter,
    returns_rows,
    validate_client_query,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("body", "rows"),
    [
        ({"size": "lots"}, True),  # Elasticsearch decides; assume rows
        ({"size": 0, "aggs": {"meta": "x", "top": {"top_hits": {}}}}, True),
        ({"size": 0, "aggs": {"nested": {"terms": {}, "aggs": {"t": {"top_hits": {}}}}}}, True),
        ({"size": 0, "aggs": {"count": {"value_count": {"field": "id"}}}}, False),
        ({"size": 0, "aggs": []}, False),
    ],
)
def test_returns_rows(body, rows):
    assert returns_rows(body) is rows


@pytest.mark.parametrize("aggs", [[], {"by_country": 1}])
def test_aggregations_must_be_objects(aggs):
    with pytest.raises(QueryNotAllowed, match="must be an object"):
        validate_client_query({"size": 0, "aggs": aggs})


def test_a_single_filter_object_joins_the_access_filter(plain_user):
    body = apply_access_filter(
        {"query": {"bool": {"filter": {"term": {"country": "Kenya"}}}}}, plain_user
    )

    filters = body["query"]["bool"]["filter"]
    assert filters[0] == {"term": {"country": "Kenya"}}
    assert len(filters) == 2


def test_a_json_array_is_not_a_query(api, authenticate, plain_user, search):
    authenticate(plain_user)

    response = api.post("/search/", [{"query": {}}], format="json")

    assert response.status_code == 400
    assert response.json() == {"error": "Invalid query body"}


def test_the_reindex_indexes_everything_when_the_index_cannot_be_read(
    api, authenticate, system_admin, search, monkeypatch
):
    from apps.search.backend import ElasticsearchBackend, SearchUnavailable

    def unreadable(self, ids):
        raise SearchUnavailable("index closed")

    monkeypatch.setattr(ElasticsearchBackend, "fetch_documents", unreadable)
    authenticate(system_admin)

    response = api.post("/search/reindex")

    assert response.status_code == 200

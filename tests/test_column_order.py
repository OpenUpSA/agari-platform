"""Column order survives Postgres ``jsonb``, which sorts object keys.

Before ``x-column-order``, a downloaded TSV took its columns from the stored
row's key order. That is insertion order on SQLite but key-length order on
Postgres, so production downloads came out shuffled.
"""

from __future__ import annotations

import pytest

from apps.pathogens.models import COLUMN_ORDER_KEY, Schema, column_order, with_column_order
from apps.submissions.views import _build_tsv

pytestmark = pytest.mark.django_db

PROPERTIES = {"isolate_id": {}, "sample_collection_date": {}, "fasta_file_name": {}, "x": {}}


def test_the_order_is_recorded_from_the_document():
    document = with_column_order({"properties": PROPERTIES})

    assert document[COLUMN_ORDER_KEY] == [
        "isolate_id",
        "sample_collection_date",
        "fasta_file_name",
        "x",
    ]


def test_a_recorded_order_wins_over_shuffled_keys():
    """What a schema read back from jsonb looks like: keys sorted, order kept."""
    shuffled = {"x": {}, "isolate_id": {}, "fasta_file_name": {}, "sample_collection_date": {}}
    stored = {
        "properties": shuffled,
        COLUMN_ORDER_KEY: ["isolate_id", "sample_collection_date", "fasta_file_name", "x"],
    }

    assert column_order(stored) == ["isolate_id", "sample_collection_date", "fasta_file_name", "x"]


def test_removed_properties_drop_out_and_new_ones_are_appended():
    stored = {"properties": {"b": {}, "c": {}}, COLUMN_ORDER_KEY: ["a", "b", "b"]}

    assert column_order(stored) == ["b", "c"]


@pytest.mark.parametrize("document", [None, {}, {"properties": "nope"}, "text"])
def test_documents_without_properties_are_left_alone(document):
    assert with_column_order(document) == document
    assert column_order(document if isinstance(document, dict) else None) == []


def test_the_order_survives_a_database_round_trip(pathogen):
    schema = Schema.objects.create(
        pathogen=pathogen, name="ordered", schema={"type": "object", "properties": PROPERTIES}
    )
    schema.refresh_from_db()

    assert column_order(schema.schema) == list(PROPERTIES)


def test_tsv_columns_follow_the_schema_then_the_rows():
    rows = [{"x": 1, "fasta_file_name": "a.fa", "isolate_id": "I1", "extra": "e"}, {"late": 2}]

    header = _build_tsv(rows, columns=list(PROPERTIES)).split("\n")[0].split("\t")

    assert header == ["isolate_id", "fasta_file_name", "x", "extra", "late"]

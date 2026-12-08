"""Small pure helpers: error unwrapping, JSON encoding, bucket keys."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest

from apps.core.renderers import AgariJSONEncoder
from apps.core.utils import first_error_message
from apps.storage.keys import object_key, object_key_is_valid


@pytest.mark.parametrize(
    ("errors", "message"),
    [
        ({"name": ["Name is required"]}, "Name is required"),
        ({"a": None, "b": {"c": ("Nested",)}}, "Nested"),
        ({}, "Validation failed"),
        ([None, "Second"], "Second"),
        ([], "Validation failed"),
        (None, ""),
        (42, "42"),
    ],
)
def test_first_error_message(errors, message):
    assert first_error_message(errors) == message


def test_the_encoder_formats_dates_numbers_and_ids():
    object_id = uuid.uuid4()
    encoded = json.dumps(
        {
            "at": datetime(2024, 3, 5, 14, 30, 1),
            "on": date(2024, 3, 5),
            "amount": Decimal("1.5"),
            "id": object_id,
        },
        cls=AgariJSONEncoder,
    )

    assert json.loads(encoded) == {
        "at": "2024-03-05 14:30:01",
        "on": "2024-03-05",
        "amount": 1.5,
        "id": str(object_id),
    }
    with pytest.raises(TypeError):
        json.dumps({1, 2}, cls=AgariJSONEncoder)


def test_object_keys_are_bare_uuids():
    object_id = uuid.uuid4()

    assert object_key(object_id) == str(object_id)
    with pytest.raises(ValueError):
        object_key(None)


@pytest.mark.parametrize(
    "key",
    [None, "", "../etc/passwd", "a/b", "x" * 300, "not-a-uuid", str(uuid.uuid4()).upper(), 7],
)
def test_keys_that_are_not_canonical_uuids_are_refused(key):
    assert object_key_is_valid(key) is False


def test_a_canonical_uuid_key_is_accepted():
    assert object_key_is_valid(str(uuid.uuid4()))

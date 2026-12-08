"""TSV parsing rules (``apps.submissions.tsv``), ported from the legacy pandas
reader. Each case is one rule from the module docstring."""

from __future__ import annotations

import pytest

from apps.submissions.tsv import TsvParseError, read_rows, tsv_to_json

DATE = {"type": "string", "format": "date"}


def convert(value: str, field: dict, *, column: str = "f") -> object:
    """``value`` in a one-column file whose ``column`` is declared as ``field``."""
    (row,) = tsv_to_json(f"{column}\tother\n{value}\tx\n", {"properties": {column: field}})
    return row[column]


@pytest.mark.parametrize(
    ("value", "field", "expected"),
    [
        # arrays: x-split-regex, else a comma; empty segments dropped
        ("a, b,,c", {"type": "array"}, ["a", "b", "c"]),
        ("a;b ; c", {"type": "array", "x-split-regex": r"\s*;\s*"}, ["a", "b", "c"]),
        ("a,b", {"type": "array", "x-split-regex": "("}, ["a", "b"]),  # bad regex
        ("", {"type": "array"}, []),
        # numbers: int or float when they parse, else the raw text
        ("42", {"type": "number"}, 42),
        (" 4.5 ", {"type": "number"}, 4.5),
        ("about 3", {"type": "number"}, "about 3"),
        ("", {"type": "number"}, None),
        # strings: blank dates are None, other blank strings ""
        ("2024-01-02", DATE, "2024-01-02"),
        ("", DATE, None),
        ("NA", {"type": "string"}, "NA"),  # "NA" stays literal
        ("", {"type": "string"}, ""),
        ("   ", {"type": "string"}, ""),  # whitespace-only counts as blank
        # other types: raw text, blank → None
        ("true", {"type": "boolean"}, "true"),
        ("", {"type": "boolean"}, None),
    ],
)
def test_declared_columns_follow_their_type(value, field, expected):
    assert convert(value, field) == expected


ONE_OF = {
    "oneOf": [
        {"type": "string", "maxLength": 0},
        {"type": "number"},
        {"type": "string", "enum": ["Unknown", "Not collected"]},
        {"type": "array"},
    ],
    "x-split-regex": r"\s*\|\s*",
}


@pytest.mark.parametrize(
    ("value", "field", "expected"),
    [
        ("12", ONE_OF, 12),
        ("1.5", ONE_OF, 1.5),
        ("a | b", ONE_OF, ["a", "b"]),
        ("Unknown", {"oneOf": [{"type": "string", "enum": ["Unknown"]}]}, "Unknown"),
        ("free text", {"oneOf": [{"type": "number"}]}, "free text"),
        ("", ONE_OF, ""),
        ("", {"oneOf": [{"type": "number"}, DATE]}, None),  # a date option → None
        (",", {"oneOf": [{"type": "array"}]}, ","),  # nothing to split → the text
    ],
)
def test_one_of_columns_take_the_first_option_that_fits(value, field, expected):
    assert convert(value, field) == expected


def test_undeclared_columns_pass_through_as_text():
    (row,) = tsv_to_json("declared\textra\tempty\n1\tNaN\t\n", {"properties": {}})

    assert row == {"declared": "1", "extra": "NaN", "empty": None}


def test_no_schema_at_all():
    assert tsv_to_json("a\n1\n", None) == [{"a": "1"}]


def test_line_endings_bom_blank_rows_short_rows_and_blank_headers():
    text = "﻿a\t\tb\r\n1\tskipped\t2\r\n\r\n\t\t\n3\n"

    assert read_rows(text) == [{"a": "1", "b": "2"}, {"a": "3", "b": ""}]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "file is empty"),
        ("  \n\n", "file is empty"),
        ("\t\t\n1\t2\n", "header row is empty"),
        ("a\n" + "x" * 200_000 + "\n", "field larger than field limit"),
    ],
)
def test_unreadable_files_are_refused(text, message):
    with pytest.raises(TsvParseError, match=message):
        read_rows(text)


# ---------------------------------------------------------------------------
# apps.submissions.schemas
# ---------------------------------------------------------------------------
def test_a_projects_schema_must_resolve(db, project, pathogen):
    from apps.submissions.schemas import ValidationError, schema_for_project, validate_row

    assert schema_for_project(project)["type"] == "object"

    pathogen.schema = None
    pathogen.save(update_fields=["schema"])
    project.refresh_from_db()
    with pytest.raises(ValidationError, match="has no schema"):
        schema_for_project(project)

    project.pathogen = None
    with pytest.raises(ValidationError, match="has no pathogen"):
        schema_for_project(project)

    ok, errors = validate_row({"n": "x"}, 3, {"properties": {"n": {"type": "integer"}}})
    assert not ok
    assert errors[0]["row"] == 3 and errors[0]["field"] == "n"
    assert validate_row({}, 1, {"required": ["a"]})[1][0]["field"] == "root"
    assert validate_row({"n": 1}, 1, {}) == (True, None)

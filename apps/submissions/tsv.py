"""TSV → JSON conversion, driven by the project's pathogen schema.

Port of ``tsv_to_json_pandas`` from the legacy ``helpers.py``, with the standard
library's :mod:`csv` reader instead of pandas. The observable behaviour is the
same, which is what matters — every rule below comes from the original:

* fields are read as strings, only the *empty string* counts as missing (the
  legacy call passed ``keep_default_na=False, na_values=['']`` so ``"NA"`` and
  ``"NaN"`` stay literal);
* a leading space after a tab is skipped (``skipinitialspace=True``);
* ``array`` fields are split on ``x-split-regex``, else on a comma, and empty
  segments are dropped;
* ``number`` fields become ``int`` or ``float`` when they parse, else the raw
  string;
* ``string`` fields with ``"format": "date"`` become ``None`` when blank, all
  other string fields become ``""``;
* ``oneOf`` fields resolve to number, array (when an ``array`` option is
  present), matching ``enum`` value, or string, and to ``None``/``""`` when
  blank depending on whether one of the options is a date;
* columns that are not declared in the schema are passed through as raw strings
  (blank → ``None``).

One deliberate difference: a cell containing only whitespace counts as empty
here, where the legacy parser kept it verbatim. Every other rule is unchanged.

Dropping pandas is the only reason this file exists; a TSV of isolates is a
stream of small text rows, and the parsing rules are entirely schema-driven.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["TsvParseError", "clean_row", "tsv_to_json"]


class TsvParseError(ValueError):
    """Raised when the uploaded file cannot be read as TSV at all."""


_SPLIT_DEFAULT = r",\s*"


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _process_array_field(value: Any, split_regex: str | None = None) -> list[str]:
    if _is_blank(value) or not isinstance(value, str):
        return []
    value = value.strip()
    if not value:
        return []
    try:
        parts = re.split(split_regex, value) if split_regex else value.split(",")
    except re.error:
        parts = value.split(",")
    return [part.strip() for part in parts if part.strip()]


def _convert_to_number(value: Any) -> Any:
    if _is_blank(value) or not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    try:
        return float(value) if "." in value else int(value)
    except ValueError:
        return value


def _process_oneof_field(value: Any, field_schema: dict) -> Any:
    options = field_schema.get("oneOf", [])
    if _is_blank(value):
        for option in options:
            if option.get("type") == "string" and option.get("format") == "date":
                return None
        return ""

    if isinstance(value, str):
        value = value.strip()

    for option in options:
        if option.get("maxLength") == 0:
            continue

        option_type = option.get("type")

        if option_type == "number":
            try:
                return float(value) if "." in str(value) else int(value)
            except (ValueError, TypeError):
                continue

        if option_type == "array":
            split_values = _process_array_field(
                value, field_schema.get("x-split-regex", _SPLIT_DEFAULT)
            )
            if split_values:
                return split_values

        if "enum" in option and value in option["enum"]:
            return value

    return str(value) if value is not None else ""


def _coerce(value: Any, field_schema: dict) -> Any:
    if "oneOf" in field_schema:
        return _process_oneof_field(value, field_schema)

    field_type = field_schema.get("type")

    if field_type == "array":
        return _process_array_field(value, field_schema.get("x-split-regex"))
    if field_type == "number":
        return _convert_to_number(value)
    if field_type == "string":
        if field_schema.get("format") == "date":
            return value if not _is_blank(value) else None
        return value if not _is_blank(value) else ""
    # Every other type (boolean, object, integer without "format", ...) is left
    # as the raw string, with an empty field becoming None.
    return None if _is_blank(value) else value


def clean_row(row: dict[str, Any]) -> dict[str, Any]:
    """Blank cells become ``None``, as ``df.where(notnull)`` did."""
    return {key: _passthrough(value) for key, value in row.items()}


def _passthrough(value: Any) -> Any:
    """Raw string for a column the schema does not declare, blank → ``None``."""
    return None if _is_blank(value) else value


def read_rows(tsv_content: str) -> list[dict[str, str]]:
    """Parse the TSV into one dict per (non-empty) row."""
    text = tsv_content.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    if not text.strip():
        raise TsvParseError("Failed to parse TSV: file is empty")

    reader = csv.reader(io.StringIO(text), delimiter="\t", skipinitialspace=True)
    try:
        raw_rows = list(reader)
    except csv.Error as exc:
        raise TsvParseError(f"Failed to parse TSV: {exc}") from exc

    if not raw_rows:
        raise TsvParseError("Failed to parse TSV: file is empty")

    headers = [header.strip() for header in raw_rows[0]]
    if not any(headers):
        raise TsvParseError("Failed to parse TSV: header row is empty")

    rows: list[dict[str, str]] = []
    for raw in raw_rows[1:]:
        if not raw or all(cell == "" for cell in raw):
            continue
        row = {}
        for index, header in enumerate(headers):
            if not header:
                continue
            row[header] = raw[index] if index < len(raw) else ""
        rows.append(row)
    return rows


def tsv_to_json(tsv_content: str, schema: dict | None) -> list[dict[str, Any]]:
    """Convert TSV text to the list of ``isolate_data`` rows."""
    rows = read_rows(tsv_content)
    properties = (schema or {}).get("properties", {}) or {}

    converted: list[dict[str, Any]] = []
    for row in rows:
        converted.append(
            {
                column: _coerce(value, properties[column])
                if column in properties
                else _passthrough(value)
                for column, value in row.items()
            }
        )
    return converted

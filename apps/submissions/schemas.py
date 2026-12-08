"""JSON-Schema validation of an isolate row.

The legacy ``validate_against_schema`` used ``jsonschema``'s draft-7 validator and
returned a list of error objects built from the first four schema keywords the
frontend knows how to render (``x-hint``, ``description``, ...). The shape of
those objects is part of the API contract — ``GET .../validate2`` hands them
straight back — so it is reproduced exactly.
"""

from __future__ import annotations

import logging
from typing import Any

from jsonschema import Draft7Validator

logger = logging.getLogger(__name__)

__all__ = ["ValidationError", "schema_for_project", "validate_row"]


class ValidationError(RuntimeError):
    """The project's schema could not be resolved (missing project/pathogen/schema)."""


def schema_for_project(project) -> dict:
    """The JSON schema currently in force for a project."""
    pathogen = getattr(project, "pathogen", None)
    if pathogen is None:
        raise ValidationError(f"Project ID {getattr(project, 'pk', None)} has no pathogen")
    schema = pathogen.schema  # a nullable forward FK: None, never an exception
    if schema is None:
        raise ValidationError(f"Pathogen ID {pathogen.pk} has no schema")
    return schema.schema or {}


def validate_row(data: dict, row: int, schema: dict) -> tuple[bool, list[dict] | None]:
    """Validate one row; return ``(ok, errors)``.

    ``data`` is the parsed isolate data (post-typing), ``row`` the 1-based TSV row
    number reported to the user, ``schema`` the JSON schema document.
    """
    errors: list[dict[str, Any]] = []
    for error in Draft7Validator(schema).iter_errors(data):
        errors.append(
            {
                "row": row,
                "field": ".".join(str(part) for part in error.path) if error.path else "root",
                "invalid_value": error.instance,
                "x-hint": error.schema.get("x-hint", ""),
                "message": error.message,
                "description": error.schema.get("description", ""),
            }
        )

    if errors:
        return False, errors
    return True, None

"""Small helpers shared by the API apps."""

from __future__ import annotations

from typing import Any
from uuid import UUID


def first_error_message(errors: Any) -> str:
    """Return the first human-readable message from a DRF error structure.

    Validation responses answer with a single ``{"error": "<sentence>"}``
    string, and the DRF serializers here are written so their validation messages
    *are* those sentences (``"Pathogen name is required"``,
    ``"Invalid file encoding: utf-8"``, ...). This helper therefore unwraps to
    the innermost message without prefixing the field name.
    """
    if isinstance(errors, dict):
        for value in errors.values():
            message = first_error_message(value)
            if message:
                return message
        return "Validation failed"
    if isinstance(errors, (list, tuple)):
        for value in errors:
            message = first_error_message(value)
            if message:
                return message
        return "Validation failed"
    if errors is None:
        return ""
    return str(errors)


def parse_uuid(value: Any) -> UUID | None:
    """``value`` as a UUID, or ``None`` when it is missing or malformed.

    Ids from request bodies and query strings go through this before they reach
    a UUID column: Django raises on a malformed one, which would be a 500.
    ``filter(pk=None)`` matches nothing, so callers can pass the result straight
    to a lookup and answer "not found".
    """
    try:
        return UUID(str(value))
    except ValueError:
        return None

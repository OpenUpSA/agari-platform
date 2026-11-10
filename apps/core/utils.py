"""Small helpers shared by the API apps."""

from __future__ import annotations

from typing import Any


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


def coerce_bool(value: Any, *, default: bool = False) -> bool:
    """Interpret query-string booleans."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}

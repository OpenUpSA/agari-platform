"""Logging filters. Kept out of ``logging.py`` to avoid shadowing the stdlib module."""

from __future__ import annotations

import logging

from .middleware import get_current_request_id

__all__ = ["RequestIDFilter"]


class RequestIDFilter(logging.Filter):
    """Injects ``request_id`` into every log record so the formatter can emit it."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "request_id", None):
            record.request_id = get_current_request_id() or "-"
        return True

"""Writing activity-log rows.

The legacy ``log_event`` helper in ``helpers.py`` did this from 30-odd call
sites, each with its own ``log_type`` spelling. Every write now goes through
:func:`log_event`, and ``log_type`` values are documented in
:class:`apps.core.enums.ActivityType`.

Logging must never break a request, so failures are logged and swallowed — the
same behaviour the legacy helper had, but without the ``print``.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from django.utils import timezone

from apps.core.renderers import AgariJSONEncoder

from .models import ActivityLog

logger = logging.getLogger(__name__)

__all__ = ["log_event", "compact_isolate_error"]


def log_event(
    log_type: str,
    resource_id: UUID | str | None = None,
    payload: dict[str, Any] | None = None,
    *,
    user=None,
    **extra: Any,
) -> ActivityLog | None:
    """Append one row to the activity log.

    ``payload`` becomes the JSON body of ``log_entry``; ``user`` contributes the
    ``action_email`` / ``action_name`` keys the frontend renders next to the
    entry, exactly like the legacy ``user_info`` did.
    """
    entry: dict[str, Any] = dict(payload or {})
    if extra:
        entry.update(extra)

    if user is not None and getattr(user, "is_authenticated", False):
        entry["action_email"] = user.email
        entry["action_name"] = getattr(user, "full_name", "") or user.email

    try:
        return ActivityLog.objects.create(
            log_type=log_type,
            resource_id=resource_id,
            log_entry=json.dumps(entry, cls=AgariJSONEncoder) if entry else "{}",
        )
    except Exception:  # pragma: no cover - never break the caller
        logger.exception("Failed to write activity log entry %s", log_type)
        return None


def compact_isolate_error(isolate) -> dict[str, Any]:
    """The shape the frontend shows for a failed isolate."""
    return {
        "isolate_id": isolate.isolate_id,
        "row": isolate.tsv_row,
        "error": isolate.error,
        "seq_error": isolate.seq_error,
        "recorded_at": timezone.now(),
    }

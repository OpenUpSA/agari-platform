"""Exception types and the DRF exception handler.

The legacy API never used RFC 7807 payloads: every error is ``{"error": "..."}``
with an HTTP status from ``{400, 401, 403, 404, 409, 405, 500}``. Some endpoints
also attach a ``details`` block. The frontend reads ``error`` directly, so the
handler below normalises *everything* — DRF built-ins, Django's ``Http404`` and
unhandled exceptions — into that shape.
"""

from __future__ import annotations

import logging
from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from rest_framework import status
from rest_framework.exceptions import (
    APIException,
    NotAuthenticated,
    NotFound,
    PermissionDenied,
    ValidationError,
)
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from .middleware import get_current_request_id

logger = logging.getLogger(__name__)

__all__ = [
    "AgariAPIException",
    "Conflict",
    "Gone",
    "NoAuthorizationHeader",
    "PayloadPermissionDenied",
    "UnprocessableEntity",
    "agari_exception_handler",
]


class AgariAPIException(APIException):
    """Base class for AGARI's domain errors."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "Bad request"
    default_code = "bad_request"


class Conflict(AgariAPIException):
    """409 — e.g. a duplicate name or a stale concurrent update."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = "Conflict"
    default_code = "conflict"


class Gone(AgariAPIException):
    """410 — e.g. an expired invitation."""

    status_code = status.HTTP_410_GONE
    default_detail = "Gone"
    default_code = "gone"


class UnprocessableEntity(AgariAPIException):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    default_detail = "Unprocessable entity"
    default_code = "unprocessable_entity"


class NoAuthorizationHeader(NotAuthenticated):
    """401 with the legacy ``require_auth`` message."""

    default_detail = "No authorization header"
    default_code = "no_authorization_header"


class PayloadPermissionDenied(PermissionDenied):
    """403 whose JSON body is used verbatim.

    DRF coerces every leaf of an exception ``detail`` mapping into an
    :class:`~rest_framework.exceptions.ErrorDetail` — a ``str`` subclass — so the
    ``None``/``True`` values in a permission audit trail would reach the client as
    ``"None"``/``"True"``. The payload is therefore kept off ``detail`` and the
    handler returns it untouched.
    """

    def __init__(self, payload: dict[str, Any], code: str | None = None) -> None:
        self.payload = payload
        super().__init__(payload.get("error", "Permission denied"), code=code)


def _detail_to_payload(detail: Any) -> tuple[str, Any]:
    """Split a DRF ``detail`` into a human message and an optional errors block.

    A dict from our own code carries ``error`` (and optionally ``details``);
    everything else is DRF's ``{"detail": ...}`` shape, whose message the legacy
    client expects to find in ``error`` *and nowhere else*.
    """
    if isinstance(detail, dict):
        if "error" in detail:
            message = str(detail["error"])
            extras = {key: value for key, value in detail.items() if key != "error"}
            return (
                message,
                extras.get("details"),
            )
        if set(detail) == {"detail"} and isinstance(detail["detail"], str):
            return detail["detail"], None
        if isinstance(detail.get("detail"), str):
            return detail["detail"], {
                key: value for key, value in detail.items() if key != "detail"
            }
        return "Request failed", detail
    if isinstance(detail, list):
        return "; ".join(str(item) for item in detail), detail
    return str(detail), None


def agari_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    """DRF ``EXCEPTION_HANDLER`` producing the legacy ``{"error": ...}`` envelope."""
    # Translate Django's exceptions so the rest of the function only sees DRF ones.
    if isinstance(exc, Http404):
        exc = NotFound()
    elif isinstance(exc, DjangoPermissionDenied):
        exc = PermissionDenied()

    response = drf_exception_handler(exc, context)

    if response is None:
        # Unhandled: log with the request id so it can be traced in the log stack.
        request_id = get_current_request_id()
        logger.exception(
            "Unhandled exception in API view (request_id=%s)", request_id, exc_info=exc
        )
        payload: dict[str, Any] = {"error": "Internal server error"}
        if request_id:
            payload["request_id"] = request_id
        return Response(payload, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    if isinstance(exc, ValidationError):
        message, errors = _detail_to_payload(getattr(response, "data", {}))
        if not message or message == "Request failed":
            message = "Validation failed"
        payload = {"error": message}
        if errors is not None:
            payload["errors"] = errors
    else:
        # A payload exception already carries the exact body: use it verbatim so
        # booleans and nulls survive (DRF's ErrorDetail would stringify them).
        rich_payload = getattr(exc, "payload", None)
        if isinstance(rich_payload, dict):
            response.data = rich_payload
            return response
        message, details = _detail_to_payload(getattr(response, "data", response.data))
        payload = {"error": message}
        if details is not None:
            payload["details"] = details

    response.data = payload
    return response

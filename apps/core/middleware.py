"""Request-scoped middleware.

``RequestIDMiddleware`` accepts an inbound ``X-Request-ID`` (or mints one),
stores it in a ``ContextVar`` so logging and error payloads can reach it without
threading a request object through, and echoes it back on the response.

``SlashCompatMiddleware`` keeps the legacy Flask URLs working. Flask served the
collection routes at both ``/projects`` and ``/projects/``; Django's
``APPEND_SLASH`` cannot redirect a POST/PUT/PATCH without dropping the request
body, so the path is rewritten in place instead.
"""

from __future__ import annotations

import contextvars
import uuid
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse
from django.urls import is_valid_path

__all__ = ["RequestIDMiddleware", "SlashCompatMiddleware", "get_current_request_id"]

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")

REQUEST_ID_HEADER = "X-Request-ID"

#: Methods whose body would be lost by an HTTP redirect.
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def get_current_request_id() -> str:
    return _request_id.get()


class RequestIDMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request_id = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex
        token = _request_id.set(request_id)
        request.request_id = request_id  # type: ignore[attr-defined]
        try:
            response = self.get_response(request)
        finally:
            _request_id.reset(token)
        response[REQUEST_ID_HEADER] = request_id
        return response


class SlashCompatMiddleware:
    """Rewrite ``/projects`` to ``/projects/`` for body-carrying methods."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        path = request.path_info
        if request.method in _BODY_METHODS and not path.endswith("/"):
            candidate = f"{path}/"
            urlconf = getattr(request, "urlconf", None)
            if not is_valid_path(path, urlconf) and is_valid_path(candidate, urlconf):
                request.path_info = candidate
        return self.get_response(request)

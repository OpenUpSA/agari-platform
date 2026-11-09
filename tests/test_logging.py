"""Request correlation: the ``X-Request-ID`` header and the log lines that carry it.

Every response echoes an ``X-Request-ID`` (inbound value or a fresh one) and the
console formatter prints ``[request_id=…]`` on each line, so a user-visible error
can be traced to the exact log records that produced it.
"""

from __future__ import annotations

import logging

import pytest
from django.test import Client

from apps.core.log_filters import RequestIDFilter
from apps.core.middleware import REQUEST_ID_HEADER, _request_id, get_current_request_id

pytestmark = pytest.mark.django_db


def _record() -> logging.LogRecord:
    return logging.LogRecord("apps.test", logging.INFO, __file__, 1, "hello", (), None)


def test_filter_fills_the_placeholder_outside_a_request():
    record = _record()
    assert RequestIDFilter().filter(record) is True
    assert record.request_id == "-"


def test_filter_uses_the_active_request_id():
    token = _request_id.set("abc123")
    try:
        record = _record()
        RequestIDFilter().filter(record)
        assert record.request_id == "abc123"
        assert get_current_request_id() == "abc123"
    finally:
        _request_id.reset(token)


def test_filter_keeps_a_pre_set_request_id():
    record = _record()
    record.request_id = "explicit"
    RequestIDFilter().filter(record)
    assert record.request_id == "explicit"


def test_console_formatter_renders_the_request_id():
    formatter = logging.Formatter(
        "{levelname} {asctime} {name} [request_id={request_id}] {message}", style="{"
    )
    record = _record()
    RequestIDFilter().filter(record)
    line = formatter.format(record)
    assert "[request_id=-] hello" in line


def test_console_formatter_renders_the_real_id():
    formatter = logging.Formatter(
        "{levelname} {asctime} {name} [request_id={request_id}] {message}", style="{"
    )
    token = _request_id.set("trace-me")
    try:
        record = _record()
        RequestIDFilter().filter(record)
        assert "[request_id=trace-me]" in formatter.format(record)
    finally:
        _request_id.reset(token)


def test_logging_config_keeps_the_placeholder():
    """The configured formatter must reference ``request_id`` or the filter is dead code."""
    from django.conf import settings

    formatter = settings.LOGGING["formatters"]["simple"]["format"]
    assert "{request_id}" in formatter
    assert "request_id" in settings.LOGGING["handlers"]["console"]["filters"]


def test_response_echoes_an_inbound_request_id():
    response = Client().get("/info/health", headers={REQUEST_ID_HEADER: "user-supplied-id"})
    assert response.status_code == 200
    assert response[REQUEST_ID_HEADER] == "user-supplied-id"


def test_response_mints_a_request_id_when_absent():
    response = Client().get("/info/health")
    assert response[REQUEST_ID_HEADER]
    assert response[REQUEST_ID_HEADER] != "user-supplied-id"


def test_request_id_is_reset_after_the_request():
    Client().get("/info/health", headers={REQUEST_ID_HEADER: "scoped-id"})
    assert get_current_request_id() == ""

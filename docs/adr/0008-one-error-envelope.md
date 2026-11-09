# 8. One error envelope, JSON everywhere

* Status: accepted
* Date: 2025-01
* Scope: `apps/core/exceptions.py`, `apps/core/views.py`, `config/urls.py`,
  `tests/test_error_contract.py`

## Context

The legacy API answered every *view* with `{"error": "..."}` and a status from
`{400, 401, 403, 404, 405, 409, 500}`, sometimes with a `details` block. The
React client reads `error` directly, and its token-refresh flow keys off the
exact 401 body.

But the legacy service registered no error handlers at all, so anything that
never reached a view — an unmatched path, an unhandled exception — produced
Flask's **HTML** error page. A client that always parses JSON got a parse error
instead of a message, and the failure mode was invisible in development because
the debugger page looked like a real response.

## Decision

Every failure is JSON, including the ones Django handles outside a view.

* `agari_exception_handler` (DRF's `EXCEPTION_HANDLER`) normalises DRF built-ins,
  Django's `Http404`/`PermissionDenied` and unhandled exceptions into
  `{"error": ...}`, with `details` or `errors` only where the legacy body had
  one. DRF's own `{"detail": ...}` shape is flattened, because the client looks
  for `error` and nowhere else.
* `handler404` and `handler500` in the root URLconf return
  `{"error": "Not found"}` and `{"error": "Internal server error"}`. They must be
  module-level names in the **root** URLconf; a handler defined in an app's
  `urls.py` is silently ignored.
* `PayloadPermissionDenied` carries a pre-built `payload` dict that the handler
  returns verbatim. DRF coerces every leaf of an exception `detail` mapping into
  `ErrorDetail`, a `str` subclass, so the permission audit's `None` and `True`
  values would reach the client as `"None"` and `"True"`. The audit trail is
  machine-readable, so it is kept off `detail`.
* The 500 body carries `request_id`, and every response carries the same value in
  `X-Request-ID`. A crash report from a user is then one grep of the log stack.
* `tests/test_error_contract.py` freezes all of it: the exact 401 bodies, the
  public-route exemption, unmatched paths, bad UUIDs, method-not-allowed, the
  403 audit types, and a real 500.

## Consequences

* The frontend's error handling is uniform: parse JSON, read `error`. No branch
  for "the server sent HTML".
* Message *text* is not frozen where the legacy text came from a library. The
  status and the shape are; the wording of a bad-token message is a documented
  deviation ([deviations.md](../deviations.md) §2).
* A 500 in a test needs `api.raise_request_exception = False`, otherwise Django
  re-raises and the test sees the exception rather than the response. The
  contract test does this deliberately.
* `handler404` also catches paths that *look* like routes but are not, including
  `/projects/<uuid>/` with a trailing slash: routes are defined without one,
  exactly like Flask's `strict_slashes`, so the trailing-slash form is a 404 and
  not a redirect. That is legacy behaviour, and it is pinned by a test.
* The 500 handler is a last resort, not a place for logic. It cannot know what
  failed, so it says nothing beyond the request id.

## Alternatives considered

* **RFC 7807 problem details.** Rejected: the client does not read it, and
  changing the envelope is a frontend change.
* **Let DRF's default handler through.** Rejected: `{"detail": ...}` is not the
  legacy shape, and the frontend would show nothing useful.
* **A middleware that catches everything.** Rejected: it would duplicate what
  `handler500` already does, and it would swallow the exception before Django's
  logging sees it.
* **Stringify the audit trail to satisfy DRF.** Rejected: `"True"` is not a
  boolean, and a client comparing `checked === true` would break.
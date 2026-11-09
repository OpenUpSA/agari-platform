# 6. Unfold for the admin, DRF and drf-spectacular for the API

* Status: accepted
* Date: 2025-01
* Scope: `apps/core/schema.py`, `config/settings/base.py`, `config/urls.py`

## Context

The frontend is a separate application, but AGARI's operators also need a
back office: create users, invite them, toggle access, look at projects and
organisations, inspect jobs. Keycloak's admin console covered part of that role
for identity, and the legacy folio service had no admin UI at all — day-to-day
operations were done through the React app or with SQL.

The legacy service did publish Swagger for every route, and the Song/Score
integrations were built against it. Losing the documentation surface would be a
regression even though no code consumes it at runtime.

## Decision

**Unfold** provides the admin UI. It is a modern skin for the built-in Django
admin, so the back office is the stock `ModelAdmin` machinery — permissions,
`has_add_permission`, forms, inlines, history — and not a framework of its own.
The alternative, writing an admin on top of the API, would have produced a
second implementation of everything already there.

**Django REST Framework** serves the API. Every legacy route is ported as an
explicit `APIView` rather than a `ModelViewSet`: the response bodies, status
codes and quirks are part of the contract, and the React client is unchanged.
Serialisers document and validate input; the response bodies stay hand-built.

**drf-spectacular** generates the OpenAPI schema, with a project-local
`AgariAutoSchema`. drf-spectacular drops plain `APIView`s that expose no
serialiser, which is most of the codebase, so the schema would have omitted most
endpoints. `AgariAutoSchema` substitutes a placeholder body
(`LegacyBodySerializer`) instead, which keeps every operation in the document.
It also keeps path parameters in tokenised paths, otherwise the list and detail
routes of a resource collapse onto one operation id and the generated names end
in arbitrary numerals. Individual views can still be described precisely with
`@extend_schema` or a real `serializer_class`.

The document is served at `/api/schema/` with Swagger UI at `/docs/` and ReDoc
at `/redoc/`. They are gated by `AGARI_PUBLIC_DOCS`, which defaults to `DEBUG`:
the legacy service served Flask-RESTX's Swagger UI at `/docs/` with nothing
authenticating it, but an API listing every internal route is an information
disclosure, and the schema is a deployment-time decision rather than a code
change.

## Consequences

* The admin is Django's admin. Anything that can be done in a shell can be
  offered in the UI by adding a `ModelAdmin`, and Unfold is a dependency that can
  be swapped for plain `django.contrib.admin` by changing `INSTALLED_APPS`.
* RBAC and admin permissions are separate systems and must not be confused.
  Django's model permissions govern the back office; the AGARI permission
  registry governs the API (see ADR 0002). An operator without
  `system_admin_access` can still edit a project in the admin if a superuser
  grants it.
* The generated schema is a floor, not a contract: placeholder bodies mean the
  schema says `object` where a hand-written body could say more. Accuracy is
  opt-in per view, so documentation effort is spent where it matters.
* The schema is cheap to check but must never be the source of truth for
  compatibility. `docs/api-compatibility.md` is, and it cites the legacy code.

## Alternatives considered

* **Django admin as-is.** Functional, dated. Unfold costs one dependency over
  the built-in UI, and the back office is a first-class surface for operators.
* **A second frontend for administration.** Rejected; it would be a second
  application to build, secure and deploy, in a project whose goal is fewer
  moving parts.
* **`drf-spectacular-sidecar` in the app.** Rejected; serving the schema from
  the service keeps it in step with the deployed code and removes a container.
* **Publishing the docs unconditionally.** Rejected; see above. Operators who
  require the legacy behaviour set `AGARI_PUBLIC_DOCS=True`.

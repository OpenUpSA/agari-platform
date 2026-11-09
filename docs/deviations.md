# Deviations from the legacy system

`agari-platform` reproduces the `agari-folio` HTTP contract on purpose: the React
client was not going to be rewritten, so status codes, body shapes and message
text are treated as frozen API. This page lists every place where the new system
**knowingly** behaves differently, why, and what it costs a client that depends
on the old behaviour.

Rules of thumb used when deciding:

* if the frontend reads it, match the legacy value exactly — even the mistakes
  (`{"error": "Project not found or access denied"}` for a *404*, `whoami`
  returning `organisation_id` as an array, the `submissions2` spelling);
* if the legacy behaviour was a bug that a *browser* could never depend on
  (a 500 instead of a 503, a stringified `None`), fix it and write it down here;
* if the legacy behaviour was a security hole (unsigned tokens, guessable invite
  tokens, anonymous invite listings), fix it — the frontend cannot rely on
  something it never sends.

## Summary

| # | Area | Legacy | agari-platform |
|---|------|--------|----------------|
| 1 | Error envelope for unmatched paths / crashes | HTML error page | `{"error": ...}` JSON, always |
| 2 | DRF-style errors | n/a | flattened to `{"error": ...}` |
| 3 | JWT verification | signature ignored | signature verified |
| 4 | Organisation ids | Keycloak string ids | Postgres UUIDs |
| 5 | Multi-organisation users | first org only | every membership |
| 6 | Invalid token on a public route | treated as anonymous | `401` |
| 7 | Invite tokens | `md5(user_id + resource_id)`, forever | random, hashed, 14 days, single use |
| 8 | Invite listings | unauthenticated | authenticated + scoped |
| 9 | Access-toggle email | 500 *after* the flag flipped | best-effort, never fails the call |
| 10 | Elasticsearch indexing | synchronous, failure → 500 | best-effort, failure → log |
| 11 | Search unavailable | `500` | `503` |
| 12 | Draft submissions | project members only | also organisation owners/admins |
| 13 | Membership / org writes | unlogged | written to the activity log |
| 14 | `POST /projects/<id>/restore` | impossible for anyone but system admins | same, via a real permission name |
| 15 | `Isolate` deletion | soft | soft; submissions are hard-deleted as before |
| 16 | `X-User-Id` impersonation | not present | optional, off by default |
| 17 | Email transport | SendGrid HTTP API + Keycloak SMTP | one SMTP path (`MAILERS`) |
| 17a | Org invite to an existing user | reused the "new user" message | its own `org_invite` message |
| 18 | Elasticsearch client vs server | *n/a* (legacy used the same split) | 8.x client against a 7.17 server |
| 19 | OpenID surface | real Keycloak | compatibility layer, HS256 → empty JWKS |
| 20 | `OVERTURE_SONG` / `OVERTURE_SCORE` | dead config | dropped |
| 21 | Frontend source | lives in another repo | unchanged, still elsewhere |
| 22 | `/admin/stats`, `/admin/jobs` | always served (system-admin only) | served by default, switchable off |

---

## 1. Every error is JSON

Legacy Flask returned its HTML error page for a URL that matched no route, for a
malformed id (`/projects/not-a-uuid`), and for unhandled exceptions. The React
client ran `response.json()` on the body and surfaced a parse error instead of a
message.

`handler404` and `handler500` are registered in [`config/urls.py`](../config/urls.py)
and answer:

```json
{"error": "Not found"}
{"error": "Internal server error", "request_id": "9f2c1cd3…"}
```

The `request_id` matches the `X-Request-ID` the middleware echoes and the
`[request_id=…]` field in the log line, so a user-visible failure can be traced
to a stack trace.

Pinned by [`tests/test_error_contract.py`](../tests/test_error_contract.py).

## 2. DRF errors are flattened

Django REST Framework raises `{"detail": "..."}`, and for permission failures a
dict of audit information. The exception handler
([`apps/core/exceptions.py`](../apps/core/exceptions.py)) rewrites both into the
legacy shape:

* `{"detail": "No authorization header"}` → `{"error": "No authorization header"}`
* `{"detail": "…", "messages": [...]}` → `{"error": "…", "details": {...}}`
* permission denials → `{"error": "Permission denied", "details": {...}}`, passed
  through verbatim so `access_granted_by: null` stays `null` rather than becoming
  the string `"None"` (DRF coerces every leaf of an exception payload into
  `ErrorDetail`, a `str` subclass).

**Message text** is DRF's, not Flask's. The one 401 the frontend actually keys on
(`No authorization header`, which triggers the refresh flow) is byte-identical;
an expired or malformed token gets SimpleJWT's
`Given token not valid for any token type` with `details.code == "token_not_valid"`
instead of the legacy `Token decode failed: …`. Clients must branch on the status
code, as the legacy one did.

## 3. JWT signatures are verified

`agari-folio` decoded tokens with `verify_signature=False` (`auth.py`) — anything
that looked like a JWT was accepted. We verify RS256 against the JWKS published
at `/protocol/openid-connect/certs`, or HS256 against `AGARI_JWT_SECRET_KEY`.
This is the single largest behavioural change in the system: tokens minted by the
old Keycloak realm keep working as long as the signing key is the one the
platform is configured with, and nothing else does.

## 4. Organisation ids are UUIDs

In `agari-folio`, `projects.organisation_id` was a `VARCHAR(255)` holding a
**Keycloak** organisation id (`'default-org'` by default) while `organisations.id`
was a Postgres `uuid`. The two were bridged by string comparison, and any project
whose `organisation_id` did not match an existing row was invisible.

Here it is a real foreign key. A legacy database import must map those strings to
UUIDs before or during load; see
[deployment.md](deployment.md#importing-an-existing-folio-db). Project names
stay non-unique (legacy parity) while organisation names are still `UNIQUE`.

## 5. Multi-organisation users

`get_user_org()` returned `organisation_id[0]` — a user in two organisations saw
only the first one, in every list and every permission check. We resolve *all*
memberships. The visible difference is an additive one: a user who belongs to two
organisations now sees their second organisation's projects as well. Single-org
users — the whole installed base — see no change.

## 6. An invalid token on a public route is a 401

`/projects/`, `/pathogens/` and the other public reads tolerated a broken
`Authorization` header: the legacy helper swallowed the decode error and carried
on anonymously. We answer `401`, which is what RFC 6750 asks for and what the
frontend's refresh-on-401 interceptor expects. A client that sends an expired
token gets a `401` + refresh instead of a silently truncated anonymous list.

## 7. Invitation tokens

Legacy: `md5(f"{user_id}{resource_id}")` — computable by anyone who knew both ids
(both are returned by other endpoints), stored as a Keycloak user attribute, and
valid forever until the attribute was removed.

Now: 32 bytes from `secrets.token_urlsafe()`, stored as a SHA-256 digest
([`apps/invites/models.py`](../apps/invites/models.py)), with a `used_at`
timestamp and a 14-day TTL (`DEFAULT_INVITATION_TTL_DAYS`). Acceptance is
one-shot. The URL shape the frontend follows is unchanged
(`<FRONTEND_URL>/?invite_token=…`), so no client change is needed — but a link
that has been used, or that is older than 14 days, now fails explicitly instead
of lingering.

## 8. Invite listings require authentication

`GET /invites/project/<id>` and `GET /invites/organisation/<id>` had **no auth
decorator** in `app.py` — they returned the invitees of any project or
organisation to anyone. They now require authentication and are scoped to the
resource: you see the invitations of projects and organisations you administer
(see [`apps/invites/views.py`](../apps/invites/views.py)).

## 9. Access-toggle email is best-effort

`helpers.access_toggled_notification()` was called *inside* the transaction that
flipped `user.enabled`, so a SendGrid failure produced a `500` after the change
had already been committed — the user was disabled and the API said it failed.
We send after the change and log a failure without failing the request
(`notify_access_toggled` in [`apps/invites/services.py`](../apps/invites/services.py)).
The legacy `toggle_access` MJML template is ported as `toggle_access.html`, with a
plain-text alternative next to it, so the messages read the same.

## 10. Elasticsearch indexing is best-effort

* Elasticsearch was a write-through cache on the upload path: if it was down,
  validation failed halfway. Indexing now runs through the task layer
  (`@task(queue_name="search")`, the queue the sequence splitter also uses) and a
  failure is logged rather than raised. The database is the source of truth and
  `POST /search/reindex` catches the index up.

## 11. Search unavailability is a 503

`GET /search` returned `500` with `{"error": "Search error: …"}` when the cluster
was down or unconfigured. The body is unchanged; the status is `503`, which is
what a load balancer and the frontend's retry logic expect.

## 12. Draft submissions

Legacy: drafts were visible to system admins and to project members
(`project-admin` / `project-contributor` / `project-viewer` attributes).
Organisation owners and admins — who can already edit the project — were locked
out of it. `user_sees_drafts()` also accepts organisation owners and admins.

## 13. Membership and organisation writes are audited

Adding or removing an organisation member, or changing a member's role, was not
recorded by the legacy app. Every such change now writes to the activity log, the
same one the admin UI reads. Purely additive: the response bodies are unchanged.

## 14. `POST /projects/<id>/restore`

The legacy handler was decorated with `@require_permission('create_projects')` —
a name that does not exist in the permission registry, so the check always denied
and the endpoint was unreachable except for system admins (who short-circuit
before the registry lookup). We kept exactly that *effective* behaviour, spelled
with a real permission: `system_admin_access`.

## 15. Isolates are soft-deleted, submissions are hard-deleted

Unchanged from legacy, and worth stating because it looks inconsistent:
`DELETE /pathogens/<id>/isolates/<id>` sets `deleted_at`, while
`DELETE /projects/<id>/submissions2/<id>` removes the row and its files.

## 16. `X-User-Id` impersonation is opt-in

New affordance, not a legacy one: when `AGARI_ALLOW_USER_ID_HEADER=True`
(default **False**) an internal caller can act as another user by sending
`X-User-Id`. It exists for the worker and for tests, and is refused outright in
production by default.

## 17. Email goes straight to SMTP

Legacy had two mail paths: the folio service posted to SendGrid's HTTP API with
the `sendgrid` SDK, and the Keycloak realm was separately configured with
SendGrid's SMTP relay for the mail the identity provider sent itself. Both are
one path now — Django's `MAILERS` (Django 6.1's replacement for the flat
`EMAIL_*` settings). Setting `SENDGRID_API_KEY` points the default mailer at
`smtp.sendgrid.net` with user `apikey`, which is the same relay and account the
realm used; otherwise `EMAIL_*` points wherever the deployment says, and the
default is the console backend.

The six MJML templates become Django templates in
`apps/invites/templates/invites/email/` — same messages, same variables, plus a
seventh (see 17a). The inline base64 logo attachment is dropped: it was a
SendGrid-specific flourish, and the messages read fine without it.

## 17a. An organisation invite to an existing user has its own message

Legacy sent `new_user` ("welcome to AGARI") to *anyone* invited to an
organisation who was not the incoming owner, including users who had been on the
platform for years. `org_invite` is used for a user who has logged in before;
`new_user` is still used for a first-time invitee, and `org_ownership` for an
ownership transfer. Same subject lines, same accept link, same API response.

## 18. Elasticsearch 8 client, 7.17 server

The chart still ships Elasticsearch `7.17.15` (matching the data on disk), while
the Python client is `8.18.0`, which speaks `compatible-with=8` and talks to a
7.x server happily. Not covered by the offline test suite — the fake client
stands in — so verify against a real cluster after a chart upgrade.

## 19. The OpenID surface is a compatibility layer

The endpoints the frontend expects from Keycloak (`.well-known/openid-configuration`,
`protocol/openid-connect/*`, `userinfo`, `logout`, `magic-link`, the admin
user-search calls) exist so the frontend and any script that talks to Keycloak
keep working. They live at the **root of the site**, not under a realm prefix:
there is no realm in this system. Two consequences:

* with HS256 signing, `/protocol/openid-connect/certs` publishes an **empty**
  JWKS — there is no public key to hand out;
* an unknown path under those prefixes falls through to a wildcard handler and
  answers in the Keycloak error shape rather than 404-ing like a REST route.

Refresh tokens and the token endpoint implement the subset the frontend uses
(`grant_type=password`, `refresh_token`, `client_credentials` and
`authorization_code`), not the whole OIDC spec. Two of those are additions rather
than ports, and both exist so the SPA's sign-in screen can work against a Django
user directory:

* **`client_credentials` signs in as a service account.** A machine client holds
  no user row, so the grant resolves (and creates on first use) a *service
  account* for that `client_id` and issues an access token for it — a normal
  `User` with `is_service_account=True`, a `service-account-<client_id>`
  username, an address under `service-accounts.invalid`, and the role in
  `KEYCLOAK_SERVICE_ACCOUNT_ROLE` (default `agari-service-account`, overridable
  per client with `KEYCLOAK_SERVICE_ACCOUNT_ROLES`). Service accounts are hidden
  from `/users/` and `/info/userid`, and are refused a sign-in link: they are
  machine identities, not logins. Granting them anything beyond the one
  permission the login screen needs is a deliberate act — by default
  `agari-service-account` holds `create_user` and nothing else.
* **`authorization_code` signs a user in from the emailed link.** The link now
  carries the token twice: as `?token=` for the legacy accept endpoint and as
  `?code=` for the SPA, which completes sign-in by posting
  `grant_type=authorization_code` with that code. The code is the login token, so
  it is single-use and expires: exchanging it consumes the invitation, and
  replaying it fails with `invalid_grant`. This is the flow the React app has
  always implemented (`?code=` → `refresh_token` → `/info/whoami`); it simply had
  no counterpart here.

## 20. `OVERTURE_SONG` / `OVERTURE_SCORE` are gone

Both the Helm chart and the legacy deployment set them, and no line of
`agari-folio` ever read them — the only reference is a comment in `auth.py`. The
`song` and `score` services stay in the stack (other components use them); the
Folio chart no longer pretends it configures them.

## 21. The frontend is untouched and still in its own repo

No React source lives in `agari-folio` or here. Nothing in this repository
changes JSX, routes or the API client; the contract is held by matching the
endpoints, not by editing the frontend.

## 22. The admin JSON API is switchable off

`/admin/stats`, `/admin/jobs` and `/admin/jobs/<id>` are on by default and keep
the legacy `system_admin_access` gate — the React dashboard reads them, so
hiding them by default would break a page. What is new is the ability to hide
them entirely: `AGARI_EXPOSE_ADMIN_API=false`
(`config.behaviour.exposeAdminApi=false` in the chart). With the flag off the
routes still resolve and answer a JSON 404, so a caller sees a clear "not found"
instead of an HTML page. See [api-compatibility.md](api-compatibility.md).

## 23. The storage error message no longer names MinIO

`POST /projects/<id>/submissions/<sub>/upload2` answered
`{"error": "Upload failed: …MinIO…"}`. The wording is now store-neutral
(`Upload failed: <detail>`); status (`500`) and shape are unchanged. MinIO is
still what the chart deploys — the message simply stopped assuming it.

---

## Not a deviation (checked and confirmed)

Things that look like a difference and are not:

* `/info/whoami` is key-for-key identical, including `organisation_id` being a
  list and `permissions` being the registry payload.
* `/info/health` and `/info/health/db` bodies are identical.
* Ids were already UUIDs in `init.sql` (other than `projects.organisation_id`).
* Every `@require_permission` name, its required roles and its scope match the
  legacy `permissions.py` — see [rbac.md](rbac.md), generated from the registry.
* Pagination, filter and timestamp shapes (`"2026-10-03 10:08:33"`) come from the
  legacy serialisers.

## Known gaps

* The `song`/`score`/`maestro`/`arranger`/`kafka` charts are untouched; only
  `folio` and `keycloak` are replaced by `deploy/helm/agari`.
* No data migration ships with this repository: importing an existing
  `folio-db` is a documented procedure, not a script
  ([deployment.md](deployment.md#importing-an-existing-folio-db)), including the
  organisation-id mapping from §4 and the Keycloak-attribute → membership
  mapping.
* The worker is a Django management command (`agari_worker`); the legacy
  `worker.py` polling loop is superseded.

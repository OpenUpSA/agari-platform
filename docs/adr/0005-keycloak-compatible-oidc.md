# 0005 — Keep a Keycloak-compatible OIDC surface, and verify JWTs

* Status: accepted
* Scope: `apps/accounts/keycloak_api.py`, `apps/accounts/tokens.py`,
  `apps/accounts/service_accounts.py`, `config/jwt_keys.py`

## Context

The React frontend is not being rewritten, and it does not talk to the API like
a generic REST client. It is a Keycloak OIDC client:

* it discovers the issuer (`/<realm>/.well-known/openid-configuration` — a
  Keycloak realm, in the legacy deployment),
* logs in at `<issuer>/protocol/openid-connect/token` with `grant_type=password`,
  holding a `client_id` and a public client,
* refreshes with `grant_type=refresh_token` and logs out at `…/logout`,
* fetches a service token with `grant_type=client_credentials` (no user is
  involved — but the API it calls still authenticates the bearer token as a
  *user*, so a `sub` is not optional),
* completes sign-in from the emailed magic link by posting
  `grant_type=authorization_code` with the `code` the link carries, before
  falling back to `refreshAccessToken()`,
* reads `<issuer>/protocol/openid-connect/userinfo` for the profile,
* and expects an **HS256-signed** access token (the legacy realm used a shared
  secret, which is why `agari-folio` could get away with
  `verify_signature=False`).

Separately, `agari-folio` decoded tokens without verifying the signature at all.
Any string shaped like a JWT was trusted, and a forged token with
`realm_access.roles = ["system-admin"]` was accepted.

## Decision

Two decisions that belong together:

1. **Serve the subset of the Keycloak API the frontend uses**, from Django, at
   the same *paths relative to the issuer*: discovery document, `token`,
   `userinfo`, `logout`, `certs`, plus the admin user-lookup calls.
   [`apps/accounts/keycloak_api.py`](../../apps/accounts/keycloak_api.py)
   implements them over Django's user model and the same `TokenObtainPair`-style
   machinery the API uses. The issuer is the API itself (`SITE_URL`), so the
   surface sits at the root of the site — `/.well-known/openid-configuration`,
   `/protocol/openid-connect/*`, `/magic-link` — and a client configured with the
   old `…/realms/agari` base URL drops that suffix. An unknown path under those
   prefixes falls through a wildcard handler that answers in Keycloak's error
   shape rather than 404-ing like a REST route.
   Token claims carry `preferred_username`, `organisation_id` and project
   attributes built from the database. They deliberately **do not** carry
   `realm_access.roles` / `resource_access`: roles are Django's now, `GET
   /info/whoami` reports them, and [rbac.md](../rbac.md) explains how they are
   granted.
2. **Verify signatures.** RS256 against the JWKS published at
   `/protocol/openid-connect/certs`, or HS256 against the configured secret
   (`JWT_SIGNING_ALGORITHM`, `JWT_SIGNING_KEY`). The algorithm and key are
   configuration, not code: a deployment can be pointed at the credentials the
   legacy realm used — its shared HS256 secret, or the same RSA key pair — and
   every token already in a user's browser keeps validating until it expires.
   `apps/accounts/tokens.py` mints and decodes through one `AgariTokenBackend`,
   so the two directions cannot drift apart.

The endpoint the frontend cares about most is the token endpoint: `401` bodies,
`error`/`error_description` fields and the refresh-token semantics are matched
deliberately, because that is the code path a bad deployment breaks first.

Four grants are served, and each one has to produce a token Django's own API
accepts — the compatibility layer and the REST API share one authentication
class, so a token without a `sub` is rejected by `/users/` with *"Token contained
no recognizable user identification"*:

| Grant | Signs in as | Notes |
| --- | --- | --- |
| `password` | the user | the original login path |
| `refresh_token` | the user | rotation + blacklist (below) |
| `client_credentials` | the client's **service account** | a real `User` row, created on first use, `is_service_account=True`, role from `KEYCLOAK_SERVICE_ACCOUNT_ROLE` / `…_ROLES` |
| `authorization_code` | the user the emailed `code` belongs to | the code *is* the login token: single-use, expiring, consumed through `accept_login_link` |

The SPA's login screen starts with `client_credentials` but then calls user
endpoints (`/info/userid`, `POST /users/`), which is what makes a user-less token
useless: the service account is the smallest identity that satisfies that
contract. It is filtered out of the user directory, cannot be emailed a sign-in
link, and holds one permission (`create_user`) by default.

## Consequences

* No Keycloak pod, database, realm import, theme or admin console. Login is a
  Django view against the same Postgres the API uses.
* The frontend's auth module is untouched — same URLs, same client id, same
  claims — which is the only reason the migration can be "swap a chart" rather
  than "rewrite the SPA".
* With HS256 there is **no public key to publish**, so the JWKS document is
  empty. A third-party client that insists on fetching a JWKS must be given
  RS256 (`config.jwt.signingAlgorithm=RS256` plus a mounted key pair); the chart
  supports both and says so in its NOTES.
* The compatibility layer implements the `password`, `refresh_token`,
  `client_credentials` and `authorization_code` grants, plus logout. Device flow,
  implicit flow, SAML, MFA, social login, account console and admin REST beyond
  user search are **not** available; adding one later means implementing it
  against Django. There is still no `/protocol/openid-connect/auth` page: the
  authorisation step is the emailed link, and `authorization_code` only ever
  exchanges the code that link contains.
* Revocation works differently. SimpleJWT runs with `ROTATE_REFRESH_TOKENS` and
  `BLACKLIST_AFTER_ROTATION` (`token_blacklist` is installed), so a refresh token
  is single-use: replaying one that has been rotated is rejected. `logout` is
  answered by the compatibility layer and is a client-side token drop, which is
  what the frontend already did. There is no Keycloak-style introspection
  endpoint, and an access token stays valid until it expires — its lifetime
  (`JWT_ACCESS_TOKEN_LIFETIME_MINUTES`) is the blast radius.

## Alternatives considered

* **Rewrite the frontend to talk plain DRF (SimpleJWT).** The cleanest end state,
  and the one the API itself already uses, but it means touching the SPA now —
  explicitly out of scope. The compatibility surface can be deleted later without
  changing the API.
* **Run a lightweight OIDC provider** (Dex, Authentik, Zitadel) next to Django.
  That is Keycloak again with a smaller logo: one more deployment, one more
  database, one more source of truth for roles.
* **Keep Keycloak for login only, Django for roles.** Re-introduces the
  reconciliation problem this migration exists to remove (ADR 0002).
* **Strict RS256 only, no HS256.** Safer default, but every existing session and
  every script holding a legacy token breaks on deploy — the hybrid, with the
  legacy secret configured explicitly, keeps the cutover a chart change.

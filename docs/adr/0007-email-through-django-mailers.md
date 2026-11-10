# 7. Email through Django's mailers

* Status: accepted
* Date: 2025-01
* Scope: `config/settings/base.py`, `apps/invites/emails.py`,
  `apps/invites/templates/invites/email/`

## Context

AGARI sends transactional mail: invitations to projects and organisations,
ownership transfers, magic sign-in links, email-change confirmations, and a
notice when an account is enabled or disabled.

Legacy had **two** mail paths. The folio service posted to SendGrid's HTTP API
with the `sendgrid` SDK, rendering MJML templates to HTML and attaching the AGARI
logo as an inline base64 attachment. Separately, the Keycloak realm was
configured with SendGrid's SMTP relay (`smtp.sendgrid.net:587`, user `apikey`,
from `webapps+agaridev@openup.org.za`) for the mail the identity provider sent
itself. Two systems, two sets of credentials, two places to look when a message
did not arrive.

## Decision

One path: Django's mail API, configured through `MAILERS` (Django 6.1's
replacement for the flat `EMAIL_*` settings, which still work but warn and are
removed in Django 7.0).

* `SENDGRID_API_KEY` is the switch. When it is set, the default mailer points at
  `smtp.sendgrid.net:587` with user `apikey` and the key as the password — the
  same relay and account the Keycloak realm used, so an existing deployment's
  credentials keep working unchanged.
* Otherwise the `EMAIL_*` variables point wherever the deployment says, and the
  default backend is the console mailer, so a developer sees the message in the
  log instead of needing a relay.
* `DEFAULT_FROM_EMAIL` replaces `SENDGRID_FROM_EMAIL`/`SENDGRID_FROM_NAME`. The
  display name is gone: it was a SendGrid API field, and the address is what
  clients show.
* Messages are `EmailMultiAlternatives` with a text part and an HTML part. The
  MJML sources under `email_templates/` are the design reference: each one
  became a Django template (`base.html` plus one `.html`/`.txt` pair per
  message) carrying the same Inter/#F7FAFC/green-button styling and the same
  copy, rendered with the same variables. A seventh message, `org_invite`, is
  used when an existing user is invited to an organisation — legacy sent them
  the "new user" welcome ([deviations.md](../deviations.md) §17a).
* `send_template_mail()` returns a boolean and logs the exception. Callers decide
  what a failure means: the invite endpoints return the legacy
  `{"error": "Failed to send invitation email"}` 500, while the access-toggle
  notice is best-effort and never fails the call
  ([deviations.md](../deviations.md) §9).

## Consequences

* One credential, one relay, one place to debug. The `keycloak` chart's SMTP
  configuration disappears with the chart.
* The logo ships inline as `cid:agari_logo`, as the MJML did. Django's
  `attach()` files attachments under `multipart/mixed`, where a `cid:`
  reference does not render inline, so `_InlineLogoEmail.message()` rewrites
  the container to `multipart/related` and stamps the image with the
  `Content-ID`. A missing logo file degrades to a text-only mail rather than a
  delivery failure.
* Delivery is synchronous inside the request. Legacy was too, and the invite
  endpoints' response bodies report the outcome, so moving it to a task would
  change the contract. A slow relay is a slow request — the fix is a relay that
  is not slow, or a task plus a contract change.
* `MAILERS` is a Django 6.1 API. The `EMAIL_*` environment variable names are
  kept because that is what deployments set, but the settings module translates
  them; a future Django that drops the old names costs nothing here.
* Tests use the locmem backend, so the suite asserts on rendered bodies and
  recipients without a network.

## Alternatives considered

* **Keep the SendGrid SDK.** Rejected: it is a vendor SDK in the request path,
  it needs its own error handling, and it would leave the platform with two mail
  paths again.
* **Send through Keycloak.** Rejected: Keycloak is what is being removed.
* **A task queue for every message.** Rejected for now; see above. The invite
  endpoints' responses are part of the contract.
* **MJML at runtime.** Rejected: it needs a Node toolchain in the image for six
  static templates. They are plain HTML now.
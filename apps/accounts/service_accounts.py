"""Service accounts: the user a machine client signs in as.

Keycloak gave every confidential client a *service account* — a user the
``client_credentials`` grant authenticated as, whose role mappings decided what
the resulting token could do. Without one there is no ``sub`` to put in the
token, and every call made with it fails (``Token contained no recognizable
user identification``).

Here the service account is an ordinary ``User`` row, so a machine token travels
exactly the same authorisation path as a human one (:mod:`apps.core.rbac`):

=========================  =======================================================
``username``               ``service-account-<client_id>``
``email``                  ``service-account-<client_id>@service-accounts.invalid``
=========================  =======================================================

The address sits in the reserved ``.invalid`` TLD (:rfc:`2606`), so it can never
receive mail — and the account is flagged ``is_service_account``, which keeps it
out of the user directory and keeps the sign-in endpoints from issuing a session
for it. Roles come from configuration (:setting:`KEYCLOAK_SERVICE_ACCOUNT_ROLES`)
and are granted as Django group membership, the platform's mechanism for *global*
roles; see ``docs/rbac.md``.

Grants are **seeded, never revoked**: the settings decide what a client is given,
while removing a role is an administrator's decision in the admin — exactly as
``sync_roles`` never revokes a role membership it did not create.
"""

from __future__ import annotations

import logging

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model

from apps.core.permissions import Scope

logger = logging.getLogger(__name__)

__all__ = [
    "SERVICE_ACCOUNT_DOMAIN",
    "ROLE_SETTING",
    "ServiceAccountUnavailable",
    "resolve_service_account",
    "service_account_email",
    "service_account_roles",
    "service_account_username",
]

#: Reserved by :rfc:`2606` — mail to it can never be delivered.
SERVICE_ACCOUNT_DOMAIN = "service-accounts.invalid"

#: The settings key naming the role every service account is given.
ROLE_SETTING = "KEYCLOAK_SERVICE_ACCOUNT_ROLE"

#: The settings key overriding that role, per client id.
ROLES_SETTING = "KEYCLOAK_SERVICE_ACCOUNT_ROLES"

User = get_user_model()


class ServiceAccountUnavailable(RuntimeError):
    """A client id does not map onto a usable service account.

    Raised when the derived username belongs to a human account, or when the
    service account itself has been disabled or deleted — both need an
    administrator, not a retry.
    """


def service_account_username(client_id: str) -> str:
    return f"service-account-{client_id}"


def service_account_email(client_id: str) -> str:
    return f"{service_account_username(client_id)}@{SERVICE_ACCOUNT_DOMAIN}"


def service_account_roles(client_id: str) -> tuple[str, ...]:
    """Role keys ``client_id``'s service account should hold.

    ``KEYCLOAK_SERVICE_ACCOUNT_ROLES`` overrides per client; the default comes
    from ``KEYCLOAK_SERVICE_ACCOUNT_ROLE``. An empty default means the client
    still gets an identifiable token, but no permissions at all.
    """
    overrides = getattr(settings, ROLES_SETTING, None) or {}
    roles = overrides.get(client_id)
    if roles is None:
        default = getattr(settings, ROLE_SETTING, "") or ""
        roles = [default] if default else []
    return tuple(dict.fromkeys(str(role) for role in roles if str(role).strip()))


def _grant_roles(user, role_keys: tuple[str, ...]) -> None:
    """Add ``role_keys`` to ``user`` as global-role group memberships."""
    if not role_keys:
        return
    RoleDefinition = apps.get_model("core", "RoleDefinition")  # noqa: N806
    # Only a *global* role grants site-wide (see apps/core/rbac.py); a group
    # named after an organisation or project role would grant nothing at all.
    groups = {
        definition.key: definition.group
        for definition in RoleDefinition.objects.filter(
            key__in=role_keys, scope=Scope.GLOBAL, group__isnull=False
        ).select_related("group")
    }
    if missing := [key for key in role_keys if key not in groups]:
        logger.warning(
            "service account %s: %s is not a global role in the registry; run "
            "'manage.py sync_roles' if it should be",
            user.username,
            ", ".join(missing),
        )
    if groups:
        user.groups.add(*groups.values())


def resolve_service_account(client_id: str):
    """The service account for ``client_id``, created on first use.

    Raises :class:`ServiceAccountUnavailable` rather than signing something else
    in when the derived username is taken by a human or the account is not
    usable.
    """
    username = service_account_username(client_id)
    user = User.all_objects.filter(username=username).first()
    if user is None:
        user = User.objects.create_user(
            email=service_account_email(client_id),
            username=username,
            is_service_account=True,
        )
        logger.info("created service account %s for client '%s'", username, client_id)
    elif not user.is_service_account:
        raise ServiceAccountUnavailable(
            f"username '{username}' belongs to a regular account, so client "
            f"'{client_id}' has no service account"
        )

    if user.deleted_at is not None or not user.is_active:
        raise ServiceAccountUnavailable(f"service account '{username}' is not active")

    _grant_roles(user, service_account_roles(client_id))
    return user

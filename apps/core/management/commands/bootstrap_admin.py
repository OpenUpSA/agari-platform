"""Create or promote a system administrator.

A fresh database has no way in: the API has no self-service route to becoming a
system administrator, so the first account has to come from the command line.
This command is the supported way to do it, and it is idempotent — running it on
every deploy is safe, and it never overwrites a password unless asked to. When
``--reset-password`` does rotate a working credential it says so loudly on
stderr: a silent rotation looks exactly like an outage to whoever was typing the
old password.

The account it produces is a *system administrator*, not necessarily a Django
superuser:

* ``is_staff`` so the Unfold admin is reachable, and
* membership of the ``system-admin`` group, which ``sync_roles`` grants every
  permission in the registry — the migration path for a Keycloak admin, and the
  same authority ``system_admin_access`` checks at the API.

``--superuser`` additionally sets ``is_superuser`` for break-glass access.
"""

from __future__ import annotations

import os
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.core.roles import SYSTEM_ADMIN_GROUP

__all__ = ["Command"]

DEFAULT_PASSWORD_ENV = "AGARI_ADMIN_PASSWORD"


class Command(BaseCommand):
    help = (
        "Create (or promote) a system administrator account. Idempotent: it "
        "grants the `system-admin` role and admin-site access, and only sets a "
        "password when the account is new or --reset-password is passed."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--email",
            default=os.environ.get("AGARI_ADMIN_EMAIL", ""),
            help="Account email. Defaults to the AGARI_ADMIN_EMAIL variable.",
        )
        parser.add_argument("--name", default="", help="Given name (optional).")
        parser.add_argument("--surname", default="", help="Family name (optional).")
        parser.add_argument(
            "--password-env",
            default=DEFAULT_PASSWORD_ENV,
            help=(
                "Environment variable holding the password, so it never lands in "
                f"shell history. Defaults to {DEFAULT_PASSWORD_ENV}."
            ),
        )
        parser.add_argument(
            "--reset-password",
            action="store_true",
            help=(
                "Also reset the password of an existing account. Any password "
                "already in use stops working immediately."
            ),
        )
        parser.add_argument(
            "--superuser",
            action="store_true",
            help="Grant Django superuser rights (not needed for the API).",
        )

    def handle(self, *args, **options) -> None:
        User = get_user_model()  # noqa: N806
        email = (options["email"] or "").strip()
        if not email:
            raise CommandError("An email is required: pass --email or set AGARI_ADMIN_EMAIL.")
        email = User.objects.normalize_email(email).lower()
        password = os.environ.get(options["password_env"], "")
        reset = bool(options["reset_password"])
        grant_superuser = bool(options["superuser"])
        if reset and not password:
            raise CommandError(f"--reset-password needs a password in ${options['password_env']}.")

        with transaction.atomic():
            group, _ = Group.objects.get_or_create(name=SYSTEM_ADMIN_GROUP)
            user = User.all_objects.filter(email__iexact=email).first()
            if user is not None and user.is_deleted:
                raise CommandError(
                    f"{email} belongs to a deleted account. Restore it or use another "
                    "address — deleting is soft, so the email is still taken."
                )

            rotating = False
            if user is None:
                # A password is optional: an account with an unusable password can
                # still sign in through a magic link, which is how the platform
                # onboards people. Say so rather than failing a deployment.
                user = User(email=email, username=email)
                user.name = options["name"]
                user.surname = options["surname"]
                self._set_password(user, password)
                outcome = "Created"
                if not password:
                    self.stdout.write(
                        self.style.WARNING(
                            f"No password in ${options['password_env']}: {email} will "
                            "not accept a password login until one is set."
                        )
                    )
            else:
                outcome = "Updated"
                if options["name"]:
                    user.name = options["name"]
                if options["surname"]:
                    user.surname = options["surname"]
                if reset:
                    # A brand-new account has no password to lose; an existing
                    # one with a usable password is about to lose the one its
                    # owner is currently typing.
                    rotating = user.has_usable_password()
                    self._set_password(user, password)

            user.is_active = True
            if grant_superuser or user.is_superuser:
                user.is_superuser = True
                user.accepted_terms = True
            user.is_staff = True
            user.save()
            user.groups.add(group)

        self.stdout.write(
            self.style.SUCCESS(
                f"{outcome} system administrator {email} "
                f"(staff={user.is_staff}, superuser={user.is_superuser}, "
                f"role={SYSTEM_ADMIN_GROUP})."
            )
        )
        if not group.permissions.exists():
            self.stdout.write(
                self.style.WARNING(
                    "The system-admin group has no permissions yet: run "
                    "`manage.py sync_roles` (the Helm chart does this after migrate)."
                )
            )
        if rotating:
            self.stderr.write(
                self.style.WARNING(
                    f"Rotated the password of the existing account {email}: whatever "
                    "password was in use until now no longer works. This was caused by "
                    "--reset-password; expect the current holder to be locked out."
                )
            )

    def _set_password(self, user: Any, password: str) -> None:
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()

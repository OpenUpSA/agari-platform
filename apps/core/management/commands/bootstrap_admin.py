"""Create or promote a system administrator.

A fresh database has no way in: the API has no self-service route to becoming a
system administrator, so the first account has to come from the command line.
This command is the supported way to do it, and it is idempotent: running it on
every deploy is safe.

There are no passwords. The administrator signs in to the SPA and to the Unfold
admin (``/admin/login/``) through a one-time link emailed to this address.
``--password-env`` and ``--reset-password`` are still accepted so older Helm
charts keep deploying, but they do nothing beyond a warning.

The account it produces is a *system administrator*, not necessarily a Django
superuser:

* ``is_staff`` so the Unfold admin is reachable, and
* membership of the ``system-admin`` group, which ``sync_roles`` grants every
  permission in the registry — the same authority ``system_admin_access`` checks
  at the API.

``--superuser`` additionally sets ``is_superuser`` for break-glass access.
"""

from __future__ import annotations

import os

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.core.roles import SYSTEM_ADMIN_GROUP

__all__ = ["Command"]

#: Read only to warn that it is ignored (older charts still set it).
LEGACY_PASSWORD_ENV = "AGARI_ADMIN_PASSWORD"


class Command(BaseCommand):
    help = (
        "Create (or promote) a system administrator account. Idempotent: it "
        "grants the `system-admin` role and admin-site access. There are no "
        "passwords: the administrator signs in by emailed link."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--email",
            default=os.environ.get("AGARI_ADMIN_EMAIL", ""),
            help="Account email. Defaults to the AGARI_ADMIN_EMAIL variable.",
        )
        parser.add_argument("--name", default="", help="Given name (optional).")
        parser.add_argument("--surname", default="", help="Family name (optional).")
        # Deprecated no-ops, accepted so older Helm charts keep deploying.
        parser.add_argument("--password-env", default=LEGACY_PASSWORD_ENV, help="Ignored.")
        parser.add_argument("--reset-password", action="store_true", help="Ignored.")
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
        grant_superuser = bool(options["superuser"])
        if options["reset_password"] or os.environ.get(options["password_env"]):
            self.stderr.write(
                self.style.WARNING(
                    "Passwords are no longer supported: the password option and "
                    f"${options['password_env']} are ignored. Sign in at /admin/login/ "
                    "with an emailed link instead."
                )
            )

        with transaction.atomic():
            group, _ = Group.objects.get_or_create(name=SYSTEM_ADMIN_GROUP)
            user = User.all_objects.filter(email__iexact=email).first()
            if user is not None and user.is_deleted:
                raise CommandError(
                    f"{email} belongs to a deleted account. Restore it or use another "
                    "address — deleting is soft, so the email is still taken."
                )

            if user is None:
                user = User(email=email, username=email)
                user.name = options["name"]
                user.surname = options["surname"]
                user.set_unusable_password()
                outcome = "Created"
            else:
                outcome = "Updated"
                if options["name"]:
                    user.name = options["name"]
                if options["surname"]:
                    user.surname = options["surname"]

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

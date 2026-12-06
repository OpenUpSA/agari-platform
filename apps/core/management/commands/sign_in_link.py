"""Break-glass sign-in: print a one-time sign-in link instead of emailing it.

There are no passwords, so a mail outage would lock everyone out, the
administrators included. This command is the way back in. It needs shell
access to a running pod (``kubectl exec``), which is a stronger credential
than any password, and it only ever prints the link to that terminal::

    kubectl -n agari exec -it deploy/agari-platform -- \\
        python manage.py sign_in_link admin@example.org

By default the link opens the Django admin, and only an active staff account
can be given one. ``--app`` prints a link to the SPA instead, for any active
account. The link works once and expires after ``--minutes`` (10 by default,
60 at most). Every use is logged at WARNING level.

It never creates an account. Use ``bootstrap_admin`` to create one.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.urls import reverse

from apps.invites.services import create_login_link

__all__ = ["Command"]

logger = logging.getLogger(__name__)

MAX_MINUTES = 60


class Command(BaseCommand):
    help = (
        "Print a one-time sign-in link (break-glass, for when mail is down). "
        "Opens the Django admin by default; --app opens the SPA."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("email", help="Address of an existing, active account.")
        parser.add_argument(
            "--app",
            action="store_true",
            help="Link to the SPA instead of the Django admin (any active account).",
        )
        parser.add_argument(
            "--minutes",
            type=int,
            default=10,
            help=f"How long the link stays valid (1-{MAX_MINUTES}, default 10).",
        )

    def handle(self, *args, **options) -> None:
        minutes = options["minutes"]
        if not 1 <= minutes <= MAX_MINUTES:
            raise CommandError(f"--minutes must be between 1 and {MAX_MINUTES}.")

        email = options["email"].strip().lower()
        user = (
            get_user_model()
            .all_objects.filter(email__iexact=email, is_active=True, deleted_at=None)
            .first()
        )
        if user is None:
            raise CommandError(
                f"No active account for {email}. Create one with `manage.py bootstrap_admin`."
            )

        to_app = options["app"]
        if not to_app and not user.is_staff:
            raise CommandError(
                f"{email} is not staff, so it cannot open the Django admin. "
                "Use --app for a link to the SPA."
            )

        redirect_uri = None if to_app else f"{settings.SITE_URL}{reverse('admin_sign_in')}"
        login_link = create_login_link(
            email=user.email, redirect_uri=redirect_uri, expiration_seconds=minutes * 60
        )
        logger.warning(
            "accounts.break_glass_sign_in_link user=%s target=%s minutes=%s",
            user.pk,
            "app" if to_app else "admin",
            minutes,
        )

        self.stdout.write(login_link.link)
        self.stderr.write(
            f"One-time link for {user.email}, valid for {minutes} minutes. "
            "Anyone holding it can sign in as this account: do not paste it anywhere."
        )

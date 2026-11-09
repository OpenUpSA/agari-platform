from __future__ import annotations

from django.core.management.base import BaseCommand, CommandParser

from apps.core.roles import sync_roles


class Command(BaseCommand):
    help = (
        "Reconcile Django groups and permissions with the AGARI permission "
        "registry (apps/core/permissions.py). Idempotent; also runs after migrate."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--quiet",
            action="store_true",
            help="Only print a line when something changed.",
        )

    def handle(self, *args, **options) -> None:
        report = sync_roles()

        if not report.changed:
            if not options["quiet"]:
                self.stdout.write(self.style.SUCCESS("RBAC already in sync with the registry."))
            return

        self.stdout.write(
            self.style.SUCCESS(
                "RBAC synced: "
                f"{report.roles_created} role(s) created, {report.roles_updated} updated, "
                f"{report.permissions_created} permission(s) created, "
                f"{report.permissions_updated} updated, "
                f"{report.group_permissions_assigned} group permission(s) granted, "
                f"{report.group_permissions_revoked} revoked."
            )
        )

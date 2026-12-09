"""``bootstrap_admin``: how the first administrator gets into a fresh database.

The command is the deployment's only route to a working admin account, so the
contract it has to keep is narrow and strict: promote, never demote, and be
safe to run on every deploy. There are no passwords: the administrator signs
in by emailed link, so the account it creates has none.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.core.roles import SYSTEM_ADMIN_GROUP

pytestmark = pytest.mark.django_db

User = get_user_model()


def run(*args: str, **kwargs) -> str:
    from io import StringIO

    out = StringIO()
    call_command("bootstrap_admin", *args, stdout=out, stderr=out, **kwargs)
    return out.getvalue()


def test_it_creates_an_administrator_without_a_password(roles_synced):
    output = run("--email", "admin@example.org", "--name", "Ada", "--surname", "Lovelace")

    user = User.objects.get(email="admin@example.org")
    assert output.startswith("Created system administrator admin@example.org")
    assert user.has_usable_password() is False
    assert user.is_active and user.is_staff
    assert user.name == "Ada" and user.surname == "Lovelace"
    assert set(user.groups.values_list("name", flat=True)) == {SYSTEM_ADMIN_GROUP}


def test_the_account_it_creates_is_a_system_admin(roles_synced):
    """The whole point: `system_admin_access` has to pass without --superuser."""
    run("--email", "admin@example.org")

    user = User.objects.get(email="admin@example.org")
    assert user.is_superuser is False
    assert user.is_system_admin is True
    assert user.has_perm("core.system_admin_access")


def test_it_defaults_the_email_from_the_environment(roles_synced, monkeypatch):
    monkeypatch.setenv("AGARI_ADMIN_EMAIL", "ops@example.org")
    run()

    assert User.objects.filter(email="ops@example.org").exists()


def test_it_normalises_the_email(roles_synced):
    run("--email", "Admin@Example.ORG")

    user = User.objects.get(email="admin@example.org")
    assert user.username == "admin@example.org"


def test_running_it_twice_changes_nothing(roles_synced):
    run("--email", "admin@example.org")
    output = run("--email", "admin@example.org")

    user = User.objects.get(email="admin@example.org")
    assert output.startswith("Updated system administrator")
    assert User.objects.filter(email="admin@example.org").count() == 1
    assert user.groups.count() == 1


def test_it_promotes_an_existing_account(roles_synced, user_factory):
    existing = user_factory("scientist@example.org")

    run("--email", "scientist@example.org")

    existing.refresh_from_db()
    assert existing.is_staff is True
    assert existing.is_system_admin is True


@pytest.mark.parametrize(
    ("args", "env"),
    [((), {"AGARI_ADMIN_PASSWORD": "old"}), (("--reset-password",), {})],
)
def test_the_old_password_options_only_warn(roles_synced, monkeypatch, args, env):
    """Older charts still pass them; the deploy must not break, nor set a password."""
    monkeypatch.delenv("AGARI_ADMIN_PASSWORD", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    output = run("--email", "admin@example.org", *args)

    user = User.objects.get(email="admin@example.org")
    assert "Passwords are no longer supported" in output
    assert user.has_usable_password() is False
    assert user.check_password("old") is False


def test_no_warning_without_the_old_options(roles_synced, monkeypatch):
    monkeypatch.delenv("AGARI_ADMIN_PASSWORD", raising=False)

    assert "Passwords" not in run("--email", "admin@example.org")


def test_superuser_is_only_granted_on_request(roles_synced):
    run("--email", "admin@example.org", "--superuser")

    assert User.objects.get(email="admin@example.org").is_superuser is True


def test_an_existing_superuser_is_not_demoted(roles_synced, superuser):
    run("--email", superuser.email)

    superuser.refresh_from_db()
    assert superuser.is_superuser is True
    assert superuser.is_staff is True


def test_a_missing_email_is_an_error(monkeypatch):
    monkeypatch.delenv("AGARI_ADMIN_EMAIL", raising=False)

    with pytest.raises(CommandError, match="email is required"):
        run()


def test_a_soft_deleted_email_is_refused_rather_than_reused(roles_synced, user_factory):
    ghost = user_factory("gone@example.org")
    ghost.delete()

    with pytest.raises(CommandError, match="deleted account"):
        run("--email", "gone@example.org")


def test_it_warns_when_the_registry_grants_are_missing():
    """A bootstrapped admin in an unsynced database is not yet an admin.

    ``migrate`` runs ``sync_roles`` through ``post_migrate``, so this only
    happens for a database restored from a dump or seeded by hand.
    """
    Group.objects.get(name=SYSTEM_ADMIN_GROUP).permissions.clear()

    output = run("--email", "admin@example.org")

    assert "run `manage.py sync_roles`" in output
    assert Group.objects.get(name=SYSTEM_ADMIN_GROUP).permissions.count() == 0


def test_a_rerun_with_names_updates_them(roles_synced):
    run("--email", "admin@example.org", "--name", "Ada", "--surname", "Lovelace")
    run("--email", "admin@example.org", "--name", "Grace", "--surname", "Hopper")

    user = User.objects.get(email="admin@example.org")
    assert (user.name, user.surname) == ("Grace", "Hopper")

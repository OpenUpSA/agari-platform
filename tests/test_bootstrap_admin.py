"""``bootstrap_admin``: how the first administrator gets into a fresh database.

The command is the deployment's only route to a working admin account, so the
contract it has to keep is narrow and strict: promote, never demote, never
overwrite a password unless asked, and be safe to run on every deploy.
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


def test_it_creates_a_usable_administrator(roles_synced, monkeypatch):
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "correct horse battery staple")
    output = run("--email", "admin@example.org", "--name", "Ada", "--surname", "Lovelace")

    user = User.objects.get(email="admin@example.org")
    assert output.startswith("Created system administrator admin@example.org")
    assert user.check_password("correct horse battery staple")
    assert user.is_active and user.is_staff
    assert user.name == "Ada" and user.surname == "Lovelace"
    assert set(user.groups.values_list("name", flat=True)) == {SYSTEM_ADMIN_GROUP}


def test_the_account_it_creates_is_a_system_admin(roles_synced, monkeypatch):
    """The whole point: `system_admin_access` has to pass without --superuser."""
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "pw")
    run("--email", "admin@example.org")

    user = User.objects.get(email="admin@example.org")
    assert user.is_superuser is False
    assert user.is_system_admin is True
    assert user.has_perm("core.system_admin_access")


def test_it_defaults_the_email_from_the_environment(roles_synced, monkeypatch):
    monkeypatch.setenv("AGARI_ADMIN_EMAIL", "ops@example.org")
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "pw")
    run()

    assert User.objects.filter(email="ops@example.org").exists()


def test_it_normalises_the_email(roles_synced, monkeypatch):
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "pw")
    run("--email", "Admin@Example.ORG")

    user = User.objects.get(email="admin@example.org")
    assert user.username == "admin@example.org"


def test_running_it_twice_changes_nothing(roles_synced, monkeypatch):
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "first-password")
    run("--email", "admin@example.org")

    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "second-password")
    output = run("--email", "admin@example.org")

    user = User.objects.get(email="admin@example.org")
    assert output.startswith("Updated system administrator")
    assert user.check_password("first-password")
    assert User.objects.filter(email="admin@example.org").count() == 1
    assert user.groups.count() == 1


def test_it_promotes_an_existing_account_without_touching_its_password(
    roles_synced, user_factory, monkeypatch
):
    existing = user_factory("scientist@example.org")
    existing.set_password("their-own-password")
    existing.save()
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "operator-password")

    run("--email", "scientist@example.org")

    existing.refresh_from_db()
    assert existing.is_staff is True
    assert existing.is_system_admin is True
    assert existing.check_password("their-own-password")


def test_reset_password_replaces_an_existing_password(roles_synced, user_factory, monkeypatch):
    existing = user_factory("scientist@example.org")
    existing.set_password("forgotten")
    existing.save()
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "new-password")

    run("--email", "scientist@example.org", "--reset-password")

    existing.refresh_from_db()
    assert existing.check_password("new-password")


def test_reset_password_says_that_the_old_password_stopped_working(
    roles_synced, user_factory, monkeypatch
):
    """The lockout has to be announced, not left for the owner to discover."""
    existing = user_factory("webapps@example.org")
    existing.set_password("the-password-in-use")
    existing.save()
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "operator-password")

    output = run("--email", "webapps@example.org", "--reset-password")

    assert "Rotated the password of the existing account webapps@example.org" in output
    assert "no longer works" in output


def test_promoting_without_reset_does_not_claim_a_rotation(roles_synced, user_factory, monkeypatch):
    existing = user_factory("scientist@example.org")
    existing.set_password("their-own-password")
    existing.save()
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "operator-password")

    assert "no longer works" not in run("--email", "scientist@example.org")


def test_resetting_a_passwordless_account_warns_about_nothing(
    roles_synced, user_factory, monkeypatch
):
    """A magic-link account has no password to rotate, so there is no lockout."""
    existing = user_factory("invited@example.org")
    existing.set_unusable_password()
    existing.save()
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "first-password")

    output = run("--email", "invited@example.org", "--reset-password")

    existing.refresh_from_db()
    assert existing.check_password("first-password")
    assert "no longer works" not in output


def test_reset_password_without_a_password_is_refused(roles_synced, monkeypatch):
    monkeypatch.delenv("AGARI_ADMIN_PASSWORD", raising=False)

    with pytest.raises(CommandError, match="reset-password needs a password"):
        run("--email", "admin@example.org", "--reset-password")


def test_a_new_account_can_start_without_a_password(roles_synced, monkeypatch):
    """Magic-link onboarding: no password in the deployment, still an admin."""
    monkeypatch.delenv("AGARI_ADMIN_PASSWORD", raising=False)
    output = run("--email", "admin@example.org")

    user = User.objects.get(email="admin@example.org")
    assert user.has_usable_password() is False
    assert user.is_system_admin is True
    assert "will not accept a password login" in output


def test_superuser_is_only_granted_on_request(roles_synced, monkeypatch):
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "pw")
    run("--email", "admin@example.org", "--superuser")

    assert User.objects.get(email="admin@example.org").is_superuser is True


def test_an_existing_superuser_is_not_demoted(roles_synced, superuser, monkeypatch):
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "pw")
    run("--email", superuser.email)

    superuser.refresh_from_db()
    assert superuser.is_superuser is True
    assert superuser.is_staff is True


def test_a_custom_password_variable_is_honoured(roles_synced, monkeypatch):
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "ignored")
    monkeypatch.setenv("SEEDED_SECRET", "from-the-other-variable")

    run("--email", "admin@example.org", "--password-env", "SEEDED_SECRET")

    assert User.objects.get(email="admin@example.org").check_password("from-the-other-variable")


def test_a_missing_email_is_an_error(monkeypatch):
    monkeypatch.delenv("AGARI_ADMIN_EMAIL", raising=False)

    with pytest.raises(CommandError, match="email is required"):
        run()


def test_a_soft_deleted_email_is_refused_rather_than_reused(
    roles_synced, user_factory, monkeypatch
):
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "pw")
    ghost = user_factory("gone@example.org")
    ghost.delete()

    with pytest.raises(CommandError, match="deleted account"):
        run("--email", "gone@example.org")


def test_it_warns_when_the_registry_grants_are_missing(monkeypatch):
    """A bootstrapped admin in an unsynced database is not yet an admin.

    ``migrate`` runs ``sync_roles`` through ``post_migrate``, so this only
    happens for a database restored from a dump or seeded by hand.
    """
    monkeypatch.setenv("AGARI_ADMIN_PASSWORD", "pw")
    Group.objects.get(name=SYSTEM_ADMIN_GROUP).permissions.clear()

    output = run("--email", "admin@example.org")

    assert "run `manage.py sync_roles`" in output
    assert Group.objects.get(name=SYSTEM_ADMIN_GROUP).permissions.count() == 0

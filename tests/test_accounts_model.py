"""The account model: password-free, soft-deleted, and what a token sees."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.tokens import AccessToken

pytestmark = pytest.mark.django_db

User = get_user_model()


def test_an_email_address_is_required():
    with pytest.raises(ValueError, match="email address is required"):
        User.objects.create_user("")


def test_a_superuser_has_no_password_and_accepts_the_terms():
    user = User.objects.create_superuser("Root@Example.org", password="ignored")

    assert (user.email, user.username) == ("root@example.org", "root@example.org")
    assert user.is_staff and user.is_superuser and user.accepted_terms
    assert not user.has_usable_password()
    assert user.check_password("ignored") is False


@pytest.mark.parametrize("flag", ["is_staff", "is_superuser"])
def test_a_superuser_cannot_drop_its_flags(flag):
    with pytest.raises(ValueError, match=flag):
        User.objects.create_superuser("root@example.org", **{flag: False})


def test_a_bulk_delete_is_soft(user_factory):
    user = user_factory("bulk@example.org")

    User.objects.filter(pk=user.pk).delete()

    row = User.all_objects.get(pk=user.pk)
    assert row.deleted_at is not None and row.is_active is False


def test_a_token_marks_the_user_seen_until_the_user_is_deleted(api, user_factory):
    user = user_factory("seen@example.org")
    header = f"Bearer {AccessToken.for_user(user)}"

    assert api.get("/info/whoami", HTTP_AUTHORIZATION=header).status_code == 200
    user.refresh_from_db()
    assert user.last_seen_at is not None

    user.delete()
    assert api.get("/info/whoami", HTTP_AUTHORIZATION=header).status_code == 401

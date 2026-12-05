"""Sign-in is by emailed link only: retire every stored password.

Each account gets its own unusable password (``make_password(None)``), so no
password login can succeed, whatever the account's history. The reverse is a
no-op: the original hashes are gone on purpose.
"""

from django.contrib.auth.hashers import make_password
from django.db import migrations


def make_passwords_unusable(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    # _base_manager: soft-deleted accounts too (the default manager hides them).
    for user in User._base_manager.only("pk", "password").iterator():  # noqa: SLF001
        if user.password.startswith("!"):
            continue  # already unusable
        user.password = make_password(None)
        user.save(update_fields=["password"])


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0005_remove_user_is_service_account"),
    ]

    operations = [
        migrations.RunPython(make_passwords_unusable, migrations.RunPython.noop),
    ]

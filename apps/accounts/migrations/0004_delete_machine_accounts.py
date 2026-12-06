"""Delete machine accounts.

Every token now belongs to a person. This deletes the users that the old
machine sign-in created, the role they held and its group. The flag itself is
dropped in the next migration: on PostgreSQL, deleting rows and altering the
same table in one transaction can fail with "pending trigger events".
"""

from django.db import migrations

ROLE_KEY = "agari-service-account"


def remove_machine_accounts(apps, schema_editor):
    User = apps.get_model("accounts", "User")  # noqa: N806
    RoleDefinition = apps.get_model("core", "RoleDefinition")  # noqa: N806
    Group = apps.get_model("auth", "Group")  # noqa: N806

    User._base_manager.filter(is_service_account=True).delete()
    # The role row protects its group, so it goes first.
    RoleDefinition.objects.filter(key=ROLE_KEY).delete()
    Group.objects.filter(name=ROLE_KEY).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0003_user_is_service_account"),
        ("core", "0004_alter_roledefinition_key"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(remove_machine_accounts, migrations.RunPython.noop),
    ]

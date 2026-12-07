from django.conf import settings
from django.db import migrations


def backfill_customer_user_names(apps, schema_editor):
    CustomerProfile = apps.get_model("shop", "CustomerProfile")
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    database = schema_editor.connection.alias

    for profile in CustomerProfile.objects.using(database).select_related("user").iterator():
        full_name = profile.full_name.strip()
        first_name, _, last_name = full_name.partition(" ")
        User.objects.using(database).filter(pk=profile.user_id).update(
            first_name=first_name,
            last_name=last_name,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0013_developer_whatsapp_number"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(
            backfill_customer_user_names,
            migrations.RunPython.noop,
        ),
    ]

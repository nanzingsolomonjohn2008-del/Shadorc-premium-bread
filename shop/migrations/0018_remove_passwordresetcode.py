from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0017_sitesettings_service_fee"),
    ]

    operations = [
        migrations.DeleteModel(
            name="PasswordResetCode",
        ),
    ]

import django.utils.timezone
from django.db import migrations, models


def fill_existing_pickup_times(apps, schema_editor):
    Order = apps.get_model("shop", "Order")
    Order.objects.filter(pickup_time__isnull=True).update(pickup_time=django.utils.timezone.now())


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0003_category_alter_product_category"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="pickup_time",
            field=models.DateTimeField(null=True),
        ),
        migrations.RunPython(
            fill_existing_pickup_times,
            migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name="order",
            name="pickup_time",
            field=models.DateTimeField(),
        ),
    ]

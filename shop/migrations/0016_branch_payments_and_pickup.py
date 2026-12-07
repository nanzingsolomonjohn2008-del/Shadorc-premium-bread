import uuid
from decimal import Decimal

from django.db import migrations, models


def assign_order_uuids(apps, schema_editor):
    Order = apps.get_model("shop", "Order")
    for order in Order.objects.filter(order_id__isnull=True).iterator():
        Order.objects.filter(pk=order.pk).update(order_id=uuid.uuid4())


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0015_emailsettings_passwordresetcode"),
    ]

    operations = [
        migrations.AddField(
            model_name="branch",
            name="email",
            field=models.EmailField(
                blank=True,
                help_text="Address that receives paid-order notifications for this branch.",
                max_length=254,
            ),
        ),
        migrations.AddField(
            model_name="branch",
            name="bank_name",
            field=models.CharField(blank=True, max_length=120),
        ),
        migrations.AddField(
            model_name="branch",
            name="bank_code",
            field=models.CharField(blank=True, max_length=20),
        ),
        migrations.AddField(
            model_name="branch",
            name="account_number",
            field=models.CharField(blank=True, max_length=10),
        ),
        migrations.AddField(
            model_name="branch",
            name="bank_account_name",
            field=models.CharField(blank=True, max_length=150),
        ),
        migrations.AddField(
            model_name="branch",
            name="paystack_subaccount_code",
            field=models.CharField(blank=True, editable=False, max_length=100),
        ),
        migrations.AddField(
            model_name="order",
            name="service_fee",
            field=models.DecimalField(
                decimal_places=2,
                default=Decimal("0.00"),
                max_digits=8,
            ),
        ),
        migrations.AddField(
            model_name="order",
            name="receipt_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="order",
            name="branch_notified_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="order",
            name="collected_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="order",
            name="order_id",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.RunPython(assign_order_uuids, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="order",
            name="order_id",
            field=models.UUIDField(
                default=uuid.uuid4,
                editable=False,
                unique=True,
            ),
        ),
        migrations.AlterField(
            model_name="order",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Pending"),
                    ("confirmed", "Confirmed"),
                    ("completed", "Completed"),
                    ("collected", "Collected"),
                    ("cancelled", "Cancelled"),
                ],
                default="pending",
                max_length=20,
            ),
        ),
    ]

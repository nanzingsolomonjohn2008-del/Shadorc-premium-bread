import django.db.models.deletion
from django.db import migrations, models


def create_branch_categories(apps, schema_editor):
    branch_model = apps.get_model("shop", "Branch")
    category_model = apps.get_model("shop", "Category")
    product_model = apps.get_model("shop", "Product")
    shared_categories = list(
        category_model.objects.filter(branch__isnull=True).order_by("id")
    )

    for branch in branch_model.objects.all():
        for shared_category in shared_categories:
            branch_category, _ = category_model.objects.get_or_create(
                branch_id=branch.id,
                name=shared_category.name,
            )
            product_model.objects.filter(
                branch_id=branch.id,
                category_id=shared_category.id,
            ).update(category_id=branch_category.id)

    category_model.objects.filter(branch__isnull=True).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0007_order_shop_order_created_idx_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="category",
            name="branch",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="categories",
                to="shop.branch",
            ),
        ),
        migrations.AlterField(
            model_name="category",
            name="name",
            field=models.CharField(max_length=100),
        ),
        migrations.RunPython(
            create_branch_categories,
            migrations.RunPython.noop,
        ),
        migrations.AlterUniqueTogether(
            name="category",
            unique_together={("branch", "name")},
        ),
        migrations.AlterField(
            model_name="category",
            name="branch",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="categories",
                to="shop.branch",
            ),
        ),
    ]

from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from .cache_utils import invalidate_storefront_cache
from .models import (
    Branch,
    Category,
    PaystackSettings,
    Product,
    Service,
    SiteContent,
    SiteSettings,
)
from .paystack import (
    PaystackError,
    create_subaccount,
    get_secret_key,
    resolve_bank_account,
    update_subaccount,
)


_BANK_FIELDS = ("name", "bank_code", "account_number")

for model in (
    Branch,
    Category,
    Product,
    Service,
    SiteContent,
    SiteSettings,
    PaystackSettings,
):
    post_save.connect(
        invalidate_storefront_cache,
        sender=model,
        dispatch_uid=f"shop.invalidate_storefront_cache.save.{model.__name__}",
    )
    post_delete.connect(
        invalidate_storefront_cache,
        sender=model,
        dispatch_uid=f"shop.invalidate_storefront_cache.delete.{model.__name__}",
    )


@receiver(pre_save, sender=Branch)
def capture_previous_bank_details(sender, instance, **kwargs):
    if instance.pk:
        instance._previous_bank_details = sender.objects.filter(pk=instance.pk).values(
            *_BANK_FIELDS,
            "paystack_subaccount_code",
        ).first()
    else:
        instance._previous_bank_details = None


@receiver(post_save, sender=Branch)
def sync_branch_paystack_subaccount(sender, instance, created, **kwargs):
    if not instance.bank_code and not instance.account_number:
        return
    if not instance.bank_code or not instance.account_number:
        raise PaystackError("Set both the bank and 10-digit account number for this branch.")
    if not instance.account_number.isdigit() or len(instance.account_number) != 10:
        raise PaystackError("Branch bank account numbers must contain exactly 10 digits.")

    previous = getattr(instance, "_previous_bank_details", None)
    details_changed = not previous or any(
        previous[field] != getattr(instance, field) for field in _BANK_FIELDS
    )
    if not details_changed and instance.paystack_subaccount_code:
        return

    secret_key = get_secret_key()
    account = resolve_bank_account(
        secret_key,
        instance.account_number,
        instance.bank_code,
    )
    instance.bank_account_name = account["account_name"].strip()
    if instance.paystack_subaccount_code:
        update_subaccount(
            secret_key,
            instance.paystack_subaccount_code,
            instance.display_name,
            instance.bank_code,
            instance.account_number,
        )
    else:
        instance.paystack_subaccount_code = create_subaccount(
            secret_key,
            instance.display_name,
            instance.bank_code,
            instance.account_number,
        )
    instance.save(
        update_fields=["bank_account_name", "paystack_subaccount_code"]
    )

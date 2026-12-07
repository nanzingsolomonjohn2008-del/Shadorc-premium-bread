import base64
import hashlib
import uuid
from decimal import Decimal

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models

from .image_utils import optimize_image_field


phone_validator = RegexValidator(
    regex=r"^\+?[0-9][0-9\s-]{7,14}$",
    message="Enter a valid WhatsApp number, including country code.",
)


class Branch(models.Model):
    name = models.CharField(max_length=120, blank=True, default="")
    address = models.TextField(blank=True, default="")
    opening_hours = models.CharField(max_length=120, blank=True, default="")
    whatsapp_number = models.CharField(
        max_length=20,
        blank=True,
        validators=[phone_validator],
        help_text="Required only for WhatsApp orders. You can add this later.",
    )
    minimum_retailer_order_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Minimum retailer order subtotal for this branch. Set to 0 for no minimum.",
    )
    email = models.EmailField(
        blank=True,
        help_text="Address that receives paid-order notifications for this branch.",
    )
    bank_name = models.CharField(max_length=120, blank=True)
    bank_code = models.CharField(max_length=20, blank=True)
    account_number = models.CharField(max_length=10, blank=True)
    bank_account_name = models.CharField(max_length=150, blank=True)
    paystack_subaccount_code = models.CharField(
        max_length=100,
        blank=True,
        editable=False,
    )
    customer_care_number = models.CharField(
        max_length=30,
        blank=True,
        help_text="Customer care phone number displayed in the store footer.",
    )
    is_active = models.BooleanField(default=True)
    staff_user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="managed_branch",
        limit_choices_to={"is_staff": True, "is_superuser": False},
        help_text="Create a staff user first, then assign that login to this branch.",
    )

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.display_name

    @property
    def display_name(self):
        name = self.name.strip()
        if name:
            return name
        return f"Branch {self.pk:02d}" if self.pk else "Branch"

    @property
    def customer_care_tel(self):
        number = self.customer_care_number.strip()
        first_digit = next(
            (index for index, character in enumerate(number) if character.isdigit()),
            len(number),
        )
        digits = "".join(
            character
            for character in number
            if character in "0123456789"
        )
        has_international_prefix = "+" in number[:first_digit]
        return f"+{digits}" if has_international_prefix and digits else digits


class SiteSettings(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    store_image = models.ImageField(
        upload_to="store/",
        blank=True,
        verbose_name="Store Image",
        help_text="Main image displayed on the storefront home page.",
    )
    customer_care_number = models.CharField(max_length=30, blank=True)
    service_fee = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("50.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    developer_email = models.EmailField(blank=True)
    developer_whatsapp_number = models.CharField(
        max_length=30,
        blank=True,
        help_text="Include the country code. Spaces, +, and hyphens are accepted.",
    )

    class Meta:
        verbose_name = "Store settings"
        verbose_name_plural = "Store settings"

    def __str__(self):
        return "Store settings"

    def save(self, *args, **kwargs):
        optimize_image_field(self, "store_image", kwargs)
        super().save(*args, **kwargs)

    @property
    def developer_whatsapp_url(self):
        number = "".join(
            character
            for character in self.developer_whatsapp_number
            if character.isdigit()
        )
        return f"https://wa.me/{number}" if number else ""


class SiteContent(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    title = models.CharField(max_length=120, default="About Shadorc")
    subtitle = models.CharField(max_length=200, blank=True, default="Freshly baked in Jos")
    description = models.TextField(
        blank=True,
        default="We bake fresh bread and pastries for families and businesses across Jos. Visit one of our branches or order for pickup.",
    )
    image_url = models.URLField(blank=True, max_length=500)

    class Meta:
        verbose_name = "About & Services"
        verbose_name_plural = "About & Services"

    def __str__(self):
        return self.title


class Service(models.Model):
    title = models.CharField(max_length=120)
    description = models.TextField()
    icon_or_image = models.CharField(max_length=500, blank=True, default="")
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "id"]

    def __str__(self):
        return self.title


class PaystackSettings(models.Model):
    ENVIRONMENT_CHOICES = [
        ("test", "Test"),
        ("live", "Live"),
    ]

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    environment = models.CharField(max_length=4, choices=ENVIRONMENT_CHOICES, default="test")
    public_key = models.CharField(max_length=120, blank=True)
    encrypted_secret_key = models.TextField(blank=True, editable=False)

    class Meta:
        verbose_name = "Paystack settings"
        verbose_name_plural = "Paystack settings"

    def __str__(self):
        return "Paystack settings"

    @staticmethod
    def _fernet():
        secret = settings.SECRET_KEY
        if not secret or secret == "development-only-secret-key":
            raise ImproperlyConfigured(
                "Set a private DJANGO_SECRET_KEY before saving Paystack credentials."
            )
        key_material = f"shadorc-paystack-v1:{secret}".encode("utf-8")
        key = base64.urlsafe_b64encode(hashlib.sha256(key_material).digest())
        return Fernet(key)

    def set_secret_key(self, secret_key):
        self.encrypted_secret_key = (
            self._fernet().encrypt(secret_key.encode("utf-8")).decode("ascii")
            if secret_key
            else ""
        )

    def get_secret_key(self):
        if not self.encrypted_secret_key:
            return ""
        try:
            return self._fernet().decrypt(
                self.encrypted_secret_key.encode("ascii")
            ).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError) as error:
            raise ImproperlyConfigured(
                "Paystack secret key cannot be decrypted. Re-enter it in Paystack settings."
            ) from error


class EmailSettings(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    sender_email = models.EmailField(blank=True)
    encrypted_api_key = models.TextField(blank=True, editable=False)

    class Meta:
        verbose_name = "Email Settings"
        verbose_name_plural = "Email Settings"

    def __str__(self):
        return "Email Settings"

    @staticmethod
    def _fernet():
        secret = settings.SECRET_KEY
        if not secret or secret == "development-only-secret-key":
            raise ImproperlyConfigured(
                "Set a private DJANGO_SECRET_KEY before saving the Resend API key."
            )
        key_material = f"shadorc-resend-v1:{secret}".encode("utf-8")
        key = base64.urlsafe_b64encode(hashlib.sha256(key_material).digest())
        return Fernet(key)

    def set_api_key(self, api_key):
        self.encrypted_api_key = (
            self._fernet().encrypt(api_key.encode("utf-8")).decode("ascii")
            if api_key
            else ""
        )

    def get_api_key(self):
        if not self.encrypted_api_key:
            return ""
        try:
            return self._fernet().decrypt(
                self.encrypted_api_key.encode("ascii")
            ).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError) as error:
            raise ImproperlyConfigured(
                "Resend API key cannot be decrypted. Re-enter it in Email Settings."
            ) from error


class PasswordResetCode(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="password_reset_codes",
    )
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    verified_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class CustomerProfile(models.Model):
    ACCOUNT_TYPE_CHOICES = [
        ("customer", "Normal Customer"),
        ("retailer", "Retailer / Bulk Buyer"),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="customer_profile",
    )
    full_name = models.CharField(max_length=150)
    business_name = models.CharField(max_length=150, blank=True, default="")
    phone = models.CharField(max_length=20, validators=[phone_validator])
    account_type = models.CharField(
        max_length=10,
        choices=ACCOUNT_TYPE_CHOICES,
        default="customer",
    )

    def __str__(self):
        return self.full_name


class Category(models.Model):
    branch = models.ForeignKey(Branch, on_delete=models.CASCADE, related_name="categories")
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        unique_together = ("branch", "name")

    def __str__(self):
        return f"{self.name} - {self.branch.display_name}"


class Product(models.Model):
    ORDER_TYPE_CHOICES = [
        ("customer", "Normal Customer"),
        ("retailer", "Retailer / Bulk Order"),
    ]

    branch = models.ForeignKey(Branch, on_delete=models.CASCADE, related_name="products")
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    order_type = models.CharField(
        max_length=10,
        choices=ORDER_TYPE_CHOICES,
        default="customer",
        verbose_name="store section",
    )
    name = models.CharField(max_length=150)
    size = models.CharField(max_length=100)
    price = models.DecimalField(max_digits=12, decimal_places=2)
    description = models.TextField()
    image = models.ImageField(upload_to="products/")
    in_stock = models.BooleanField(default=True)
    stock_quantity = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["category", "name"]
        indexes = [
            models.Index(
                fields=["branch", "category", "in_stock"],
                name="shop_product_catalog_idx",
            ),
        ]

    def clean(self):
        super().clean()
        if (
            self.branch_id
            and self.category_id
            and self.category.branch_id != self.branch_id
        ):
            raise ValidationError({
                "category": "Choose a category that belongs to this branch."
            })

    def save(self, *args, **kwargs):
        optimize_image_field(self, "image", kwargs)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} - {self.branch.name}"


class Order(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("confirmed", "Confirmed"),
        ("completed", "Completed"),
        ("collected", "Collected"),
        ("cancelled", "Cancelled"),
    ]
    PAYMENT_METHOD_CHOICES = [
        ("whatsapp", "WhatsApp"),
        ("paystack", "Paystack"),
    ]
    ORDER_TYPE_CHOICES = Product.ORDER_TYPE_CHOICES

    branch = models.ForeignKey(Branch, on_delete=models.PROTECT)
    order_type = models.CharField(
        max_length=10,
        choices=ORDER_TYPE_CHOICES,
        default="customer",
    )
    order_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="orders",
    )
    customer_name = models.CharField(max_length=150)
    retailer_business_name = models.CharField(max_length=150, blank=True, default="")
    customer_phone = models.CharField(max_length=20)
    customer_email = models.EmailField(blank=True)
    hidden_from_customer = models.BooleanField(default=False)
    pickup_time = models.DateTimeField(null=True, blank=True)
    payment_method = models.CharField(
        max_length=10,
        choices=PAYMENT_METHOD_CHOICES,
        default="whatsapp",
    )
    payment_reference = models.CharField(max_length=100, blank=True, db_index=True)
    is_paid = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    service_fee = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    receipt_sent_at = models.DateTimeField(null=True, blank=True)
    branch_notified_at = models.DateTimeField(null=True, blank=True)
    collected_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["-created_at"], name="shop_order_created_idx"),
            models.Index(
                fields=["branch", "-created_at"],
                name="shop_order_branch_date_idx",
            ),
        ]

    def __str__(self):
        return f"Order #{self.id} - {self.customer_name}"

    @property
    def pickup_code(self):
        return f"ORD-{self.order_id}"

    @property
    def payment_total(self):
        return self.total_amount + self.service_fee


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    product_name = models.CharField(max_length=150)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    quantity = models.PositiveIntegerField(default=1)

    def __str__(self):
        return f"{self.quantity}x {self.product_name}"

    @property
    def line_total(self):
        return self.unit_price * self.quantity

# Create your models here.

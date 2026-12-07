from decimal import Decimal

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.models import LogEntry
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponseForbidden, JsonResponse
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.shortcuts import redirect
from .models import (
    Branch,
    Category,
    CustomerProfile,
    EmailSettings,
    Order,
    OrderItem,
    PaystackSettings,
    Product,
    SiteContent,
    SiteSettings,
)
from .paystack import (
    PaystackError,
    get_secret_key,
    list_nigerian_banks,
    resolve_bank_account,
)


@admin.register(SiteContent)
class SiteContentAdmin(admin.ModelAdmin):
    def get_urls(self):
        custom_urls = [
            path(
                "about-services/",
                self.admin_site.admin_view(self.about_services_view),
                name="shop_sitecontent_about_services",
            ),
        ]
        return custom_urls + super().get_urls()

    def about_services_view(self, request):
        if not request.user.is_superuser:
            return HttpResponseForbidden("Only superusers can manage site content.")
        context = {
            **self.admin_site.each_context(request),
            "title": "About & Services",
            "site_content_url": reverse("admin_site_content_api"),
            "services_url": reverse("admin_services_api"),
            "about_read_url": reverse("public_site_content"),
            "services_read_url": reverse("public_services"),
        }
        return TemplateResponse(
            request,
            "admin/shop/site_content_admin.html",
            context,
        )

    def changelist_view(self, request, extra_context=None):
        return redirect("admin:shop_sitecontent_about_services")

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return (
            request.user.is_active
            and request.user.is_superuser
            and not SiteContent.objects.exists()
        )

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    fields = ("store_image", "service_fee", "developer_whatsapp_number")

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser and not SiteSettings.objects.exists()

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False


class PaystackSettingsForm(forms.ModelForm):
    secret_key = forms.CharField(
        required=False,
        label="Secret API key",
        widget=forms.PasswordInput(render_value=False),
        help_text="Leave blank to keep the saved key. The key is encrypted before storage.",
    )

    class Meta:
        model = PaystackSettings
        fields = ("environment", "public_key")

    def clean_secret_key(self):
        secret_key = self.cleaned_data.get("secret_key", "")
        if secret_key:
            try:
                PaystackSettings._fernet()
            except ImproperlyConfigured as error:
                raise forms.ValidationError(str(error)) from error
        return secret_key

    def save(self, commit=True):
        instance = super().save(commit=False)
        secret_key = self.cleaned_data.get("secret_key")
        if secret_key:
            instance.set_secret_key(secret_key)
        if commit:
            instance.save()
        return instance


@admin.register(PaystackSettings)
class PaystackSettingsAdmin(admin.ModelAdmin):
    form = PaystackSettingsForm
    fields = (
        "environment",
        "public_key",
        "secret_key",
        "secret_key_configured",
    )
    readonly_fields = ("secret_key_configured",)

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return (
            request.user.is_active
            and request.user.is_superuser
            and not PaystackSettings.objects.exists()
        )

    def has_change_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(boolean=True, description="Secret key saved")
    def secret_key_configured(self, obj):
        return bool(obj and obj.encrypted_secret_key)


class EmailSettingsForm(forms.ModelForm):
    sender_email = forms.EmailField(
        required=False,
        label="Sender Email Address",
    )
    api_key = forms.CharField(
        required=False,
        label="Resend API Key",
        widget=forms.PasswordInput(render_value=False),
        help_text=(
            "Leave blank to keep the saved key. Saved keys are encrypted and take "
            "precedence over RESEND_API_KEY from the .env file or environment."
        ),
    )

    class Meta:
        model = EmailSettings
        fields = ("sender_email",)

    def clean_api_key(self):
        api_key = self.cleaned_data.get("api_key", "")
        if api_key:
            try:
                EmailSettings._fernet()
            except ImproperlyConfigured as error:
                raise forms.ValidationError(str(error)) from error
        return api_key

    def save(self, commit=True):
        instance = super().save(commit=False)
        api_key = self.cleaned_data.get("api_key")
        if api_key:
            instance.set_api_key(api_key)
        if commit:
            instance.save()
        return instance


@admin.register(EmailSettings)
class EmailSettingsAdmin(admin.ModelAdmin):
    form = EmailSettingsForm
    fields = ("sender_email", "api_key", "api_key_configured")
    readonly_fields = ("api_key_configured",)

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return (
            request.user.is_active
            and request.user.is_superuser
            and not EmailSettings.objects.exists()
        )

    def has_change_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(boolean=True, description="Resend API key saved")
    def api_key_configured(self, obj):
        return bool(obj and obj.encrypted_api_key)


@admin.register(CustomerProfile)
class CustomerProfileAdmin(admin.ModelAdmin):
    list_display = ("full_name", "business_name", "user", "phone", "account_type")
    search_fields = ("full_name", "business_name", "phone", "user__email")
    readonly_fields = ("user",)

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False


class ProductInline(admin.TabularInline):
    model = Product
    extra = 1
    fields = (
        "name",
        "size",
        "category",
        "order_type",
        "price",
        "in_stock",
        "stock_quantity",
        "image",
    )

    def get_formset(self, request, obj=None, **kwargs):
        formset_class = super().get_formset(request, obj, **kwargs)
        branch_id = obj.pk if obj else None

        class BranchProductFormSet(formset_class):
            def restrict_categories(self, form):
                if "category" in form.fields:
                    form.fields["category"].queryset = Category.objects.filter(
                        branch_id=branch_id
                    )

            def __init__(self, *args, **formset_kwargs):
                super().__init__(*args, **formset_kwargs)
                for form in self.forms:
                    self.restrict_categories(form)

            @property
            def empty_form(self):
                form = super().empty_form
                self.restrict_categories(form)
                return form

        return BranchProductFormSet


class CategoryInline(admin.TabularInline):
    model = Category
    extra = 1
    fields = ("name", "is_active")


class BranchOrderInline(admin.TabularInline):
    model = Order
    fk_name = "branch"
    extra = 0
    can_delete = False
    fields = ("id", "customer_name", "customer_phone", "customer_email", "order_type", "payment_method", "paid_at", "status", "is_paid", "total_amount", "created_at")
    readonly_fields = ("id", "customer_name", "customer_phone", "customer_email", "order_type", "payment_method", "paid_at", "status", "is_paid", "total_amount", "created_at")
    show_change_link = True


class BranchAdminForm(forms.ModelForm):
    bank_code = forms.ChoiceField(
        required=False,
        label="Bank Name",
        choices=(("", "Select a bank"),),
        help_text="Optional. Add bank details when this branch is ready to receive online payments.",
    )
    account_number = forms.RegexField(
        regex=r"^\d{10}$",
        required=False,
        label="Account Number",
        help_text="Optional. Required to enable online payments for this branch.",
        error_messages={"invalid": "Enter a 10-digit account number."},
    )
    bank_account_name = forms.CharField(
        required=False,
        label="Account Name",
        widget=forms.TextInput(attrs={"readonly": "readonly"}),
    )

    class Meta:
        model = Branch
        fields = (
            "name",
            "address",
            "opening_hours",
            "minimum_retailer_order_amount",
            "whatsapp_number",
            "email",
            "bank_code",
            "account_number",
            "bank_account_name",
            "customer_care_number",
            "staff_user",
            "is_active",
        )

    class Media:
        js = ("shop/branch_admin.js",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].label = "Branch Name"
        self.fields["address"].label = "Branch Location/Address"
        self.fields["email"].label = "Branch Payment Receipt Email"
        self.fields["email"].help_text = (
            "Payment receipts and paid-order notices with a QR scanner link go here. Assign a staff user so the scanner link can be used after signing in; if this is blank, the assigned staff user's email is used."
        )
        self.fields["bank_code"].widget.attrs["data-resolve-url"] = reverse(
            "admin:shop_branch_resolve_account"
        )
        if self.instance.pk and self.instance.paystack_subaccount_code:
            self.fields["bank_code"].required = True
            self.fields["account_number"].required = True
        if self.instance.bank_code and self.instance.bank_name:
            choices = list(self.fields["bank_code"].choices)
            choices.append((self.instance.bank_code, self.instance.bank_name))
            self.fields["bank_code"].choices = choices

    def clean(self):
        cleaned_data = super().clean()
        if self.errors:
            return cleaned_data

        bank_code = cleaned_data.get("bank_code")
        account_number = cleaned_data.get("account_number")
        if not bank_code and not account_number:
            return cleaned_data
        if not bank_code or not account_number:
            raise forms.ValidationError(
                "Choose a bank and enter its 10-digit account number."
            )

        bank_name = dict(self.fields["bank_code"].choices).get(bank_code)
        if not bank_name:
            self.add_error("bank_code", "Choose a bank from Paystack's bank list.")
            return cleaned_data

        staff_user = cleaned_data.get("staff_user")
        branch_email = (
            cleaned_data.get("email")
            or (staff_user.email if staff_user else "")
        )
        if not branch_email:
            self.add_error(
                "email",
                "Enter a notification email or assign a staff user with an email.",
            )
            return cleaned_data

        try:
            secret_key = get_secret_key()
            account = resolve_bank_account(secret_key, account_number, bank_code)
        except PaystackError as error:
            self.add_error(None, str(error))
            return cleaned_data

        cleaned_data["bank_name"] = bank_name
        cleaned_data["bank_account_name"] = account["account_name"].strip()
        return cleaned_data

    def clean_minimum_retailer_order_amount(self):
        return (
            self.cleaned_data.get("minimum_retailer_order_amount")
            or Decimal("0.00")
        )

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.bank_name = self.cleaned_data.get("bank_name", instance.bank_name)
        instance.bank_account_name = self.cleaned_data.get(
            "bank_account_name",
            instance.bank_account_name,
        )
        if commit:
            instance.save()
        return instance


@admin.register(Branch)
class BranchAdmin(admin.ModelAdmin):
    form = BranchAdminForm
    fields = (
        "name",
        "address",
        "opening_hours",
        "minimum_retailer_order_amount",
        "whatsapp_number",
        "email",
        "bank_code",
        "account_number",
        "bank_account_name",
        "paystack_subaccount_code",
        "customer_care_number",
        "staff_user",
        "is_active",
    )
    readonly_fields = ("paystack_subaccount_code",)
    list_display = (
        "name",
        "staff_user",
        "address",
        "opening_hours",
        "minimum_retailer_order_amount",
        "email",
        "whatsapp_number",
        "bank_name",
        "account_number",
        "customer_care_number",
        "is_active",
    )
    list_filter = ("is_active",)
    search_fields = ("name", "address", "whatsapp_number", "customer_care_number", "bank_account_name")
    inlines = [CategoryInline, ProductInline, BranchOrderInline]

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        try:
            banks = list_nigerian_banks(get_secret_key())
        except PaystackError as error:
            banks = []
            self.message_user(request, str(error), level=messages.ERROR)
        choices = [("", "Select a bank")]
        choices.extend((bank["code"], bank["name"]) for bank in banks)
        if obj and obj.bank_code and obj.bank_name and obj.bank_code not in dict(choices):
            choices.append((obj.bank_code, obj.bank_name))
        form.base_fields["bank_code"].choices = choices
        form.base_fields["bank_code"].widget.attrs["data-resolve-url"] = reverse(
            "admin:shop_branch_resolve_account"
        )
        return form

    def get_urls(self):
        custom_urls = [
            path(
                "resolve-account/",
                self.admin_site.admin_view(self.resolve_account_view),
                name="shop_branch_resolve_account",
            ),
        ]
        return custom_urls + super().get_urls()

    def resolve_account_view(self, request):
        if request.method != "POST":
            return JsonResponse({"error": "Use POST to verify an account."}, status=405)
        if not request.user.is_superuser:
            return JsonResponse({"error": "Not authorized."}, status=403)
        account_number = request.POST.get("account_number", "")
        bank_code = request.POST.get("bank_code", "")
        if not account_number.isdigit() or len(account_number) != 10 or not bank_code:
            return JsonResponse({"error": "Choose a bank and enter a 10-digit account number."}, status=400)
        try:
            account = resolve_bank_account(get_secret_key(), account_number, bank_code)
        except PaystackError as error:
            return JsonResponse({"error": str(error)}, status=400)
        return JsonResponse({"account_name": account["account_name"]})

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def save_model(self, request, obj, form, change):
        if obj.staff_user_id:
            obj.staff_user.is_staff = True
            obj.staff_user.save(update_fields=["is_staff"])
        super().save_model(request, obj, form, change)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "branch", "is_active")
    list_filter = ("branch", "is_active")
    search_fields = ("name",)

    def has_module_permission(self, request):
        return request.user.is_active and (
            request.user.is_superuser
            or Branch.objects.filter(staff_user=request.user).exists()
        )

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(branch__staff_user=request.user)

    def get_readonly_fields(self, request, obj=None):
        if request.user.is_superuser:
            return ()
        return tuple(field.name for field in self.model._meta.concrete_fields)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "branch", "category", "order_type", "size", "price", "in_stock", "stock_quantity")
    list_filter = ("branch", "category", "order_type", "in_stock")
    search_fields = ("name", "description")
    actions = ("mark_selected_out_of_stock", "mark_selected_in_stock")

    def has_module_permission(self, request):
        return request.user.is_active and (
            request.user.is_superuser
            or Branch.objects.filter(staff_user=request.user).exists()
        )

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_delete_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(branch__staff_user=request.user)

    def get_readonly_fields(self, request, obj=None):
        if request.user.is_superuser:
            return ()
        return (
            "branch",
            "category",
            "name",
            "size",
            "price",
            "description",
            "image",
            "stock_quantity",
        )

    @admin.action(description="Mark selected products out of stock")
    def mark_selected_out_of_stock(self, request, queryset):
        self._set_stock_status(request, queryset, False)

    @admin.action(description="Mark selected products in stock")
    def mark_selected_in_stock(self, request, queryset):
        self._set_stock_status(request, queryset, True)

    def _set_stock_status(self, request, queryset, in_stock):
        count = 0
        for product in queryset:
            if product.in_stock != in_stock:
                product.in_stock = in_stock
                product.save(update_fields=["in_stock"])
                self.log_change(
                    request,
                    product,
                    "Marked in stock" if in_stock else "Marked out of stock",
                )
                count += 1
        status = "in stock" if in_stock else "out of stock"
        self.message_user(request, f"{count} product(s) marked {status}.")


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ("product", "product_name", "unit_price", "quantity")


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "customer_name", "retailer_business_name", "customer_phone", "customer_email", "branch", "order_type", "payment_method", "payment_status", "paid_at", "status", "total_amount", "created_at")
    list_filter = ("status", "payment_method", "order_type", "is_paid", "branch", "created_at")
    search_fields = ("customer_name", "retailer_business_name", "customer_phone", "customer_email", "payment_reference")
    readonly_fields = ("branch", "order_type", "customer", "customer_name", "retailer_business_name", "customer_phone", "customer_email", "pickup_time", "payment_method", "payment_reference", "is_paid", "paid_at", "status", "total_amount", "created_at")
    inlines = [OrderItemInline]
    actions = ["mark_whatsapp_orders_as_paid"]

    def has_module_permission(self, request):
        return request.user.is_active and (
            request.user.is_superuser
            or Branch.objects.filter(staff_user=request.user).exists()
        )

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_delete_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(branch__staff_user=request.user)

    def get_list_filter(self, request):
        if request.user.is_superuser:
            return self.list_filter
        return ("status", "payment_method", "order_type", "is_paid", "created_at")

    @admin.display(boolean=True, description="Paid")
    def payment_status(self, obj):
        return obj.is_paid

    @admin.action(description="Mark selected WhatsApp orders as paid")
    def mark_whatsapp_orders_as_paid(self, request, queryset):
        orders = queryset.filter(payment_method="whatsapp", is_paid=False)
        updated = 0
        for order in orders:
            order.is_paid = True
            order.paid_at = timezone.now()
            order.save(update_fields=["is_paid", "paid_at"])
            self.log_change(request, order, "Marked WhatsApp payment as received")
            updated += 1
        self.message_user(request, f"{updated} WhatsApp order(s) marked as paid.")


@admin.register(LogEntry)
class LogEntryAdmin(admin.ModelAdmin):
    date_hierarchy = "action_time"
    list_display = ("action_time", "user", "content_type", "object_repr", "action_flag")
    list_filter = ("action_flag", "content_type")
    search_fields = ("object_repr", "change_message", "user__username")
    readonly_fields = tuple(field.name for field in LogEntry._meta.concrete_fields)

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

# Register your models here.

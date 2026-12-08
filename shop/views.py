import json
import base64
import hashlib
import hmac
import io
import logging
import secrets
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from django.contrib.admin.views.decorators import staff_member_required
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.validators import validate_email
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.db import transaction
from django.urls import reverse
from django.utils.encoding import force_str
from django.utils.http import (
    url_has_allowed_host_and_scheme,
    urlsafe_base64_decode,
)
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .email_utils import (
    ResendError,
    send_branch_order_email,
    send_order_email,
    send_password_reset_code,
)
from .forms import (
    BranchNotificationEmailForm,
    CustomerRegistrationForm,
    PasswordResetCodeForm,
    PasswordResetRequestForm,
    PasswordResetSetPasswordForm,
    RetailerRegistrationForm,
    ServiceForm,
    SiteContentForm,
)
from .cache_utils import STOREFRONT_CACHE_TIMEOUT
from .models import (
    Branch,
    Category,
    CustomerProfile,
    Order,
    OrderItem,
    PasswordResetCode,
    PaystackSettings,
    Product,
    Service,
    SiteContent,
    SiteSettings,
)
from .paystack import (
    PaystackError,
    build_branch_split,
    initialize_transaction,
    verify_transaction,
)
from .throttling import rate_limit

logger = logging.getLogger(__name__)

PASSWORD_RESET_CODE_LIFETIME = timedelta(minutes=10)
PASSWORD_RESET_CODE_MAX_ATTEMPTS = 5
MAX_CHECKOUT_ITEMS = 100
MAX_CHECKOUT_QUANTITY = 10000


def home(request):
    order_type = "customer"
    if request.user.is_authenticated:
        profile = CustomerProfile.objects.filter(user=request.user).first()
        if profile and profile.account_type == "retailer":
            order_type = "retailer"
    return _render_store(request, order_type)


def about_page(request):
    return render(request, "shop/about.html", {
        "site_content": _about_content_payload(),
    })


def services_page(request):
    return render(request, "shop/services.html", {
        "services": Service.objects.order_by("display_order", "id"),
    })


def _about_content_payload():
    content = SiteContent.objects.filter(pk=1).first()
    if not content:
        content = SiteContent()
    return {
        "title": content.title,
        "subtitle": content.subtitle,
        "description": content.description,
        "image_url": content.image_url,
    }


@require_GET
def public_site_content(request):
    content = cache.get_or_set(
        "homepage:about",
        _about_content_payload,
        timeout=STOREFRONT_CACHE_TIMEOUT,
    )
    return JsonResponse(content)


def _service_payloads():
    return list(
        Service.objects.order_by("display_order", "id").values(
            "id",
            "title",
            "description",
            "icon_or_image",
            "display_order",
        )
    )


@require_GET
def public_services(request):
    services = cache.get_or_set(
        "homepage:services",
        _service_payloads,
        timeout=STOREFRONT_CACHE_TIMEOUT,
    )
    return JsonResponse({"services": services})


def _site_content_admin_error(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Admin login is required."}, status=401)
    if not request.user.is_active or not request.user.is_staff or not request.user.is_superuser:
        return JsonResponse({"error": "Only active superusers can manage site content."}, status=403)
    return None


def _request_json_object(request):
    if len(request.body) > 65536:
        raise ValueError("The request is too large.")
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("Send valid JSON.") from error
    if not isinstance(payload, dict):
        raise ValueError("Send a JSON object.")
    return payload


def _form_errors(form):
    return {
        field: [error["message"] for error in errors]
        for field, errors in form.errors.get_json_data().items()
    }


@require_http_methods(["POST", "PUT"])
def admin_site_content_api(request):
    denied = _site_content_admin_error(request)
    if denied:
        return denied
    try:
        payload = _request_json_object(request)
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)

    content, _ = SiteContent.objects.get_or_create(pk=1)
    form = SiteContentForm(payload, instance=content)
    if not form.is_valid():
        return JsonResponse({"errors": _form_errors(form)}, status=400)
    content = form.save()
    return JsonResponse(_about_content_payload())


@require_POST
def admin_services_api(request):
    denied = _site_content_admin_error(request)
    if denied:
        return denied
    try:
        payload = _request_json_object(request)
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)

    form = ServiceForm(payload)
    if not form.is_valid():
        return JsonResponse({"errors": _form_errors(form)}, status=400)
    service = form.save()
    return JsonResponse({
        "id": service.id,
        "title": service.title,
        "description": service.description,
        "icon_or_image": service.icon_or_image,
        "display_order": service.display_order,
    }, status=201)


@require_http_methods(["PUT", "DELETE"])
def admin_service_detail_api(request, service_id):
    denied = _site_content_admin_error(request)
    if denied:
        return denied
    service = Service.objects.filter(pk=service_id).first()
    if not service:
        return JsonResponse({"error": "Service not found."}, status=404)
    if request.method == "DELETE":
        service.delete()
        return JsonResponse({"deleted": True})

    try:
        payload = _request_json_object(request)
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)
    form = ServiceForm(payload, instance=service)
    if not form.is_valid():
        return JsonResponse({"errors": _form_errors(form)}, status=400)
    service = form.save()
    return JsonResponse({
        "id": service.id,
        "title": service.title,
        "description": service.description,
        "icon_or_image": service.icon_or_image,
        "display_order": service.display_order,
    })


def _render_store(request, order_type):
    def load_storefront_data():
        branches = list(Branch.objects.filter(is_active=True))
        categories = list(
            Category.objects.filter(
                is_active=True,
                branch__is_active=True,
            ).select_related("branch")
        )
        featured_products = []
        if order_type == "customer":
            featured_products = list(
                Product.objects.filter(
                    branch__is_active=True,
                    order_type="customer",
                    category__is_active=True,
                )
                .select_related("branch", "category")
                .order_by("id")[:4]
            )
        products = list(
            Product.objects.filter(
                branch__is_active=True,
                category__is_active=True,
                order_type=order_type,
            ).select_related("branch", "category")
        )
        return {
            "branches": branches,
            "categories": categories,
            "featured_products": featured_products,
            "products": products,
        }

    storefront_data = cache.get_or_set(
        f"storefront:data:{order_type}",
        load_storefront_data,
        timeout=STOREFRONT_CACHE_TIMEOUT,
    )

    def load_site_settings():
        return SiteSettings.objects.get_or_create(pk=1)[0]

    site_settings = cache.get_or_set(
        "storefront:site-settings",
        load_site_settings,
        timeout=STOREFRONT_CACHE_TIMEOUT,
    )
    paystack_enabled = cache.get_or_set(
        "storefront:paystack-enabled",
        lambda: PaystackSettings.objects.filter(pk=1)
        .exclude(public_key="")
        .exclude(encrypted_secret_key="")
        .exists(),
        timeout=STOREFRONT_CACHE_TIMEOUT,
    )
    customer_profile = None
    if request.user.is_authenticated:
        customer_profile = CustomerProfile.objects.filter(user=request.user).first()
    return render(request, "shop/index.html", {
        **storefront_data,
        "site_settings": site_settings,
        "customer_profile": customer_profile,
        "current_order_type": order_type,
        "service_fee": site_settings.service_fee,
        "paystack_enabled": paystack_enabled,
    })


def _has_retailer_details(profile, user):
    return bool(
        profile
        and profile.full_name.strip()
        and profile.business_name.strip()
        and profile.phone.strip()
        and user.email.strip()
    )


@login_required(login_url="customer_login")
def retailer_order(request):
    profile = CustomerProfile.objects.filter(user=request.user).first()
    if not _has_retailer_details(profile, request.user):
        return redirect("retailer_registration")
    if profile.account_type != "retailer":
        profile.account_type = "retailer"
        profile.save(update_fields=["account_type"])
    return _render_store(request, "retailer")


@login_required(login_url="customer_login")
def retailer_registration(request):
    profile = CustomerProfile.objects.filter(user=request.user).first()
    if _has_retailer_details(profile, request.user):
        return redirect("retailer_order")

    initial = {
        "full_name": profile.full_name if profile else request.user.get_full_name(),
        "business_name": profile.business_name if profile else "",
        "phone": profile.phone if profile else "",
        "email": request.user.email,
    }
    form = RetailerRegistrationForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            first_name, _, last_name = form.cleaned_data["full_name"].partition(" ")
            request.user.first_name = first_name
            request.user.last_name = last_name
            request.user.email = form.cleaned_data["email"]
            request.user.save(update_fields=["first_name", "last_name", "email"])
            profile, _ = CustomerProfile.objects.get_or_create(
                user=request.user,
                defaults={
                    "full_name": form.cleaned_data["full_name"],
                    "phone": form.cleaned_data["phone"],
                    "account_type": "retailer",
                },
            )
            profile.full_name = form.cleaned_data["full_name"]
            profile.business_name = form.cleaned_data["business_name"]
            profile.phone = form.cleaned_data["phone"]
            profile.account_type = "retailer"
            profile.save(
                update_fields=[
                    "full_name",
                    "business_name",
                    "phone",
                    "account_type",
                ]
            )
        return redirect("retailer_order")
    return render(request, "shop/retailer_registration.html", {"form": form})


@login_required(login_url="customer_login")
@require_POST
def switch_to_customer(request):
    profile = get_object_or_404(CustomerProfile, user=request.user)
    if profile.account_type != "customer":
        profile.account_type = "customer"
        profile.save(update_fields=["account_type"])
    return redirect("home")


@rate_limit("customer-registration", limit=5, period=3600)
def register_customer(request):
    if request.user.is_authenticated:
        return redirect("home")
    form = CustomerRegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        return redirect("home")
    return render(request, "shop/register.html", {"form": form})


@rate_limit("customer-login", limit=10, period=60)
def customer_login(request):
    if request.user.is_authenticated:
        return redirect("home")
    form = AuthenticationForm(request, data=request.POST or None)
    form.fields["username"].label = "Email"
    form.fields["username"].widget.attrs["class"] = (
        "mt-2 w-full rounded-lg border border-stone-300 px-3 py-3"
    )
    form.fields["password"].widget.attrs["class"] = (
        "mt-2 w-full rounded-lg border border-stone-300 px-3 py-3"
    )
    if request.method == "POST" and form.is_valid():
        login(request, form.get_user())
        redirect_to = request.POST.get("next") or request.GET.get("next")
        if redirect_to and url_has_allowed_host_and_scheme(
            redirect_to,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(redirect_to)
        return redirect("home")
    return render(request, "shop/login.html", {"form": form})


@rate_limit("password-reset-request", limit=10, period=3600)
def password_reset_request(request):
    form = PasswordResetRequestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        request.session.pop("password_reset_user_id", None)
        request.session.pop("password_reset_code_id", None)
        email = form.cleaned_data["email"]
        user_model = get_user_model()
        user = user_model._default_manager.filter(
            email__iexact=email,
            is_active=True,
        ).order_by("pk").first()
        if user and user.has_usable_password():
            code = f"{secrets.randbelow(1_000_000):06d}"
            PasswordResetCode.objects.filter(user=user).delete()
            reset_code = PasswordResetCode.objects.create(
                user=user,
                code_hash=make_password(code),
                expires_at=timezone.now() + PASSWORD_RESET_CODE_LIFETIME,
            )
            try:
                send_password_reset_code(user.email, code)
            except ResendError:
                logger.exception("Could not send a password reset code through Resend.")
                reset_code.delete()
            else:
                request.session["password_reset_user_id"] = user.pk
        return redirect("password_reset_done")
    return render(request, "shop/password_reset_form.html", {"form": form})


@rate_limit("password-reset-code", limit=10, period=600)
def password_reset_done(request):
    form = PasswordResetCodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user_id = request.session.get("password_reset_user_id")
        now = timezone.now()
        with transaction.atomic():
            reset_code = (
                PasswordResetCode.objects.select_for_update()
                .filter(user_id=user_id, used_at__isnull=True)
                .order_by("-created_at")
                .first()
                if user_id
                else None
            )
            if (
                reset_code
                and reset_code.expires_at > now
                and reset_code.attempts < PASSWORD_RESET_CODE_MAX_ATTEMPTS
                and check_password(form.cleaned_data["code"], reset_code.code_hash)
            ):
                reset_code.verified_at = now
                reset_code.save(update_fields=["verified_at"])
                request.session.pop("password_reset_user_id", None)
                request.session["password_reset_code_id"] = reset_code.pk
                return redirect("password_reset_set_password")
            if (
                reset_code
                and reset_code.expires_at > now
                and reset_code.attempts < PASSWORD_RESET_CODE_MAX_ATTEMPTS
            ):
                reset_code.attempts += 1
                reset_code.save(update_fields=["attempts"])
        form.add_error(None, "That code is invalid or expired. Request a new code.")
    return render(request, "shop/password_reset_done.html", {"form": form})


def _verified_password_reset_code(request, lock=False):
    reset_code_id = request.session.get("password_reset_code_id")
    if not reset_code_id:
        return None
    queryset = PasswordResetCode.objects.filter(
        pk=reset_code_id,
        verified_at__isnull=False,
        used_at__isnull=True,
        expires_at__gt=timezone.now(),
        user__is_active=True,
    ).select_related("user")
    if lock:
        queryset = queryset.select_for_update()
    return queryset.first()


def password_reset_set_password(request):
    if request.method == "POST":
        with transaction.atomic():
            reset_code = _verified_password_reset_code(request, lock=True)
            if not reset_code or not reset_code.user.has_usable_password():
                request.session.pop("password_reset_code_id", None)
                return render(
                    request,
                    "shop/password_reset_set_password.html",
                    {"invalid_code": True},
                )
            user_model = get_user_model()
            user = (
                user_model._default_manager.select_for_update()
                .filter(pk=reset_code.user_id, is_active=True)
                .first()
            )
            if not user:
                request.session.pop("password_reset_code_id", None)
                return render(
                    request,
                    "shop/password_reset_set_password.html",
                    {"invalid_code": True},
                )
            form = PasswordResetSetPasswordForm(user, request.POST)
            if form.is_valid():
                user = form.save()
                reset_code.used_at = timezone.now()
                reset_code.save(update_fields=["used_at"])
                request.session.pop("password_reset_code_id", None)
                login(request, user)
                return redirect("password_reset_complete")
    else:
        reset_code = _verified_password_reset_code(request)
        if not reset_code or not reset_code.user.has_usable_password():
            request.session.pop("password_reset_code_id", None)
            return render(
                request,
                "shop/password_reset_set_password.html",
                {"invalid_code": True},
            )
        form = PasswordResetSetPasswordForm(reset_code.user)
    return render(
        request,
        "shop/password_reset_set_password.html",
        {"form": form},
    )


def password_reset_confirm(request, uidb64, token):
    user_model = get_user_model()
    try:
        user_id = force_str(urlsafe_base64_decode(uidb64))
        user = user_model._default_manager.get(pk=user_id)
    except (
        TypeError,
        ValueError,
        OverflowError,
        UnicodeDecodeError,
        ValidationError,
        user_model.DoesNotExist,
    ):
        user = None

    if (
        not user
        or not user.is_active
        or not default_token_generator.check_token(user, token)
    ):
        return render(
            request,
            "shop/password_reset_confirm.html",
            {"invalid_link": True},
        )

    if request.method == "POST":
        with transaction.atomic():
            locked_user = (
                user_model._default_manager.select_for_update()
                .filter(pk=user.pk, is_active=True)
                .first()
            )
            if not locked_user or not default_token_generator.check_token(
                locked_user,
                token,
            ):
                return render(
                    request,
                    "shop/password_reset_confirm.html",
                    {"invalid_link": True},
                )
            form = PasswordResetSetPasswordForm(locked_user, request.POST)
            if form.is_valid():
                form.save()
                return redirect("password_reset_complete")
    else:
        form = PasswordResetSetPasswordForm(user)
    return render(request, "shop/password_reset_confirm.html", {"form": form})


def password_reset_complete(request):
    return render(request, "shop/password_reset_complete.html")


@require_POST
def customer_logout(request):
    logout(request)
    return redirect("home")


@login_required
def customer_orders(request):
    orders = (
        Order.objects.filter(customer=request.user, hidden_from_customer=False)
        .select_related("branch")
        .prefetch_related("items")
    )
    return render(request, "shop/order_history.html", {"orders": orders})


@login_required
@require_POST
def hide_customer_order(request, order_id):
    order = get_object_or_404(
        Order,
        id=order_id,
        customer=request.user,
        hidden_from_customer=False,
    )
    order.hidden_from_customer = True
    order.save(update_fields=["hidden_from_customer"])
    return redirect("customer_orders")


@login_required
def customer_profile_settings(request):
    profile = get_object_or_404(CustomerProfile, user=request.user)
    return render(request, "shop/profile_settings.html", {"profile": profile})


class CheckoutError(Exception):
    pass


def _read_checkout_payload(request):
    if len(request.body) > 1_000_000:
        raise CheckoutError("The order request is too large.")
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise CheckoutError("Invalid request.")
    if not isinstance(payload, dict):
        raise CheckoutError("Invalid request.")
    return payload


def _prepare_checkout(request, payload, require_whatsapp=False):
    customer_profile = None
    if request.user.is_authenticated:
        customer_profile = CustomerProfile.objects.filter(user=request.user).first()
    customer_name = (
        customer_profile.full_name
        if customer_profile
        else str(payload.get("customer_name", "")).strip()
    )
    customer_phone = (
        customer_profile.phone
        if customer_profile
        else str(payload.get("customer_phone", "")).strip()
    )
    customer_email = (
        request.user.email
        if customer_profile
        else str(payload.get("customer_email", "")).strip()
    )
    account_type = (
        customer_profile.account_type
        if customer_profile
        else "customer"
    )
    retailer_business_name = (
        customer_profile.business_name
        if customer_profile and account_type == "retailer"
        else ""
    )
    items = payload.get("items", [])

    if not customer_name:
        raise CheckoutError("Your name is required.")
    if len(customer_name) > 150:
        raise CheckoutError("Your name must be 150 characters or fewer.")
    if not customer_phone:
        raise CheckoutError("Your phone number is required.")
    if len(customer_phone) > 20:
        raise CheckoutError("Your phone number must be 20 characters or fewer.")
    if not customer_email and not require_whatsapp:
        raise CheckoutError("Your email address is required for the order receipt.")
    if customer_email and len(customer_email) > 254:
        raise CheckoutError("Your email address is too long.")
    if customer_email:
        try:
            validate_email(customer_email)
        except ValidationError:
            raise CheckoutError("Enter a valid email address.")
    if not isinstance(items, list) or not items:
        raise CheckoutError("Your cart is empty.")
    if len(items) > MAX_CHECKOUT_ITEMS:
        raise CheckoutError("Your cart contains too many items.")

    requested_quantities = {}
    for entry in items:
        if not isinstance(entry, dict):
            raise CheckoutError("Invalid cart item.")
        values = (entry.get("id"), entry.get("branchId"), entry.get("quantity"))
        if any(isinstance(value, bool) or not isinstance(value, (int, str)) for value in values):
            raise CheckoutError("Invalid cart item.")
        try:
            product_id, branch_id, quantity = (int(value) for value in values)
        except (TypeError, ValueError):
            raise CheckoutError("Invalid cart item.")
        if (
            product_id <= 0
            or branch_id <= 0
            or quantity <= 0
            or quantity > MAX_CHECKOUT_QUANTITY
        ):
            raise CheckoutError("Each item quantity must be between 1 and 10,000.")
        if product_id in requested_quantities and requested_quantities[product_id][0] != branch_id:
            raise CheckoutError("A cart item has an invalid branch.")
        total_quantity = (
            requested_quantities.get(product_id, (branch_id, 0))[1] + quantity
        )
        if total_quantity > MAX_CHECKOUT_QUANTITY:
            raise CheckoutError("The quantity for an item is too large.")
        requested_quantities[product_id] = (
            branch_id,
            total_quantity,
        )

    products = Product.objects.select_for_update().filter(
        id__in=requested_quantities,
        in_stock=True,
    ).select_related("branch").order_by("id")
    products_by_id = {product.id: product for product in products}

    branch_orders = {}
    for product_id, (branch_id, quantity) in requested_quantities.items():
        product = products_by_id.get(product_id)
        if not product or product.branch_id != branch_id:
            raise CheckoutError("A product in your cart is no longer available.")
        if product.order_type == "retailer" and account_type != "retailer":
            raise CheckoutError(
                "Retailer / Bulk Order products require a retailer account."
            )
        if product.order_type == "retailer" and not _has_retailer_details(
            customer_profile,
            request.user,
        ):
            raise CheckoutError(
                "Complete your retailer registration before placing a bulk order."
            )
        if product.stock_quantity and quantity > product.stock_quantity:
            raise CheckoutError(
                f"Only {product.stock_quantity} of {product.name} remain. "
                "Update your cart and try again."
            )
        branch_orders.setdefault((branch_id, product.order_type), []).append(
            (product, quantity)
        )

    branch_records = {
        branch.id: branch
        for branch in Branch.objects.filter(
            id__in={branch_id for branch_id, _ in branch_orders},
            is_active=True,
        )
    }
    if len(branch_records) != len({branch_id for branch_id, _ in branch_orders}):
        raise CheckoutError("A branch in your cart is no longer available.")
    retailer_branch_ids = {
        branch_id
        for branch_id, order_type in branch_orders
        if order_type == "retailer"
    }
    for branch_id in retailer_branch_ids:
        branch = branch_records[branch_id]
        branch_items = branch_orders[(branch_id, "retailer")]
        subtotal = sum(
            (product.price * quantity for product, quantity in branch_items),
            Decimal("0"),
        )
        if subtotal < branch.minimum_retailer_order_amount:
            raise CheckoutError(
                f"{branch.display_name} requires a minimum retailer order of "
                f"₦{branch.minimum_retailer_order_amount:,.2f}. "
                f"Your subtotal is ₦{subtotal:,.2f}."
            )
    pickup_time = None
    if retailer_branch_ids:
        pickup_date = payload.get("pickup_date")
        pickup_clock = payload.get("pickup_time")
        if not isinstance(pickup_date, str) or not isinstance(pickup_clock, str):
            raise CheckoutError("Choose a pickup date and time for your retailer order.")
        try:
            pickup_time = timezone.make_aware(
                datetime.strptime(
                    f"{pickup_date}T{pickup_clock}",
                    "%Y-%m-%dT%H:%M",
                ),
                timezone.get_current_timezone(),
            )
        except ValueError:
            raise CheckoutError("Enter a valid pickup date and time.")
        if pickup_time <= timezone.now():
            raise CheckoutError("Pickup date and time must be in the future.")
    if not require_whatsapp:
        for branch in branch_records.values():
            if not branch.paystack_subaccount_code:
                raise CheckoutError(
                    f"{branch.display_name} is not configured to receive online payments yet."
                )
    if require_whatsapp:
        for branch in branch_records.values():
            digits = "".join(
                character for character in branch.whatsapp_number
                if character.isdigit()
            )
            if not digits:
                raise CheckoutError(
                    f"{branch.display_name} does not have a valid WhatsApp number."
                )

    return {
        "customer": request.user if request.user.is_authenticated else None,
        "customer_name": customer_name,
        "customer_phone": customer_phone,
        "customer_email": customer_email,
        "retailer_business_name": retailer_business_name,
        "branch_orders": branch_orders,
        "branch_records": branch_records,
        "pickup_time": pickup_time,
    }


def _create_orders(checkout, payment_method, reference="", service_fee=Decimal("0.00")):
    orders = []
    whatsapp_links = []
    for order_index, ((branch_id, order_type), branch_items) in enumerate(
        checkout["branch_orders"].items()
    ):
        branch = checkout["branch_records"][branch_id]
        total = sum(
            (product.price * quantity for product, quantity in branch_items),
            Decimal("0"),
        )
        order = Order.objects.create(
            branch=branch,
            order_type=order_type,
            customer=checkout["customer"],
            customer_name=checkout["customer_name"],
            retailer_business_name=(
                checkout["retailer_business_name"]
                if order_type == "retailer"
                else ""
            ),
            customer_phone=checkout["customer_phone"],
            customer_email=(
                checkout["customer_email"]
                if payment_method == "paystack" or order_type == "retailer"
                else ""
            ),
            pickup_time=(
                checkout["pickup_time"] if order_type == "retailer" else None
            ),
            payment_method=payment_method,
            payment_reference=reference,
            total_amount=total,
            service_fee=service_fee if order_index == 0 else Decimal("0.00"),
        )
        orders.append(order)
        whatsapp_lines = [
            "*Hello! I would like to place an order for Shop Pickup:*",
            f"*Branch ID: {branch.id}*",
            f"*Pickup Branch: {branch.display_name}*",
            f"*Pickup Address: {branch.address or 'Address not provided'}*",
            f"*Branch Hours: {branch.opening_hours or 'Hours not provided'}*",
            f"*Order Type: {order_type}*",
        ]
        if order_type == "retailer":
            pickup_time = timezone.localtime(checkout["pickup_time"])
            whatsapp_lines.append(
                f"*Pickup Date and Time: {pickup_time.strftime('%d %b %Y, %I:%M %p')}*"
            )
        for product, quantity in branch_items:
            OrderItem.objects.create(
                order=order,
                product=product,
                product_name=product.name,
                unit_price=product.price,
                quantity=quantity,
            )
            if payment_method == "whatsapp" and product.stock_quantity:
                product.stock_quantity -= quantity
                if product.stock_quantity == 0:
                    product.in_stock = False
                    product.save(update_fields=["stock_quantity", "in_stock"])
                else:
                    product.save(update_fields=["stock_quantity"])
            whatsapp_lines.append(
                f"*- {quantity}x {product.name} ({format_naira(product.price * quantity)})*"
            )
        if payment_method == "whatsapp":
            whatsapp_lines.extend([
                f"*Total: {format_naira(total)}*",
                f"*Customer Name: {checkout['customer_name']}*",
            ])
            if order_type == "retailer":
                whatsapp_lines.extend([
                    f"*Business Name: {checkout['retailer_business_name']}*",
                    f"*Customer Phone: {checkout['customer_phone']}*",
                    f"*Customer Email: {checkout['customer_email']}*",
                ])
            digits = "".join(
                character for character in branch.whatsapp_number
                if character.isdigit()
            )
            whatsapp_links.append({
                "order_id": order.id,
                "branch_id": branch.id,
                "branch_name": branch.display_name,
                "order_type": order_type,
                "whatsapp_url": (
                    f"https://wa.me/{digits}"
                    f"?text={quote(chr(10).join(whatsapp_lines))}"
                ),
            })
    return orders, whatsapp_links


@require_POST
@rate_limit("order-create", limit=20, period=60)
def create_order(request):
    try:
        payload = _read_checkout_payload(request)
        with transaction.atomic():
            checkout = _prepare_checkout(request, payload, require_whatsapp=True)
            orders, result_orders = _create_orders(checkout, "whatsapp")
    except CheckoutError as error:
        return JsonResponse({"error": str(error)}, status=400)

    return JsonResponse({"orders": result_orders})


def _paystack_secret_key():
    configuration = PaystackSettings.objects.filter(pk=1).first()
    if not configuration or not configuration.public_key or not configuration.encrypted_secret_key:
        raise PaystackError("Online payment is not configured yet.")
    try:
        secret_key = configuration.get_secret_key()
    except ImproperlyConfigured as error:
        raise PaystackError(
            "Paystack credentials need to be entered again by the main admin."
        ) from error
    if not secret_key:
        raise PaystackError("Online payment is not configured yet.")
    return secret_key


@require_POST
@rate_limit("paystack-initialize", limit=10, period=60)
def initialize_paystack_payment(request):
    try:
        secret_key = _paystack_secret_key()
    except PaystackError as error:
        return JsonResponse({"error": str(error)}, status=503)
    checkout_settings, _ = SiteSettings.objects.get_or_create(pk=1)
    service_fee = checkout_settings.service_fee
    try:
        payload = _read_checkout_payload(request)
        with transaction.atomic():
            checkout = _prepare_checkout(request, payload)
            amount = sum(
                (
                    product.price * quantity
                    for branch_items in checkout["branch_orders"].values()
                    for product, quantity in branch_items
                ),
                Decimal("0"),
            ) + service_fee
            if amount <= 0:
                raise CheckoutError("The order total must be greater than zero.")
            reference = f"shadorc-{secrets.token_urlsafe(24)}"
            orders, _ = _create_orders(
                checkout,
                "paystack",
                reference,
                service_fee=service_fee,
            )
            metadata = {
                "customer_name": checkout["customer_name"],
                "customer_phone": checkout["customer_phone"],
                "orders": [
                    {
                        "order_id": order.id,
                        "branch_id": order.branch_id,
                        "order_type": order.order_type,
                        "branch": order.branch.display_name,
                        "pickup_address": order.branch.address or "Address not provided",
                        "branch_hours": order.branch.opening_hours or "Hours not provided",
                        "amount": str(order.total_amount),
                        "service_fee": str(order.service_fee),
                        "retailer_business_name": order.retailer_business_name,
                        "pickup_time": (
                            timezone.localtime(order.pickup_time).isoformat()
                            if order.pickup_time
                            else None
                        ),
                    }
                    for order in orders
                ],
            }
    except CheckoutError as error:
        return JsonResponse({"error": str(error)}, status=400)

    try:
        split_code = build_branch_split(secret_key, orders)
        authorization_url = initialize_transaction(
            secret_key,
            checkout["customer_email"],
            int(amount * 100),
            reference,
            request.build_absolute_uri(reverse("paystack_callback")),
            metadata,
            split_code=split_code,
            transaction_charge=int(service_fee * 100) if service_fee > 0 else None,
        )
    except PaystackError as error:
        Order.objects.filter(payment_reference=reference).delete()
        return JsonResponse({"error": str(error)}, status=503)
    return JsonResponse({"authorization_url": authorization_url})


def _verify_and_mark_paystack_paid(reference):
    if not reference or len(reference) > 100:
        raise PaystackError("The payment reference is invalid.")
    data = verify_transaction(_paystack_secret_key(), reference)
    if not isinstance(data, dict) or data.get("status") != "success":
        raise PaystackError("Paystack has not confirmed this payment.")

    orders = list(
        Order.objects.filter(payment_reference=reference)
        .select_related("branch")
        .prefetch_related("items")
    )
    if not orders:
        raise PaystackError("The order for this payment could not be found.")
    if any(order.payment_method != "paystack" for order in orders):
        raise PaystackError("The payment reference does not match an online order.")
    expected_amount = sum((order.payment_total for order in orders), Decimal("0"))
    if (
        data.get("reference") != reference
        or data.get("currency") != "NGN"
        or data.get("amount") != int(expected_amount * 100)
        or not isinstance(data.get("customer"), dict)
        or str(data["customer"].get("email", "")).lower()
        != orders[0].customer_email.lower()
    ):
        raise PaystackError("The payment details do not match this order.")

    newly_paid = False
    with transaction.atomic():
        locked_orders = list(
            Order.objects.select_for_update()
            .filter(payment_reference=reference)
            .order_by("id")
        )
        if not locked_orders:
            raise PaystackError("The order for this payment could not be found.")
        if not all(order.is_paid for order in locked_orders):
            newly_paid = True
            now = timezone.now()
            product_ids = {
                item.product_id
                for order in locked_orders
                for item in order.items.all()
            }
            products = {
                product.id: product
                for product in Product.objects.select_for_update()
                .filter(id__in=product_ids)
                .order_by("id")
            }
            for order in locked_orders:
                if order.is_paid:
                    continue
                order.is_paid = True
                order.paid_at = now
                order.status = "confirmed"
                order.save(update_fields=["is_paid", "paid_at", "status"])
                for item in order.items.all():
                    product = products.get(item.product_id)
                    if product and product.stock_quantity:
                        product.stock_quantity = max(
                            0,
                            product.stock_quantity - item.quantity,
                        )
                        if product.stock_quantity == 0:
                            product.in_stock = False
                            product.save(update_fields=["stock_quantity", "in_stock"])
                        else:
                            product.save(update_fields=["stock_quantity"])
    orders = list(
        Order.objects.filter(payment_reference=reference)
        .select_related("branch")
        .prefetch_related("items")
    )
    return orders, newly_paid


def _receipt_url(request, order):
    return request.build_absolute_uri(
        reverse("payment_receipt", args=[order.order_id])
    )


def _verification_url(request, order):
    return request.build_absolute_uri(
        reverse("branch_verify_order", args=[order.order_id])
    )


def _scanner_url(request):
    return request.build_absolute_uri(reverse("branch_scanner"))


def _make_qr_png(value):
    import qrcode

    image = qrcode.make(value)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _make_qr_data_url(value):
    return "data:image/png;base64," + base64.b64encode(
        _make_qr_png(value)
    ).decode("ascii")


def _send_payment_notifications(request, orders):
    orders_to_notify = [order for order in orders if not order.receipt_sent_at]
    email_sent = True
    receipt_qr_pngs = {
        order.id: _make_qr_png(_verification_url(request, order))
        for order in orders
    }
    if orders_to_notify:
        email_sent = send_order_email(
            orders[0].customer_email,
            orders,
            payment_received=True,
            receipt_url=_receipt_url(request, orders[0]),
            receipt_qr_pngs=receipt_qr_pngs,
        )
        if email_sent:
            Order.objects.filter(
                pk__in=[order.pk for order in orders_to_notify],
                receipt_sent_at__isnull=True,
            ).update(receipt_sent_at=timezone.now())

    branch_emails_sent = True
    for order in orders:
        if order.branch_notified_at:
            continue
        if send_branch_order_email(
            order,
            receipt_url=_verification_url(request, order),
            scanner_url=_scanner_url(request),
            receipt_qr_png=receipt_qr_pngs[order.id],
        ):
            Order.objects.filter(
                pk=order.pk,
                branch_notified_at__isnull=True,
            ).update(branch_notified_at=timezone.now())
        else:
            branch_emails_sent = False
    return email_sent, branch_emails_sent


def paystack_callback(request):
    reference = request.GET.get("reference", "").strip()
    if not reference or len(reference) > 100:
        return render(request, "shop/payment_result.html", {
            "success": False,
            "message": "A payment reference was not provided.",
        }, status=400)
    try:
        orders, newly_paid = _verify_and_mark_paystack_paid(reference)
    except PaystackError as error:
        return render(request, "shop/payment_result.html", {
            "success": False,
            "message": str(error),
        }, status=400)
    email_sent, _ = _send_payment_notifications(request, orders)
    orders = list(
        Order.objects.filter(payment_reference=reference)
        .select_related("branch")
        .prefetch_related("items")
    )
    for order in orders:
        order.qr_code = _make_qr_data_url(_verification_url(request, order))
    cart_storage_keys = {
        "shadorc_retailer_cart"
        if order.order_type == "retailer"
        else "shadorc_cart"
        for order in orders
    }
    return render(request, "shop/payment_result.html", {
        "success": True,
        "message": "Payment confirmed. Your orders are recorded.",
        "email_sent": email_sent,
        "orders": orders,
        "receipt_url": _receipt_url(request, orders[0]),
        "cart_storage_keys": cart_storage_keys,
    })


@csrf_exempt
@require_POST
def paystack_webhook(request):
    signature = request.headers.get("x-paystack-signature", "")
    try:
        secret_key = _paystack_secret_key()
    except PaystackError:
        return HttpResponse(status=503)
    expected_signature = hmac.new(
        secret_key.encode("utf-8"),
        request.body,
        hashlib.sha512,
    ).hexdigest()
    if not signature or not hmac.compare_digest(signature, expected_signature):
        return HttpResponse(status=401)
    try:
        event = json.loads(request.body)
    except json.JSONDecodeError:
        return HttpResponse(status=400)
    if not isinstance(event, dict) or event.get("event") != "charge.success":
        return HttpResponse(status=200)
    event_data = event.get("data")
    if not isinstance(event_data, dict):
        return HttpResponse(status=400)
    reference = str(event_data.get("reference", "")).strip()
    if not reference:
        return HttpResponse(status=400)
    try:
        orders, newly_paid = _verify_and_mark_paystack_paid(reference)
    except PaystackError:
        return HttpResponse(status=503)
    customer_email_sent, branch_emails_sent = _send_payment_notifications(
        request,
        orders,
    )
    if not customer_email_sent or not branch_emails_sent:
        return HttpResponse(status=503)
    return HttpResponse(status=200)


@staff_member_required(login_url="/account/login/")
def branch_notification_email(request):
    branch = get_object_or_404(
        Branch,
        staff_user=request.user,
        is_active=True,
    )
    form = BranchNotificationEmailForm(
        request.POST if request.method == "POST" else None,
        instance=branch,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect(f"{reverse('branch_notification_email')}?saved=1")
    return render(request, "shop/branch_email_settings.html", {
        "branch": branch,
        "form": form,
        "saved": request.GET.get("saved") == "1",
    })


def payment_receipt(request, order_id):
    order = get_object_or_404(
        Order.objects.select_related("branch").prefetch_related("items"),
        order_id=order_id,
        is_paid=True,
        payment_method="paystack",
    )
    orders = list(
        Order.objects.filter(payment_reference=order.payment_reference, is_paid=True)
        .select_related("branch")
        .prefetch_related("items")
        .order_by("id")
    )
    for item in orders:
        item.qr_code = _make_qr_data_url(_verification_url(request, item))
    return render(request, "shop/payment_receipt.html", {
        "orders": orders,
        "total_paid": sum((item.payment_total for item in orders), Decimal("0.00")),
    })


@staff_member_required(login_url="/account/login/")
def branch_verify_order(request, order_id):
    if not request.user.is_superuser:
        branch = Branch.objects.filter(staff_user=request.user, is_active=True).first()
        if not branch:
            return HttpResponse("You are not assigned to an active branch.", status=403)
        branch_id = branch.pk
    else:
        branch_id = None

    order = get_object_or_404(
        Order.objects.select_related("branch").prefetch_related("items"),
        order_id=order_id,
        **({"branch_id": branch_id} if branch_id else {}),
    )
    message = ""
    success = False
    if request.method == "POST":
        with transaction.atomic():
            order = Order.objects.select_for_update().select_related("branch").get(pk=order.pk)
            if not order.is_paid or order.payment_method != "paystack":
                message = "This order does not have a confirmed Paystack payment."
            elif order.status in ("collected", "completed"):
                message = "This order has already been collected."
            elif order.status == "cancelled":
                message = "This order was cancelled and cannot be collected."
            else:
                order.status = "collected"
                order.collected_at = timezone.now()
                order.save(update_fields=["status", "collected_at"])
                message = f"Payment verified. {order.pickup_code} is marked collected."
                success = True
    return render(request, "shop/verify_order.html", {
        "order": order,
        "message": message,
        "success": success,
        "branch": branch if not request.user.is_superuser else None,
    })


@staff_member_required(login_url="/account/login/")
def branch_scanner(request):
    if not request.user.is_superuser and not Branch.objects.filter(
        staff_user=request.user,
        is_active=True,
    ).exists():
        return HttpResponse("You are not assigned to an active branch.", status=403)
    return render(request, "shop/scanner.html")


@staff_member_required(login_url="/account/login/")
@require_POST
def scanner_order_action(request):
    if not request.user.is_superuser:
        branch = Branch.objects.filter(staff_user=request.user, is_active=True).first()
        if not branch:
            return JsonResponse({"result": "DENIED", "message": "No active branch assigned."}, status=403)
    else:
        branch = None

    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"result": "DENIED", "message": "Invalid scanner request."}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"result": "DENIED", "message": "Invalid scanner request."}, status=400)
    order_id = payload.get("order_id")
    action = payload.get("action", "verify")
    try:
        order_id = uuid.UUID(str(order_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse({"result": "DENIED", "message": "Invalid pickup code."}, status=400)

    with transaction.atomic():
        queryset = Order.objects.select_for_update().select_related("branch").filter(
            order_id=order_id
        )
        if branch:
            queryset = queryset.filter(branch=branch)
        order = queryset.first()
        if not order:
            return JsonResponse({
                "result": "DENIED",
                "message": "Order not found for this branch.",
            })
        if order.payment_method != "paystack" or not order.is_paid:
            return JsonResponse({
                "result": "DENIED",
                "message": "Payment has not been confirmed.",
                "pickup_code": order.pickup_code,
            })
        if order.status in ("collected", "completed"):
            return JsonResponse({
                "result": "ALREADY_SCANNED",
                "message": "This order has already been collected.",
                "pickup_code": order.pickup_code,
            })
        if order.status == "cancelled":
            return JsonResponse({
                "result": "DENIED",
                "message": "This order was cancelled.",
                "pickup_code": order.pickup_code,
            })
        if action == "collect":
            order.status = "collected"
            order.collected_at = timezone.now()
            order.save(update_fields=["status", "collected_at"])
            return JsonResponse({
                "result": "COLLECTED",
                "message": "Pickup completed.",
                "pickup_code": order.pickup_code,
            })
        if action != "verify":
            return JsonResponse({"result": "DENIED", "message": "Invalid scanner action."}, status=400)
        return JsonResponse({
            "result": "APPROVED",
            "message": "Payment approved. Confirm pickup to mark collected.",
            "pickup_code": order.pickup_code,
            "branch": order.branch.display_name,
            "customer": order.customer_name,
            "items": [
                {"name": item.product_name, "quantity": item.quantity}
                for item in order.items.all()
            ],
        })


def pwa_manifest(request):
    manifest_path = settings.BASE_DIR / "static" / "manifest.json"
    return HttpResponse(
        manifest_path.read_text(encoding="utf-8"),
        content_type="application/manifest+json",
    )


def pwa_service_worker(request):
    worker_path = settings.BASE_DIR / "static" / "sw.js"
    response = HttpResponse(
        worker_path.read_text(encoding="utf-8"),
        content_type="application/javascript",
    )
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    return response


def format_naira(amount):
    formatted = f"₦{amount:,.2f}"
    return formatted[:-3] if formatted.endswith(".00") else formatted


def page_not_found(request, exception):
    return render(request, "shop/errors/404.html", status=404)


def server_error(request):
    return render(request, "shop/errors/500.html", status=500)

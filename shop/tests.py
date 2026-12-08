import json
import hashlib
import hmac
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse
from unittest.mock import MagicMock, patch

from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core import mail
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .admin import BranchAdminForm, EmailSettingsForm, PaystackSettingsForm
from .email_utils import (
    send_branch_order_email,
    send_password_reset_code,
    send_password_reset_link,
    send_resend_email,
)
from .models import (
    Branch,
    Category,
    CustomerProfile,
    EmailSettings,
    Order,
    OrderItem,
    PasswordResetCode,
    PaystackSettings,
    Product,
    Service,
    SiteContent,
    SiteSettings,
)
from .paystack import PaystackError, build_branch_split, initialize_transaction


@override_settings(SECRET_KEY="unique-test-secret-for-paystack-settings")
class PaystackSettingsTests(TestCase):
    def test_secret_key_is_encrypted_and_blank_update_keeps_existing_key(self):
        settings_obj = PaystackSettings()
        form = PaystackSettingsForm(data={
            "environment": "test",
            "public_key": "pk_test_example",
            "secret_key": "sk_test_private",
        }, instance=settings_obj)

        self.assertTrue(form.is_valid(), form.errors)
        settings_obj = form.save()
        self.assertNotIn("sk_test_private", settings_obj.encrypted_secret_key)
        self.assertEqual(settings_obj.get_secret_key(), "sk_test_private")
        site_settings, _ = SiteSettings.objects.get_or_create(pk=1)
        self.assertEqual(site_settings.service_fee, Decimal("50.00"))
        site_settings.service_fee = Decimal("75.00")
        site_settings.save(update_fields=["service_fee"])

        update_form = PaystackSettingsForm(data={
            "environment": "live",
            "public_key": "pk_live_example",
            "secret_key": "",
        }, instance=settings_obj)

        self.assertTrue(update_form.is_valid(), update_form.errors)
        updated_settings = update_form.save()
        self.assertEqual(updated_settings.get_secret_key(), "sk_test_private")
        self.assertEqual(updated_settings.environment, "live")
        site_settings.refresh_from_db()
        self.assertEqual(site_settings.service_fee, Decimal("75.00"))


class PaystackPayloadTests(TestCase):
    @patch("shop.paystack._request")
    def test_transaction_charge_is_sent_to_paystack_when_fee_is_nonzero(self, request):
        request.return_value = {
            "reference": "shadorc-reference",
            "authorization_url": "https://checkout.paystack.com/example",
        }

        initialize_transaction(
            "sk_test",
            "customer@example.com",
            105000,
            "shadorc-reference",
            "https://example.com/callback/",
            {},
            split_code="SPL_example",
            transaction_charge=5000,
        )

        payload = request.call_args.args[3]
        self.assertEqual(payload["amount"], 105000)
        self.assertEqual(payload["split_code"], "SPL_example")
        self.assertEqual(payload["transaction_charge"], 5000)

    @patch("shop.paystack._request")
    def test_zero_service_fee_omits_transaction_charge(self, request):
        request.return_value = {
            "reference": "shadorc-reference",
            "authorization_url": "https://checkout.paystack.com/example",
        }

        initialize_transaction(
            "sk_test",
            "customer@example.com",
            100000,
            "shadorc-reference",
            "https://example.com/callback/",
            {},
            split_code="SPL_example",
            transaction_charge=None,
        )

        self.assertNotIn("transaction_charge", request.call_args.args[3])

    @patch("shop.paystack.create_split", return_value="SPL_example")
    def test_branch_split_share_excludes_service_fee(self, create_split):
        order = SimpleNamespace(
            branch=SimpleNamespace(paystack_subaccount_code="ACCT_branch"),
            total_amount=Decimal("1000.00"),
            payment_reference="shadorc-reference",
        )

        build_branch_split("sk_test", [order])

        self.assertEqual(create_split.call_args.args[2], [{
            "subaccount": "ACCT_branch",
            "share": 100000,
        }])

    @override_settings(SECRET_KEY="unique-test-secret-for-paystack-settings")
    def test_paystack_settings_are_only_available_to_superusers(self):
        staff_user = get_user_model().objects.create_user(
            username="branch-staff",
            password="test-password",
            is_staff=True,
        )
        self.client.force_login(staff_user)
        response = self.client.get(reverse("admin:shop_paystacksettings_add"))
        self.assertEqual(response.status_code, 403)

        admin_user = get_user_model().objects.create_superuser(
            username="main-admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(admin_user)
        settings_obj = PaystackSettings()
        settings_obj.public_key = "pk_test_example"
        settings_obj.set_secret_key("sk_test_private")
        settings_obj.save()
        response = self.client.get(
            reverse("admin:shop_paystacksettings_change", args=[settings_obj.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "sk_test_private")
        self.assertNotContains(response, settings_obj.encrypted_secret_key)

    def test_default_development_secret_key_cannot_encrypt_paystack_credentials(self):
        with override_settings(SECRET_KEY="development-only-secret-key"):
            with self.assertRaisesMessage(
                ImproperlyConfigured, "Set a private DJANGO_SECRET_KEY"
            ):
                PaystackSettings().set_secret_key("sk_test_private")


class StoreImageSettingsTests(TestCase):
    def test_homepage_fallback_hero_image_is_sized_for_mobile(self):
        response = self.client.get(reverse("home"))

        self.assertContains(response, "fit=crop&w=480&q=60")

    def test_store_image_can_be_uploaded_through_site_settings_and_is_used_on_homepage(self):
        SiteSettings.objects.update_or_create(
            pk=1,
            defaults={"store_image": "store/storefront.webp"},
        )
        admin_user = get_user_model().objects.create_superuser(
            username="store-image-admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(admin_user)

        admin_response = self.client.get(
            reverse("admin:shop_sitesettings_change", args=[1])
        )
        self.assertEqual(admin_response.status_code, 200)
        self.assertContains(admin_response, "Store Image")
        self.assertContains(admin_response, 'name="store_image"')

        home_response = self.client.get(reverse("home"))
        self.assertContains(home_response, 'src="/media/store/storefront.webp"')
        self.assertContains(
            home_response,
            'class="w-full object-cover object-center"',
        )


class PublicInformationPageTests(TestCase):
    def setUp(self):
        SiteContent.objects.update_or_create(
            pk=1,
            defaults={
                "title": "Our Bakery Story",
                "subtitle": "Baked with care",
                "description": "A unique description for the standalone About page.",
            },
        )
        Service.objects.create(
            title="Wholesale delivery",
            description="A unique description for the standalone Services page.",
        )

    def test_about_page_only_shows_about_content(self):
        response = self.client.get(reverse("about"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Our Bakery Story")
        self.assertContains(response, "A unique description for the standalone About page.")
        self.assertNotContains(response, "Wholesale delivery")
        self.assertNotContains(response, "Choose Your Order Branch")

    def test_services_page_only_shows_service_content(self):
        response = self.client.get(reverse("services"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Wholesale delivery")
        self.assertContains(
            response,
            "A unique description for the standalone Services page.",
        )
        self.assertNotContains(response, "Our Bakery Story")
        self.assertNotContains(response, "Choose Your Order Branch")

    def test_homepage_links_to_standalone_pages_without_rendering_their_content(self):
        response = self.client.get(reverse("home"))

        self.assertContains(response, reverse("about"))
        self.assertContains(response, reverse("services"))
        self.assertNotContains(response, "A unique description for the standalone About page.")
        self.assertNotContains(response, "A unique description for the standalone Services page.")


class BranchNotificationEmailTests(TestCase):
    def setUp(self):
        self.staff_user = get_user_model().objects.create_user(
            username="branch-staff",
            password="test-password",
            is_staff=True,
        )
        self.branch = Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
            email="old-branch@example.com",
            staff_user=self.staff_user,
        )
        self.client.force_login(self.staff_user)

    def test_branch_staff_can_update_their_own_receipt_email(self):
        response = self.client.post(
            reverse("branch_notification_email"),
            {"email": "receipts@example.com"},
        )

        self.assertRedirects(
            response,
            f"{reverse('branch_notification_email')}?saved=1",
        )
        self.branch.refresh_from_db()
        self.assertEqual(self.branch.email, "receipts@example.com")
        self.assertContains(
            self.client.get(reverse("branch_notification_email")),
            "receipts@example.com",
        )

    def test_branch_staff_cannot_save_an_invalid_receipt_email(self):
        response = self.client.post(
            reverse("branch_notification_email"),
            {"email": "not-an-email"},
        )

        self.assertEqual(response.status_code, 200)
        self.branch.refresh_from_db()
        self.assertEqual(self.branch.email, "old-branch@example.com")

    def test_staff_without_an_assigned_branch_cannot_edit_receipt_email(self):
        self.branch.staff_user = None
        self.branch.save(update_fields=["staff_user"])

        response = self.client.post(
            reverse("branch_notification_email"),
            {"email": "attacker@example.com"},
        )

        self.assertEqual(response.status_code, 404)
        self.branch.refresh_from_db()
        self.assertEqual(self.branch.email, "old-branch@example.com")


@override_settings(SECRET_KEY="unique-test-secret-for-resend-settings")
class EmailSettingsTests(TestCase):
    def test_api_key_is_encrypted_and_blank_update_keeps_existing_key(self):
        form = EmailSettingsForm(data={
            "sender_email": "onboarding@resend.dev",
            "api_key": "re_test_secret",
        })

        self.assertTrue(form.is_valid(), form.errors)
        settings_obj = form.save()
        self.assertNotIn("re_test_secret", settings_obj.encrypted_api_key)
        self.assertEqual(settings_obj.get_api_key(), "re_test_secret")

        update_form = EmailSettingsForm(data={
            "sender_email": "bakery@example.com",
            "api_key": "",
        }, instance=settings_obj)
        self.assertTrue(update_form.is_valid(), update_form.errors)
        updated_settings = update_form.save()
        self.assertEqual(updated_settings.get_api_key(), "re_test_secret")
        self.assertEqual(updated_settings.sender_email, "bakery@example.com")

    def test_email_settings_are_only_available_to_superusers_and_hide_api_key(self):
        settings_obj = EmailSettings.objects.create(
            sender_email="onboarding@resend.dev",
        )
        settings_obj.set_api_key("re_test_secret")
        settings_obj.save()

        staff_user = get_user_model().objects.create_user(
            username="branch-staff",
            password="test-password",
            is_staff=True,
        )
        self.client.force_login(staff_user)
        response = self.client.get(
            reverse("admin:shop_emailsettings_change", args=[settings_obj.pk])
        )
        self.assertEqual(response.status_code, 403)

        admin_user = get_user_model().objects.create_superuser(
            username="main-admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(admin_user)
        response = self.client.get(
            reverse("admin:shop_emailsettings_change", args=[settings_obj.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "re_test_secret")
        self.assertNotContains(response, settings_obj.encrypted_api_key)
        self.assertContains(response, 'type="password"')
        self.assertContains(response, "Sender Email Address")

    @patch("shop.email_utils.urlopen")
    def test_password_reset_email_uses_saved_resend_credentials(self, urlopen):
        settings_obj = EmailSettings.objects.create(
            sender_email="onboarding@resend.dev",
        )
        settings_obj.set_api_key("re_test_secret")
        settings_obj.save()
        response = MagicMock()
        response.status = 200
        urlopen.return_value.__enter__.return_value = response

        reset_url = "https://example.com/account/password-reset/confirm/MQ/token/"
        send_password_reset_link("customer@example.com", reset_url)

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, "https://api.resend.com/emails")
        self.assertEqual(request.get_header("Authorization"), "Bearer re_test_secret")
        self.assertEqual(payload["from"], "onboarding@resend.dev")
        self.assertEqual(payload["to"], ["customer@example.com"])
        self.assertIn(reset_url, payload["text"])
        self.assertIn(reset_url, payload["html"])
        self.assertIn("Set new password", payload["html"])
        self.assertIn("Shadorc Premium Bread", payload["html"])
        self.assertIn("Sent by Shadorc Premium Bread – Jos, Nigeria", payload["html"])
        urlopen.assert_called_once_with(request, timeout=15)

    @override_settings(
        RESEND_API_KEY="re_test_secret",
        RESEND_FROM_EMAIL="onboarding@resend.dev",
    )
    @patch("shop.email_utils.urlopen")
    def test_password_reset_code_email_contains_the_verification_code(self, urlopen):
        response = MagicMock()
        response.status = 200
        urlopen.return_value.__enter__.return_value = response

        send_password_reset_code("customer@example.com", "042681")

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(payload["from"], "onboarding@resend.dev")
        self.assertEqual(payload["to"], ["customer@example.com"])
        self.assertIn("042681", payload["text"])
        self.assertIn("042681", payload["html"])
        self.assertIn("expires in 10 minutes", payload["text"])

    @override_settings(
        RESEND_API_KEY="re_env_secret",
        RESEND_FROM_EMAIL="fallback@example.com",
    )
    @patch("shop.email_utils.urlopen")
    def test_resend_credentials_fall_back_to_environment(self, urlopen):
        response = MagicMock()
        response.status = 200
        urlopen.return_value.__enter__.return_value = response

        send_password_reset_link(
            "customer@example.com",
            "https://example.com/reset/",
        )

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(request.get_header("Authorization"), "Bearer re_env_secret")
        self.assertEqual(payload["from"], "fallback@example.com")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class CreateOrderTests(TestCase):
    def setUp(self):
        self.branch = Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
        )
        category = Category.objects.create(branch=self.branch, name="Bread")
        self.product = Product.objects.create(
            branch=self.branch,
            category=category,
            name="Family Loaf",
            size="Family",
            price="5000.00",
            description="Fresh bread",
            image="products/family-loaf.jpg",
        )
    def test_order_without_pickup_time_formats_whatsapp_message(self):
        response = self.client.post(
            reverse("create_order"),
            data=json.dumps({
                "customer_name": "Chinedu",
                "customer_phone": "08030000000",
                "customer_email": "chinedu@example.com",
                "items": [{"id": self.product.id, "branchId": self.branch.id, "quantity": 2}],
            }),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        order = Order.objects.get()
        self.assertEqual(order.customer_name, "Chinedu")
        self.assertEqual(order.customer_phone, "08030000000")
        self.assertEqual(order.customer_email, "")
        self.assertEqual(order.total_amount, 10000)
        self.assertIsNone(order.pickup_time)

        result = response.json()["orders"][0]
        self.assertEqual(result["branch_name"], self.branch.name)
        message = parse_qs(urlparse(result["whatsapp_url"]).query)["text"][0]
        self.assertIn("*Hello! I would like to place an order for Shop Pickup:*", message)
        self.assertIn("*Pickup Branch: Rayfield Branch*", message)
        self.assertIn("*Pickup Address: Rayfield, Jos*", message)
        self.assertIn("*Branch Hours: 7am - 9pm*", message)
        self.assertIn("*- 2x Family Loaf (₦10,000)*", message)
        self.assertIn("*Total: ₦10,000*", message)
        self.assertIn("*Customer Name: Chinedu*", message)
        self.assertNotIn("*Pickup Time:", message)
        self.assertNotIn("email_sent", response.json())
        self.assertEqual(mail.outbox, [])

    def test_invalid_cart_entry_returns_json_error_without_creating_order(self):
        response = self.client.post(
            reverse("create_order"),
            data=json.dumps({
                "customer_name": "Chinedu",
                "customer_phone": "08030000000",
                "customer_email": "chinedu@example.com",
                "items": [{"id": self.product.id, "branchId": self.branch.id, "quantity": "not-a-number"}],
            }),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.json())
        self.assertEqual(Order.objects.count(), 0)

    def test_whatsapp_order_does_not_require_email_or_send_email(self):
        response = self.client.post(
            reverse("create_order"),
            data=json.dumps({
                "customer_name": "Chinedu",
                "customer_phone": "08030000000",
                "items": [{"id": self.product.id, "branchId": self.branch.id, "quantity": 1}],
            }),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("email_sent", response.json())
        self.assertEqual(Order.objects.get().customer_email, "")
        self.assertEqual(mail.outbox, [])

    def test_cart_from_two_branches_creates_separate_orders(self):
        second_branch = Branch.objects.create(
            name="Tudun Wada",
            address="Main Road, Jos",
            opening_hours="6:30am - 8:30pm",
            whatsapp_number="2348031111111",
        )
        second_category = Category.objects.create(branch=second_branch, name="Bread")
        second_product = Product.objects.create(
            branch=second_branch,
            category=second_category,
            name="Mini Loaf",
            size="Mini",
            price="700.00",
            description="Small fresh loaf",
            image="products/mini-loaf.jpg",
        )
        response = self.client.post(
            reverse("create_order"),
            data=json.dumps({
                "customer_name": "Chinedu",
                "customer_phone": "08030000000",
                "customer_email": "chinedu@example.com",
                "items": [
                    {"id": self.product.id, "branchId": self.branch.id, "quantity": 1},
                    {"id": second_product.id, "branchId": second_branch.id, "quantity": 2},
                ],
            }),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Order.objects.count(), 2)
        self.assertEqual(len(response.json()["orders"]), 2)
        self.assertEqual(
            set(Order.objects.values_list("branch__name", flat=True)),
            {"Rayfield Branch", "Tudun Wada"},
        )


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    SECRET_KEY="unique-test-secret-for-password-reset",
)
class CustomerAccountTests(TestCase):
    def test_account_pages_link_back_to_the_store(self):
        for route_name in ("customer_login", "customer_register"):
            response = self.client.get(reverse(route_name))
            self.assertContains(response, 'href="/"')
            self.assertContains(response, "Back to store")
            self.assertContains(response, 'class="account-card')
            if route_name == "customer_register":
                self.assertNotContains(response, "Account type")
        self.assertContains(
            self.client.get(reverse("customer_login")),
            "Forgot Password?",
        )

    def test_homepage_account_menu_shows_customer_actions_without_admin_link(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, "Log In")
        self.assertContains(response, "Sign Up")
        self.assertContains(response, reverse("customer_login"))
        self.assertContains(response, reverse("customer_register"))
        self.assertNotContains(response, "header-settings")
        self.assertNotContains(response, "footer-settings")
        self.assertNotContains(response, 'href="/admin/"')

        self.client.post(
            reverse("customer_register"),
            data={
                "full_name": "Ada Customer",
                "email": "ada@example.com",
                "phone": "08030000000",
                "account_type": "retailer",
                "password1": "StrongBread!2026x",
                "password2": "StrongBread!2026x",
            },
        )
        self.assertEqual(
            CustomerProfile.objects.get(user__username="ada@example.com").account_type,
            "customer",
        )
        response = self.client.get(reverse("home"))
        self.assertContains(response, "header-settings")
        self.assertContains(response, 'aria-label="Open profile menu"')
        self.assertContains(response, "👤")
        self.assertContains(response, "Ada Customer")
        self.assertContains(response, "08030000000")
        self.assertContains(response, "My Profile")
        self.assertContains(response, "▾")
        self.assertContains(response, "My Orders")
        self.assertNotContains(response, "Order history")
        self.assertContains(response, "Log out")
        self.assertContains(response, reverse("customer_orders"))
        self.assertNotContains(response, 'href="/admin/"')
        settings_response = self.client.get(reverse("customer_profile_settings"))
        self.assertContains(settings_response, "Normal Customer")
        self.assertContains(settings_response, reverse("retailer_order"))
        self.assertNotContains(settings_response, "Save account type")

    def test_account_orders_are_saved_to_history_and_use_saved_contact_details(self):
        response = self.client.post(
            reverse("customer_register"),
            data={
                "full_name": "Ada Customer",
                "email": "ada@example.com",
                "phone": "08030000000",
                "password1": "StrongBread!2026x",
                "password2": "StrongBread!2026x",
            },
        )
        self.assertRedirects(response, reverse("home"))
        user = get_user_model().objects.get(username="ada@example.com")
        profile = CustomerProfile.objects.get(user=user)
        self.assertEqual(profile.full_name, "Ada Customer")
        self.assertEqual(profile.account_type, "customer")
        self.assertEqual(user.first_name, "Ada")
        self.assertEqual(user.last_name, "Customer")

        self.client.post(reverse("customer_logout"))
        login_response = self.client.post(
            reverse("customer_login"),
            data={
                "username": "ada@example.com",
                "password": "StrongBread!2026x",
            },
        )
        self.assertRedirects(login_response, reverse("home"))
        homepage = self.client.get(reverse("home"))
        self.assertContains(homepage, "Ada Customer")

        branch = Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
        )
        category = Category.objects.create(branch=branch, name="Bread")
        product = Product.objects.create(
            branch=branch,
            category=category,
            name="Family Loaf",
            size="Family",
            price="5000.00",
            description="Fresh bread",
        )
        response = self.client.post(
            reverse("create_order"),
            data=json.dumps({
                "customer_name": "Ignored name",
                "customer_phone": "08030000001",
                "customer_email": "wrong@example.com",
                "items": [{"id": product.id, "branchId": branch.id, "quantity": 1}],
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        order = Order.objects.get()
        self.assertEqual(order.customer, user)
        self.assertEqual(order.customer_name, "Ada Customer")
        self.assertEqual(order.customer_phone, "08030000000")
        self.assertEqual(order.customer_email, "")

        history = self.client.get(reverse("customer_orders"))
        self.assertContains(history, "Family Loaf")
        self.assertContains(history, "Rayfield Branch")
        self.assertContains(history, "Rayfield, Jos")
        self.assertContains(history, "Back to Store")
        self.assertNotContains(history, "Log out")

    def test_order_history_requires_login(self):
        response = self.client.get(reverse("customer_orders"))
        self.assertRedirects(
            response,
            f"{reverse('customer_login')}?next={reverse('customer_orders')}",
        )

    def test_customer_can_hide_their_order_without_deleting_it(self):
        user = get_user_model().objects.create_user(
            username="history@example.com",
            email="history@example.com",
            password="test-password",
        )
        branch = Branch.objects.create(
            name="History Branch",
            address="Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
        )
        order = Order.objects.create(
            branch=branch,
            customer=user,
            customer_name="History Customer",
            customer_phone="08030000000",
        )
        self.client.force_login(user)
        history = self.client.get(reverse("customer_orders"))
        self.assertContains(history, "Remove from history")
        self.assertNotContains(history, "Remove this order from your history?")

        response = self.client.post(
            reverse("hide_customer_order", args=[order.id]),
        )

        self.assertRedirects(response, reverse("customer_orders"))
        order.refresh_from_db()
        self.assertTrue(order.hidden_from_customer)
        self.assertNotContains(self.client.get(reverse("customer_orders")), f"Order #{order.id}")

    def test_customer_cannot_hide_another_customers_order(self):
        owner = get_user_model().objects.create_user(
            username="order-owner@example.com",
            email="order-owner@example.com",
            password="test-password",
        )
        other_user = get_user_model().objects.create_user(
            username="other-customer@example.com",
            email="other-customer@example.com",
            password="test-password",
        )
        branch = Branch.objects.create(
            name="History Branch",
            address="Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
        )
        order = Order.objects.create(
            branch=branch,
            customer=owner,
            customer_name="History Customer",
            customer_phone="08030000000",
        )
        self.client.force_login(other_user)

        response = self.client.post(
            reverse("hide_customer_order", args=[order.id]),
        )

        self.assertEqual(response.status_code, 404)
        order.refresh_from_db()
        self.assertFalse(order.hidden_from_customer)

    @patch("shop.views.send_password_reset_code")
    def test_customer_can_reset_password_with_one_time_email_code(self, send_reset_code):
        user = get_user_model().objects.create_user(
            username="ada@example.com",
            email="ada@example.com",
            password="OriginalPassword!2026",
        )
        response = self.client.post(
            reverse("password_reset"),
            data={"email": user.email},
        )
        self.assertRedirects(response, reverse("password_reset_done"))
        send_reset_code.assert_called_once()
        self.assertEqual(send_reset_code.call_args.args[0], user.email)
        code = send_reset_code.call_args.args[1]
        self.assertRegex(code, r"^\d{6}$")
        reset_record = PasswordResetCode.objects.get(user=user)
        self.assertNotEqual(reset_record.code_hash, code)

        response = self.client.post(
            reverse("password_reset_done"),
            data={"code": code},
        )
        self.assertRedirects(
            response,
            reverse("password_reset_set_password"),
        )

        response = self.client.get(reverse("password_reset_set_password"))
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            reverse("password_reset_set_password"),
            data={
                "new_password1": "A-New-Strong-Password!2026",
                "new_password2": "A-New-Strong-Password!2026",
            },
        )
        self.assertRedirects(response, reverse("password_reset_complete"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("A-New-Strong-Password!2026"))
        reset_record.refresh_from_db()
        self.assertIsNotNone(reset_record.used_at)
        self.assertEqual(self.client.session.get("_auth_user_id"), str(user.pk))
        self.assertContains(self.client.get(reverse("home")), "My Orders")

    @patch("shop.views.send_password_reset_code")
    def test_password_reset_request_uses_same_message_for_known_and_unknown_email(
        self,
        send_reset_code,
    ):
        user = get_user_model().objects.create_user(
            username="ada@example.com",
            email="ada@example.com",
            password="OriginalPassword!2026",
        )
        known_response = self.client.post(
            reverse("password_reset"),
            data={"email": user.email},
            follow=True,
        )
        self.assertContains(
            known_response,
            "If an account exists with that email, we’ve sent a 6-digit code.",
        )

        unknown_response = self.client.post(
            reverse("password_reset"),
            data={"email": "unknown@example.com"},
            follow=True,
        )
        generic_message = "If an account exists with that email, we’ve sent a 6-digit code."
        self.assertContains(known_response, generic_message)
        self.assertContains(unknown_response, generic_message)
        send_reset_code.assert_called_once()

    @patch("shop.views.send_password_reset_code")
    def test_invalid_password_reset_code_is_rejected(self, send_reset_code):
        user = get_user_model().objects.create_user(
            username="ada@example.com",
            email="ada@example.com",
            password="OriginalPassword!2026",
        )
        self.client.post(
            reverse("password_reset"),
            data={"email": user.email},
        )
        sent_code = send_reset_code.call_args.args[1]
        wrong_code = "000000" if sent_code != "000000" else "000001"
        response = self.client.post(
            reverse("password_reset_done"),
            data={"code": wrong_code},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "That code is invalid or expired.")
        reset_record = PasswordResetCode.objects.get(user=user)
        self.assertEqual(reset_record.attempts, 1)
        user.refresh_from_db()
        self.assertTrue(user.check_password("OriginalPassword!2026"))

    @patch("shop.views.send_password_reset_code")
    def test_expired_password_reset_code_is_rejected(self, send_reset_code):
        user = get_user_model().objects.create_user(
            username="ada@example.com",
            email="ada@example.com",
            password="OriginalPassword!2026",
        )
        self.client.post(
            reverse("password_reset"),
            data={"email": user.email},
        )
        reset_record = PasswordResetCode.objects.get(user=user)
        reset_record.expires_at = timezone.now() - timedelta(seconds=1)
        reset_record.save(update_fields=["expires_at"])

        response = self.client.post(
            reverse("password_reset_done"),
            data={"code": send_reset_code.call_args.args[1]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "That code is invalid or expired.")
        reset_record.refresh_from_db()
        self.assertIsNone(reset_record.verified_at)

    @patch("shop.views.send_password_reset_code")
    def test_password_reset_code_stops_accepting_attempts_after_five_failures(
        self,
        send_reset_code,
    ):
        user = get_user_model().objects.create_user(
            username="ada@example.com",
            email="ada@example.com",
            password="OriginalPassword!2026",
        )
        self.client.post(
            reverse("password_reset"),
            data={"email": user.email},
        )
        sent_code = send_reset_code.call_args.args[1]
        wrong_code = "000000" if sent_code != "000000" else "000001"

        for _ in range(5):
            self.client.post(
                reverse("password_reset_done"),
                data={"code": wrong_code},
            )
        response = self.client.post(
            reverse("password_reset_done"),
            data={"code": sent_code},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "That code is invalid or expired.")
        reset_record = PasswordResetCode.objects.get(user=user)
        self.assertEqual(reset_record.attempts, 5)


class RetailerOrderFlowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="retailer@example.com",
            email="retailer@example.com",
            password="StrongBread!2026x",
        )
        self.profile = CustomerProfile.objects.create(
            user=self.user,
            full_name="Rita Retailer",
            phone="08030000000",
        )
        self.branch = Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
        )
        category = Category.objects.create(branch=self.branch, name="Bread")
        self.retailer_product = Product.objects.create(
            branch=self.branch,
            category=category,
            name="Bulk Family Loaf",
            size="Bulk pack",
            price="4500.00",
            description="Bulk bread",
            order_type="retailer",
        )
        self.out_of_stock_retailer_product = Product.objects.create(
            branch=self.branch,
            category=category,
            name="Sold Out Bulk Loaf",
            size="Bulk pack",
            price="4500.00",
            description="Sold out bulk bread",
            order_type="retailer",
            in_stock=False,
        )
        self.customer_product = Product.objects.create(
            branch=self.branch,
            category=category,
            name="Single Family Loaf",
            size="Single",
            price="1000.00",
            description="Customer bread",
        )
        self.client.force_login(self.user)

    def test_retailer_registration_is_saved_once_and_store_filters_by_branch_and_type(self):
        home_html = self.client.get(reverse("home")).content.decode()
        self.assertIn(f'href="{reverse("retailer_order")}"', home_html)
        self.assertLess(
            home_html.index("Retail / Bulk Order"),
            home_html.index('id="open-cart-btn"'),
        )

        response = self.client.get(reverse("retailer_order"))
        self.assertRedirects(response, reverse("retailer_registration"))
        self.assertContains(
            self.client.get(reverse("retailer_registration")),
            "Business name",
        )

        response = self.client.post(
            reverse("retailer_registration"),
            data={
                "full_name": "Rita Retailer",
                "business_name": "Rita's Bakery",
                "phone": "08030000000",
                "email": "rita.business@example.com",
            },
        )
        self.assertRedirects(response, reverse("retailer_order"))
        self.profile.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.profile.account_type, "retailer")
        self.assertEqual(self.profile.business_name, "Rita's Bakery")
        self.assertEqual(self.user.email, "rita.business@example.com")
        self.assertRedirects(
            self.client.get(reverse("retailer_registration")),
            reverse("retailer_order"),
        )

        response = self.client.get(reverse("retailer_order"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["current_order_type"], "retailer")
        self.assertEqual(
            list(response.context["products"]),
            [self.retailer_product, self.out_of_stock_retailer_product],
        )
        self.assertContains(response, "Retail / Bulk Order")
        self.assertContains(response, "Sold Out Bulk Loaf")
        self.assertContains(response, "Currently Sold Out")

        home_response = self.client.get(reverse("home"))
        self.assertEqual(home_response.context["current_order_type"], "retailer")
        self.assertEqual(
            list(home_response.context["products"]),
            [self.retailer_product, self.out_of_stock_retailer_product],
        )
        self.assertContains(home_response, "Switch to Customer")
        self.assertContains(
            home_response,
            'id="product-grid" class="grid grid-cols-2 sm:grid-cols-2',
        )

    def test_sold_out_retailer_product_cannot_be_ordered(self):
        self.profile.account_type = "retailer"
        self.profile.business_name = "Rita's Bakery"
        self.profile.save(update_fields=["account_type", "business_name"])

        response = self.client.post(
            reverse("create_order"),
            data=json.dumps({
                "items": [{
                    "id": self.out_of_stock_retailer_product.id,
                    "branchId": self.branch.id,
                    "quantity": 1,
                }],
                "pickup_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
                "pickup_time": "11:00",
            }),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("no longer available", response.json()["error"])
        self.assertEqual(Order.objects.count(), 0)

    def test_retail_checkout_saves_business_details_and_uses_branch_whatsapp(self):
        self.profile.account_type = "retailer"
        self.profile.business_name = "Rita's Bakery"
        self.profile.save(update_fields=["account_type", "business_name"])
        pickup_date = (timezone.localdate() + timedelta(days=1)).isoformat()

        response = self.client.post(
            reverse("create_order"),
            data=json.dumps({
                "items": [{
                    "id": self.retailer_product.id,
                    "branchId": self.branch.id,
                    "quantity": 2,
                }],
                "pickup_date": pickup_date,
                "pickup_time": "11:00",
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        order = Order.objects.get()
        self.assertEqual(order.branch_id, self.branch.id)
        self.assertEqual(order.order_type, "retailer")
        self.assertEqual(order.retailer_business_name, "Rita's Bakery")
        self.assertEqual(order.customer_email, self.user.email)
        self.assertEqual(timezone.localtime(order.pickup_time).date().isoformat(), pickup_date)
        self.assertEqual(timezone.localtime(order.pickup_time).strftime("%H:%M"), "11:00")
        whatsapp_url = response.json()["orders"][0]["whatsapp_url"]
        self.assertIn("wa.me/2348030000000", whatsapp_url)
        whatsapp_text = parse_qs(urlparse(whatsapp_url).query)["text"][0]
        self.assertIn("Business Name: Rita's Bakery", whatsapp_text)
        self.assertIn("Pickup Date and Time:", whatsapp_text)

    def test_retail_checkout_enforces_branch_minimum_subtotal(self):
        self.profile.account_type = "retailer"
        self.profile.business_name = "Rita's Bakery"
        self.profile.save(update_fields=["account_type", "business_name"])
        self.branch.minimum_retailer_order_amount = Decimal("10000.00")
        self.branch.save(update_fields=["minimum_retailer_order_amount"])

        response = self.client.post(
            reverse("create_order"),
            data=json.dumps({
                "items": [{
                    "id": self.retailer_product.id,
                    "branchId": self.branch.id,
                    "quantity": 2,
                }],
                "pickup_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
                "pickup_time": "11:00",
            }),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("minimum retailer order", response.json()["error"])
        self.assertEqual(Order.objects.count(), 0)

    def test_retail_checkout_requires_pickup_date_and_time(self):
        self.profile.account_type = "retailer"
        self.profile.business_name = "Rita's Bakery"
        self.profile.save(update_fields=["account_type", "business_name"])

        response = self.client.post(
            reverse("create_order"),
            data=json.dumps({
                "items": [{
                    "id": self.retailer_product.id,
                    "branchId": self.branch.id,
                    "quantity": 1,
                }],
            }),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("pickup date and time", response.json()["error"])
        self.assertEqual(Order.objects.count(), 0)


@override_settings(SECRET_KEY="unique-test-secret-for-paystack-checkout")
class PaystackCheckoutTests(TestCase):
    def setUp(self):
        self.branch = Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
            paystack_subaccount_code="ACCT_test",
        )
        category = Category.objects.create(branch=self.branch, name="Bread")
        self.product = Product.objects.create(
            branch=self.branch,
            category=category,
            name="Family Loaf",
            size="Family",
            price="5000.00",
            description="Fresh bread",
            stock_quantity=5,
        )
        settings_obj = PaystackSettings.objects.create(
            environment="test",
            public_key="pk_test_example",
        )
        settings_obj.set_secret_key("sk_test_private")
        settings_obj.save()
        self.payload = {
            "customer_name": "Chinedu",
            "customer_phone": "08030000000",
            "customer_email": "chinedu@example.com",
            "items": [{
                "id": self.product.id,
                "branchId": self.branch.id,
                "quantity": 1,
            }],
        }

    @patch("shop.views.initialize_transaction")
    @patch("shop.views.build_branch_split", return_value="SPL_test")
    def test_paystack_checkout_creates_unpaid_branch_order_and_initializes_total(
        self,
        build_branch_split,
        initialize_transaction,
    ):
        initialize_transaction.return_value = "https://checkout.paystack.com/test-code"
        SiteSettings.objects.update_or_create(
            pk=1,
            defaults={"service_fee": Decimal("75.00")},
        )
        home = self.client.get(reverse("home"))
        self.assertEqual(home.context["service_fee"], Decimal("75.00"))
        self.assertContains(home, "Service Fee:")
        self.assertContains(home, "Total to Pay:")
        self.assertNotContains(home, 'id="cart-service-fee"')
        self.assertContains(home, 'id="paystack-total-summary" class="hidden')

        response = self.client.post(
            reverse("initialize_paystack_payment"),
            data=json.dumps(self.payload),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        order = Order.objects.get()
        self.assertEqual(order.payment_method, "paystack")
        self.assertEqual(order.branch, self.branch)
        self.assertEqual(order.customer_email, "chinedu@example.com")
        self.assertTrue(order.payment_reference.startswith("shadorc-"))
        self.assertFalse(order.is_paid)
        self.assertEqual(order.service_fee, Decimal("75.00"))
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 5)
        self.assertEqual(
            initialize_transaction.call_args.args[2],
            507500,
        )
        self.assertEqual(
            initialize_transaction.call_args.kwargs["transaction_charge"],
            7500,
        )
        build_branch_split.assert_called_once()
        self.assertEqual(
            initialize_transaction.call_args.args[5]["orders"][0]["branch"],
            self.branch.name,
        )
        self.assertEqual(
            response.json()["authorization_url"],
            "https://checkout.paystack.com/test-code",
        )

    @patch("shop.views.initialize_transaction")
    @patch("shop.views.build_branch_split", return_value="SPL_test")
    def test_paystack_order_appears_in_signed_in_customer_history(
        self,
        build_branch_split,
        initialize_transaction,
    ):
        initialize_transaction.return_value = "https://checkout.paystack.com/test-code"
        user = get_user_model().objects.create_user(
            username="chinedu@example.com",
            email="chinedu@example.com",
            password="test-password",
        )
        CustomerProfile.objects.create(
            user=user,
            full_name="Chinedu",
            phone="08030000000",
        )
        self.client.force_login(user)

        response = self.client.post(
            reverse("initialize_paystack_payment"),
            data=json.dumps(self.payload),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        order = Order.objects.get()
        self.assertEqual(order.customer, user)
        self.assertEqual(order.payment_method, "paystack")
        history = self.client.get(reverse("customer_orders"))
        self.assertContains(history, f"Order #{order.id}")
        self.assertContains(history, "Family Loaf")
        self.assertContains(history, "Paystack")
        self.assertContains(history, "Unpaid")

    @patch("shop.views.initialize_transaction")
    @patch("shop.views.build_branch_split", return_value="SPL_test")
    def test_failed_paystack_initialization_does_not_leave_an_order(
        self,
        build_branch_split,
        initialize_transaction,
    ):
        initialize_transaction.side_effect = PaystackError(
            "Paystack could not be reached. Please try again later."
        )

        response = self.client.post(
            reverse("initialize_paystack_payment"),
            data=json.dumps(self.payload),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(Order.objects.count(), 0)

    @patch("shop.views.send_order_email")
    @patch("shop.views.verify_transaction")
    @patch("shop.views._make_qr_png", return_value=b"qr")
    def test_paystack_callback_verifies_payment_and_sends_itemized_receipt(
        self,
        make_qr_png,
        verify_transaction,
        send_receipt,
    ):
        reference = "shadorc-test-reference"
        order = Order.objects.create(
            branch=self.branch,
            customer_name="Chinedu",
            customer_phone="08030000000",
            customer_email="chinedu@example.com",
            payment_method="paystack",
            payment_reference=reference,
            total_amount=Decimal(str(self.product.price)),
            service_fee="50.00",
        )
        OrderItem.objects.create(
            order=order,
            product=self.product,
            product_name=self.product.name,
            unit_price=self.product.price,
            quantity=1,
        )
        verify_transaction.return_value = {
            "status": "success",
            "reference": reference,
            "currency": "NGN",
            "amount": 505000,
            "customer": {"email": "chinedu@example.com"},
        }
        send_receipt.return_value = True

        response = self.client.get(
            reverse("paystack_callback"),
            {"reference": reference},
        )

        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertTrue(order.is_paid)
        self.assertIsNotNone(order.paid_at)
        self.assertEqual(self.product.stock_quantity, 4)
        self.assertContains(response, "Payment confirmed")
        send_receipt.assert_called_once()
        self.assertIn("Family Loaf", send_receipt.call_args.args[1][0].items.all()[0].product_name)

        self.client.get(reverse("paystack_callback"), {"reference": reference})
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 4)
        send_receipt.assert_called_once()

    @patch("shop.email_utils.send_resend_email", return_value=True)
    def test_branch_payment_receipt_includes_paid_order_and_pickup_qr(self, send_email):
        self.branch.email = "branch@example.com"
        self.branch.save(update_fields=["email"])
        order = Order.objects.create(
            branch=self.branch,
            customer_name="Chinedu",
            customer_phone="08030000000",
            customer_email="chinedu@example.com",
            payment_method="paystack",
            payment_reference="shadorc-branch-receipt",
            is_paid=True,
            total_amount=Decimal(str(self.product.price)),
            service_fee=Decimal("50.00"),
        )
        OrderItem.objects.create(
            order=order,
            product=self.product,
            product_name=self.product.name,
            unit_price=self.product.price,
            quantity=1,
        )

        self.assertTrue(send_branch_order_email(
            order,
            receipt_url="https://example.com/staff/verify/order-id/",
            scanner_url="https://example.com/staff/scanner/",
            receipt_qr_png=b"qr-image",
        ))

        self.assertEqual(send_email.call_args.args[0], ["branch@example.com"])
        self.assertIn("Payment receipt", send_email.call_args.args[1])
        self.assertIn("Family Loaf", send_email.call_args.args[2])
        self.assertIn("Total paid:", send_email.call_args.args[2])
        self.assertIn("https://example.com/staff/verify/order-id/", send_email.call_args.args[2])
        self.assertIn("https://example.com/staff/scanner/", send_email.call_args.args[2])
        self.assertIn(
            "Open branch QR scanner",
            send_email.call_args.args[3],
        )
        self.assertEqual(
            send_email.call_args.kwargs["attachments"],
            [(f"{order.pickup_code}-pickup-qr.png", b"qr-image")],
        )

    def test_paystack_checkout_is_disabled_until_credentials_are_configured(self):
        PaystackSettings.objects.all().delete()
        response = self.client.post(
            reverse("initialize_paystack_payment"),
            data=json.dumps(self.payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(Order.objects.count(), 0)

    @patch("shop.views.send_branch_order_email")
    @patch("shop.views.send_order_email")
    @patch("shop.views.verify_transaction")
    @patch("shop.views._make_qr_png", return_value=b"qr")
    def test_signed_paystack_webhook_confirms_and_records_payment(
        self,
        make_qr_png,
        verify_transaction,
        send_receipt,
        send_branch_receipt,
    ):
        self.branch.email = "branch@example.com"
        self.branch.save(update_fields=["email"])
        send_branch_receipt.return_value = True
        reference = "shadorc-webhook-reference"
        order = Order.objects.create(
            branch=self.branch,
            customer_name="Chinedu",
            customer_phone="08030000000",
            customer_email="chinedu@example.com",
            payment_method="paystack",
            payment_reference=reference,
            total_amount=self.product.price,
            service_fee="50.00",
        )
        OrderItem.objects.create(
            order=order,
            product=self.product,
            product_name=self.product.name,
            unit_price=self.product.price,
            quantity=1,
        )
        verify_transaction.return_value = {
            "status": "success",
            "reference": reference,
            "currency": "NGN",
            "amount": 505000,
            "customer": {"email": "chinedu@example.com"},
        }
        body = json.dumps({
            "event": "charge.success",
            "data": {"reference": reference},
        }).encode("utf-8")
        signature = hmac.new(
            b"sk_test_private",
            body,
            hashlib.sha512,
        ).hexdigest()

        response = self.client.post(
            reverse("paystack_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_PAYSTACK_SIGNATURE=signature,
        )

        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertTrue(order.is_paid)
        self.assertEqual(self.product.stock_quantity, 4)
        send_receipt.assert_called_once()
        send_branch_receipt.assert_called_once()
        self.assertEqual(
            send_branch_receipt.call_args.args[0].branch.email,
            "branch@example.com",
        )
        self.assertEqual(
            send_branch_receipt.call_args.kwargs["receipt_qr_png"],
            b"qr",
        )
        self.assertEqual(
            send_branch_receipt.call_args.kwargs["scanner_url"],
            "http://testserver/staff/scanner/",
        )

    @patch("shop.views.send_branch_order_email", side_effect=[False, True])
    @patch("shop.views.send_order_email", return_value=True)
    @patch("shop.views.verify_transaction")
    @patch("shop.views._make_qr_png", return_value=b"qr")
    def test_webhook_retries_branch_email_after_temporary_delivery_failure(
        self,
        make_qr_png,
        verify_transaction,
        send_receipt,
        send_branch_receipt,
    ):
        reference = "shadorc-webhook-retry"
        order = Order.objects.create(
            branch=self.branch,
            customer_name="Chinedu",
            customer_phone="08030000000",
            customer_email="chinedu@example.com",
            payment_method="paystack",
            payment_reference=reference,
            total_amount=self.product.price,
            service_fee="50.00",
        )
        OrderItem.objects.create(
            order=order,
            product=self.product,
            product_name=self.product.name,
            unit_price=self.product.price,
            quantity=1,
        )
        verify_transaction.return_value = {
            "status": "success",
            "reference": reference,
            "currency": "NGN",
            "amount": 505000,
            "customer": {"email": "chinedu@example.com"},
        }
        body = json.dumps({
            "event": "charge.success",
            "data": {"reference": reference},
        }).encode("utf-8")
        signature = hmac.new(
            b"sk_test_private",
            body,
            hashlib.sha512,
        ).hexdigest()

        first_response = self.client.post(
            reverse("paystack_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_PAYSTACK_SIGNATURE=signature,
        )
        second_response = self.client.post(
            reverse("paystack_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_PAYSTACK_SIGNATURE=signature,
        )

        self.assertEqual(first_response.status_code, 503)
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(send_receipt.call_count, 1)
        self.assertEqual(send_branch_receipt.call_count, 2)
        order.refresh_from_db()
        self.assertIsNotNone(order.receipt_sent_at)
        self.assertIsNotNone(order.branch_notified_at)


class ProductBranchValidationTests(TestCase):
    def test_product_category_must_belong_to_its_branch(self):
        branch = Branch.objects.create(
            name="Tudun Wada",
            address="Main Road, Jos",
            opening_hours="6:30am - 8:30pm",
            whatsapp_number="2348030000000",
            customer_care_number="+234 803 111 1111",
        )
        second_branch = Branch.objects.create(
            name="Rayfield",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000001",
            customer_care_number="+234 803 222 2222",
        )
        other_branch = Branch.objects.create(
            name="Rayfield",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
        )
        category = Category.objects.create(branch=other_branch, name="Bread")
        product = Product(
            branch=branch,
            category=category,
            name="Loaf",
            size="Family",
            price="1000.00",
            description="Fresh bread",
            image="products/loaf.jpg",
        )

        with self.assertRaises(ValidationError):
            product.full_clean()


class SoldOutProductVisibilityTests(TestCase):
    def test_sold_out_customer_product_remains_visible_but_cannot_be_ordered(self):
        branch = Branch.objects.create(
            name="Tudun Wada",
            address="Main Road, Jos",
            opening_hours="6:30am - 8:30pm",
            whatsapp_number="2348030000000",
        )
        category = Category.objects.create(branch=branch, name="Bread")
        product = Product.objects.create(
            branch=branch,
            category=category,
            name="Sold Out Family Loaf",
            size="Family",
            price="1000.00",
            description="Currently unavailable",
            in_stock=False,
        )

        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertIn(product, response.context["products"])
        self.assertIn(product, response.context["featured_products"])
        self.assertContains(response, "Currently Sold Out")
        self.assertContains(response, "Sold Out Family Loaf")

        order_response = self.client.post(
            reverse("create_order"),
            data=json.dumps({
                "customer_name": "Customer",
                "customer_phone": "08030000000",
                "items": [{
                    "id": product.id,
                    "branchId": branch.id,
                    "quantity": 1,
                }],
            }),
            content_type="application/json",
        )

        self.assertEqual(order_response.status_code, 400)
        self.assertIn("no longer available", order_response.json()["error"])
        self.assertEqual(Order.objects.count(), 0)


class BranchAdminTests(TestCase):
    def test_branch_can_be_added_without_whatsapp_or_bank_details(self):
        form = BranchAdminForm(data={
            "name": "New Branch",
            "address": "Jos",
            "opening_hours": "7am - 9pm",
            "minimum_retailer_order_amount": "0.00",
            "whatsapp_number": "",
            "email": "",
            "bank_code": "",
            "account_number": "",
            "bank_account_name": "",
            "customer_care_number": "",
            "staff_user": "",
            "is_active": "on",
        })

        self.assertTrue(form.is_valid(), form.errors)
        branch = form.save()
        self.assertEqual(branch.whatsapp_number, "")
        self.assertEqual(branch.account_number, "")
        self.assertFalse(branch.paystack_subaccount_code)

    def test_branch_product_inline_only_offers_its_own_categories(self):
        branch = Branch.objects.create(
            name="Tudun Wada",
            address="Main Road, Jos",
            opening_hours="6:30am - 8:30pm",
            whatsapp_number="2348030000000",
        )
        other_branch = Branch.objects.create(
            name="Rayfield",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348031111111",
        )
        Category.objects.create(branch=branch, name="Tudun Wada Bread")
        Category.objects.create(branch=other_branch, name="Rayfield Pastries")
        admin_user = get_user_model().objects.create_superuser(
            username="branch-admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(admin_user)

        response = self.client.get(
            reverse("admin:shop_branch_change", args=[branch.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Tudun Wada Bread")
        self.assertNotContains(response, "Rayfield Pastries")
        self.assertContains(response, 'name="customer_care_number"')
        self.assertContains(response, "Customer care phone number displayed in the store footer.")
        self.assertContains(response, 'name="email"')
        self.assertContains(response, "QR scanner link")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class BranchStaffAdminTests(TestCase):
    def setUp(self):
        self.branch = Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
        )
        self.other_branch = Branch.objects.create(
            name="Tudun Wada",
            address="Main Road, Jos",
            opening_hours="6:30am - 8:30pm",
            whatsapp_number="2348031111111",
        )
        staff_user = get_user_model().objects.create_user(
            username="rayfield-staff",
            password="test-password",
            is_staff=True,
        )
        self.branch.staff_user = staff_user
        self.branch.save()
        category = Category.objects.create(branch=self.branch, name="Bread")
        other_category = Category.objects.create(
            branch=self.other_branch,
            name="Pastries",
        )
        self.product = Product.objects.create(
            branch=self.branch,
            category=category,
            name="Family Loaf",
            size="Family",
            price="5000.00",
            description="Fresh bread",
        )
        self.other_product = Product.objects.create(
            branch=self.other_branch,
            category=other_category,
            name="Other Branch Loaf",
            size="Family",
            price="5000.00",
            description="Fresh bread",
        )
        self.whatsapp_order = Order.objects.create(
            branch=self.branch,
            customer_name="Customer",
            customer_phone="08030000000",
            customer_email="customer@example.com",
        )
        OrderItem.objects.create(
            order=self.whatsapp_order,
            product=self.product,
            product_name=self.product.name,
            unit_price=self.product.price,
            quantity=1,
        )
        self.paystack_order = Order.objects.create(
            branch=self.branch,
            customer_name="Customer",
            customer_phone="08030000000",
            customer_email="customer@example.com",
            payment_method="paystack",
            payment_reference="paystack-reference",
        )
        self.other_branch_order = Order.objects.create(
            branch=self.other_branch,
            customer_name="Other Customer",
            customer_phone="08030000001",
            customer_email="other@example.com",
        )
        self.client.force_login(staff_user)

    def test_branch_staff_only_see_their_products_and_orders(self):
        products = self.client.get(reverse("admin:shop_product_changelist"))
        self.assertContains(products, "Family Loaf")
        self.assertNotContains(products, "Other Branch Loaf")

        orders = self.client.get(reverse("admin:shop_order_changelist"))
        self.assertContains(orders, str(self.whatsapp_order.id))
        self.assertNotContains(orders, "Other Customer")

    def test_branch_staff_can_mark_only_whatsapp_orders_paid_and_action_is_logged(self):
        response = self.client.post(
            reverse("admin:shop_order_changelist"),
            {
                "action": "mark_whatsapp_orders_as_paid",
                "_selected_action": [
                    self.whatsapp_order.id,
                    self.paystack_order.id,
                    self.other_branch_order.id,
                ],
            },
        )

        self.assertEqual(response.status_code, 302)
        self.whatsapp_order.refresh_from_db()
        self.paystack_order.refresh_from_db()
        self.other_branch_order.refresh_from_db()
        self.assertTrue(self.whatsapp_order.is_paid)
        self.assertIsNotNone(self.whatsapp_order.paid_at)
        self.assertFalse(self.paystack_order.is_paid)
        self.assertFalse(self.other_branch_order.is_paid)
        self.assertTrue(
            LogEntry.objects.filter(
                content_type__app_label="shop",
                content_type__model="order",
                object_id=str(self.whatsapp_order.id),
                action_flag=CHANGE,
                change_message__contains="Marked WhatsApp payment",
            ).exists()
        )
        self.assertEqual(mail.outbox, [])

    def test_branch_staff_can_toggle_own_product_stock_with_audit_record(self):
        response = self.client.post(
            reverse("admin:shop_product_changelist"),
            {
                "action": "mark_selected_out_of_stock",
                "_selected_action": [self.product.id, self.other_product.id],
            },
        )

        self.assertEqual(response.status_code, 302)
        self.product.refresh_from_db()
        self.other_product.refresh_from_db()
        self.assertFalse(self.product.in_stock)
        self.assertTrue(self.other_product.in_stock)
        self.assertTrue(
            LogEntry.objects.filter(
                content_type__app_label="shop",
                content_type__model="product",
                object_id=str(self.product.id),
                change_message="Marked out of stock",
            ).exists()
        )


class FooterContentTests(TestCase):
    def test_admin_can_set_developer_whatsapp_number(self):
        admin_user = get_user_model().objects.create_superuser(
            username="footer-admin",
            email="admin@example.com",
            password="test-password",
        )
        self.client.force_login(admin_user)
        settings_obj, _ = SiteSettings.objects.get_or_create(pk=1)

        response = self.client.get(
            reverse("admin:shop_sitesettings_change", args=[settings_obj.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="developer_whatsapp_number"')
        self.assertContains(response, 'name="service_fee"')
        self.assertNotContains(response, 'name="developer_email"')

    def test_branch_staff_cannot_view_or_change_checkout_service_fee(self):
        staff_user = get_user_model().objects.create_user(
            username="fee-settings-staff",
            password="test-password",
            is_staff=True,
        )
        self.client.force_login(staff_user)

        response = self.client.get(
            reverse("admin:shop_sitesettings_change", args=[1])
        )

        self.assertEqual(response.status_code, 403)

    def test_footer_and_branch_selector_list_active_branches(self):
        branch = Branch.objects.create(
            name="Tudun Wada",
            address="Main Road, Jos",
            opening_hours="6:30am - 8:30pm",
            whatsapp_number="2348030000000",
            customer_care_number="+234 803 111 1111",
        )
        second_branch = Branch.objects.create(
            name="Rayfield",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000001",
            customer_care_number="+234 803 222 2222",
        )
        SiteSettings.objects.update_or_create(
            pk=1,
            defaults={
                "customer_care_number": "+234 803 000 0000",
                "developer_whatsapp_number": "+234 803 000 0000",
            },
        )

        response = self.client.get(reverse("home"))

        self.assertContains(response, f'data-branch-id="{branch.id}"')
        self.assertContains(response, "<strong>Tudun Wada:</strong> Main Road, Jos")
        self.assertContains(response, f"<strong>{branch.name}:</strong>")
        self.assertContains(response, f'href="tel:{branch.customer_care_tel}"')
        self.assertContains(response, f"<strong>{second_branch.name}:</strong>")
        self.assertContains(response, f'href="tel:{second_branch.customer_care_tel}"')
        self.assertNotContains(response, 'href="tel:+234 803 000 0000"')
        self.assertContains(response, 'href="https://wa.me/2348030000000"')
        self.assertContains(response, "Developed with ❤️ by +234 803 000 0000")


class FeaturedProductsTests(TestCase):
    def test_landing_page_shows_at_most_four_active_products_with_branch_names(self):
        branch = Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
        )
        category = Category.objects.create(branch=branch, name="Featured Bread")
        for index in range(5):
            Product.objects.create(
                branch=branch,
                category=category,
                name=f"Featured Loaf {index}",
                size="Family",
                price="1500.00",
                description="Fresh bread",
                image="",
            )

        response = self.client.get(reverse("home"))

        featured_names = [
            product.name for product in response.context["featured_products"]
        ]
        self.assertEqual(
            featured_names,
            [
                "Featured Loaf 0",
                "Featured Loaf 1",
                "Featured Loaf 2",
                "Featured Loaf 3",
            ],
        )
        html = response.content.decode()
        self.assertLess(html.index('id="choose-branch"'), html.index('id="featured-heading"'))
        self.assertContains(response, "Rayfield Branch")
        self.assertContains(response, "Featured Loaf 0")


class ScannerPwaTests(TestCase):
    def setUp(self):
        self.branch = Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
        )
        self.staff_user = get_user_model().objects.create_user(
            username="scanner-staff",
            password="test-password",
            is_staff=True,
        )
        self.branch.staff_user = self.staff_user
        self.branch.save()
        category = Category.objects.create(branch=self.branch, name="Bread")
        product = Product.objects.create(
            branch=self.branch,
            category=category,
            name="Family Loaf",
            size="Family",
            price="5000.00",
            description="Fresh bread",
        )
        self.order = Order.objects.create(
            branch=self.branch,
            customer_name="Chinedu",
            customer_phone="08030000000",
            customer_email="chinedu@example.com",
            payment_method="paystack",
            payment_reference="scanner-reference",
            is_paid=True,
            status="confirmed",
            total_amount="5000.00",
        )
        OrderItem.objects.create(
            order=self.order,
            product=product,
            product_name=product.name,
            unit_price=product.price,
            quantity=1,
        )
        self.client.force_login(self.staff_user)

    def test_scanner_page_is_staff_only_and_starts_environment_camera(self):
        response = self.client.get(reverse("branch_scanner"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'facingMode: "environment"')
        self.assertContains(response, 'navigator.serviceWorker.register')
        self.assertContains(response, "Shadorc Scan")

    def test_scanner_approves_then_collects_once(self):
        url = reverse("scanner_order_action")
        payload = json.dumps({"order_id": str(self.order.order_id)})

        approved = self.client.post(url, payload, content_type="application/json")
        self.assertEqual(approved.json()["result"], "APPROVED")
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "confirmed")
        self.assertIsNone(self.order.collected_at)

        collected = self.client.post(
            url,
            json.dumps({
                "order_id": str(self.order.order_id),
                "action": "collect",
            }),
            content_type="application/json",
        )
        self.assertEqual(collected.json()["result"], "COLLECTED")
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "collected")
        self.assertIsNotNone(self.order.collected_at)

        duplicate = self.client.post(url, payload, content_type="application/json")
        self.assertEqual(duplicate.json()["result"], "ALREADY_SCANNED")

    def test_pwa_resources_are_served_at_root_paths(self):
        manifest = self.client.get(reverse("pwa_manifest"))
        worker = self.client.get(reverse("pwa_service_worker"))

        self.assertEqual(manifest.status_code, 200)
        self.assertEqual(manifest.json()["name"], "Shadorc Bread Scanner")
        self.assertEqual(manifest.json()["start_url"], "/staff/scanner/")
        self.assertEqual(worker.status_code, 200)
        self.assertEqual(worker["Service-Worker-Allowed"], "/")
        self.assertContains(worker, 'self.addEventListener("install"')


@override_settings(SECRET_KEY="unique-test-secret-for-branch-subaccounts")
class BranchSubaccountSignalTests(TestCase):
    @patch("shop.signals.create_subaccount", return_value="ACCT_created")
    @patch(
        "shop.signals.resolve_bank_account",
        return_value={"account_name": "Shadorc Bakery"},
    )
    def test_saving_branch_with_bank_details_creates_paystack_subaccount(
        self,
        resolve_account,
        create_subaccount,
    ):
        settings_obj = PaystackSettings.objects.create(
            environment="test",
            public_key="pk_test_example",
        )
        settings_obj.set_secret_key("sk_test_private")
        settings_obj.save()

        branch = Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
            whatsapp_number="2348030000000",
            bank_code="058",
            account_number="0123456789",
        )

        branch.refresh_from_db()
        self.assertEqual(branch.paystack_subaccount_code, "ACCT_created")
        self.assertEqual(branch.bank_account_name, "Shadorc Bakery")
        resolve_account.assert_called_once()
        create_subaccount.assert_called_once()

import json
import io
import tempfile
import uuid

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from .admin import BranchAdminForm
from .models import Branch, Category, Product, Service, SiteContent, SiteSettings
from .throttling import rate_limit


class UploadedImageOptimizationTests(TestCase):
    def setUp(self):
        self.media_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_directory.cleanup)
        settings_override = override_settings(MEDIA_ROOT=self.media_directory.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)

    @staticmethod
    def image_upload(name, size):
        image_buffer = io.BytesIO()
        Image.new("RGB", size, color=(180, 90, 30)).save(image_buffer, format="PNG")
        return SimpleUploadedFile(
            name,
            image_buffer.getvalue(),
            content_type="image/png",
        )

    def test_store_and_product_uploads_are_resized_and_saved_as_webp(self):
        store_settings, _ = SiteSettings.objects.get_or_create(pk=1)
        store_settings.store_image = self.image_upload(
            "storefront.png",
            (2000, 1000),
        )
        store_settings.save()
        branch = Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
        )
        category = Category.objects.create(branch=branch, name="Bread")
        product = Product.objects.create(
            branch=branch,
            category=category,
            name="Family Loaf",
            size="Family",
            price="5000.00",
            description="Fresh bread",
            image=self.image_upload("family-loaf.png", (800, 400)),
        )

        self.assertTrue(store_settings.store_image.name.endswith(".webp"))
        with Image.open(store_settings.store_image.path) as store_image:
            self.assertEqual(store_image.format, "WEBP")
            self.assertEqual(store_image.size, (1000, 500))

        self.assertTrue(product.image.name.endswith(".webp"))
        with Image.open(product.image.path) as product_image:
            self.assertEqual(product_image.format, "WEBP")
            self.assertEqual(product_image.size, (800, 400))


class BranchCustomerCarePhoneTests(TestCase):
    def test_customer_care_tel_contains_only_phone_characters(self):
        branch = Branch(customer_care_number="📞 +234 806-123-4567")

        self.assertEqual(branch.customer_care_tel, "+2348061234567")


class OptionalBranchFieldsTests(TestCase):
    def test_branch_can_be_created_with_all_optional_fields_blank(self):
        form = BranchAdminForm(data={})

        self.assertTrue(form.is_valid(), form.errors)
        branch = form.save()

        self.assertEqual(branch.name, "")
        self.assertEqual(branch.display_name, f"Branch {branch.pk:02d}")
        self.assertEqual(branch.minimum_retailer_order_amount, 0)


class SiteContentApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = get_user_model().objects.create_superuser(
            username="content-admin",
            email="content-admin@example.com",
            password="test-password",
        )

    def test_public_content_endpoints_return_seeded_content(self):
        about_response = self.client.get(reverse("public_site_content"))
        services_response = self.client.get(reverse("public_services"))

        self.assertEqual(about_response.status_code, 200)
        self.assertEqual(about_response.json()["title"], "About Shadorc")
        self.assertEqual(services_response.status_code, 200)
        self.assertEqual(len(services_response.json()["services"]), 3)

    def test_admin_content_endpoints_require_superuser(self):
        url = reverse("admin_site_content_api")
        payload = json.dumps({"title": "Updated"})

        response = self.client.generic(
            "PUT",
            url,
            payload,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)

        staff_user = get_user_model().objects.create_user(
            username="content-staff",
            password="test-password",
            is_staff=True,
        )
        self.client.force_login(staff_user)
        response = self.client.generic(
            "PUT",
            url,
            payload,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_admin_can_update_about_and_create_edit_delete_services(self):
        self.client.force_login(self.admin)
        self.client.get(reverse("public_site_content"))
        self.client.get(reverse("public_services"))
        about_url = reverse("admin_site_content_api")
        about_response = self.client.generic(
            "PUT",
            about_url,
            json.dumps({
                "title": "About our bakery",
                "subtitle": "Fresh every day",
                "description": "Bread made in Jos.",
                "image_url": "",
            }),
            content_type="application/json",
        )
        self.assertEqual(about_response.status_code, 200)
        self.assertEqual(
            self.client.get(reverse("public_site_content")).json()["title"],
            "About our bakery",
        )
        dashboard_response = self.client.get(
            reverse("admin:shop_sitecontent_changelist")
        )
        self.assertRedirects(
            dashboard_response,
            reverse("admin:shop_sitecontent_about_services"),
        )
        self.assertContains(
            self.client.get(reverse("admin:shop_sitecontent_about_services")),
            "About section",
        )

        create_url = reverse("admin_services_api")
        service_payload = {
            "title": "Custom orders",
            "description": "Place an order for your event.",
            "icon_or_image": "🎂",
            "display_order": 4,
        }
        created = self.client.post(
            create_url,
            json.dumps(service_payload),
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201)
        service_id = created.json()["id"]
        self.assertEqual(
            len(self.client.get(reverse("public_services")).json()["services"]),
            4,
        )
        detail_url = reverse("admin_service_detail_api", args=[service_id])

        service_payload["title"] = "Special orders"
        updated = self.client.generic(
            "PUT",
            detail_url,
            json.dumps(service_payload),
            content_type="application/json",
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["title"], "Special orders")

        deleted = self.client.delete(detail_url)
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(Service.objects.filter(pk=service_id).exists())
        self.assertEqual(
            len(self.client.get(reverse("public_services")).json()["services"]),
            3,
        )
        self.assertEqual(
            SiteContent.objects.get(pk=1).title,
            "About our bakery",
        )


class StorefrontCacheTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_branch_admin_changes_invalidate_cached_homepage_content(self):
        first_response = self.client.get(reverse("home"))
        self.assertNotContains(first_response, "Rayfield Branch")

        Branch.objects.create(
            name="Rayfield Branch",
            address="Rayfield, Jos",
            opening_hours="7am - 9pm",
        )

        second_response = self.client.get(reverse("home"))
        self.assertContains(second_response, "Rayfield Branch")


class RequestRateLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client.defaults["REMOTE_ADDR"] = f"rate-limit-test-{uuid.uuid4()}"

    def test_password_reset_requests_are_throttled_per_client(self):
        for _ in range(10):
            response = self.client.post(
                reverse("password_reset"),
                {"email": "not-registered@example.com"},
            )
            self.assertEqual(response.status_code, 302)

        response = self.client.post(
            reverse("password_reset"),
            {"email": "not-registered@example.com"},
        )
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, "too many requests", status_code=429)

    def test_api_rate_limit_returns_a_json_error(self):
        @rate_limit("test-json-api", limit=1, period=60)
        def endpoint(request):
            return HttpResponse("ok")

        request = RequestFactory().post(
            "/api/test/",
            data="{}",
            content_type="application/json",
            REMOTE_ADDR=self.client.defaults["REMOTE_ADDR"],
        )
        self.assertEqual(endpoint(request).status_code, 200)

        response = endpoint(request)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            json.loads(response.content),
            {"error": "Too many requests. Please wait and try again."},
        )


@override_settings(DEBUG=False)
class FriendlyErrorPageTests(TestCase):
    def test_missing_page_renders_the_storefront_404_page(self):
        response = self.client.get("/not-a-real-page/")
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "Page not found", status_code=404)

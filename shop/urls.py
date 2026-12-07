from django.urls import path

from . import views

urlpatterns = [
    path("manifest.json", views.pwa_manifest, name="pwa_manifest"),
    path("sw.js", views.pwa_service_worker, name="pwa_service_worker"),
    path("api/site-content/", views.public_site_content, name="public_site_content"),
    path("api/services/", views.public_services, name="public_services"),
    path(
        "api/admin/site-content/",
        views.admin_site_content_api,
        name="admin_site_content_api",
    ),
    path(
        "api/admin/services/",
        views.admin_services_api,
        name="admin_services_api",
    ),
    path(
        "api/admin/services/<int:service_id>/",
        views.admin_service_detail_api,
        name="admin_service_detail_api",
    ),
    path("about/", views.about_page, name="about"),
    path("services/", views.services_page, name="services"),
    path("", views.home, name="home"),
    path("retailer/order/", views.retailer_order, name="retailer_order"),
    path(
        "retailer/switch-to-customer/",
        views.switch_to_customer,
        name="switch_to_customer",
    ),
    path(
        "retailer/register/",
        views.retailer_registration,
        name="retailer_registration",
    ),
    path("order/create/", views.create_order, name="create_order"),
    path("account/register/", views.register_customer, name="customer_register"),
    path("account/login/", views.customer_login, name="customer_login"),
    path("account/logout/", views.customer_logout, name="customer_logout"),
    path("account/orders/", views.customer_orders, name="customer_orders"),
    path(
        "account/orders/<int:order_id>/hide/",
        views.hide_customer_order,
        name="hide_customer_order",
    ),
    path(
        "account/settings/",
        views.customer_profile_settings,
        name="customer_profile_settings",
    ),
    path("account/password-reset/", views.password_reset_request, name="password_reset"),
    path(
        "account/password-reset/done/",
        views.password_reset_done,
        name="password_reset_done",
    ),
    path(
        "account/password-reset/set-password/",
        views.password_reset_set_password,
        name="password_reset_set_password",
    ),
    path(
        "account/password-reset/confirm/<uidb64>/<token>/",
        views.password_reset_confirm,
        name="password_reset_confirm",
    ),
    path(
        "account/password-reset/complete/",
        views.password_reset_complete,
        name="password_reset_complete",
    ),
    path(
        "order/paystack/initialize/",
        views.initialize_paystack_payment,
        name="initialize_paystack_payment",
    ),
    path(
        "payments/paystack/callback/",
        views.paystack_callback,
        name="paystack_callback",
    ),
    path(
        "payments/paystack/webhook/",
        views.paystack_webhook,
        name="paystack_webhook",
    ),
    path(
        "api/webhooks/paystack",
        views.paystack_webhook,
        name="paystack_webhook_api",
    ),
    path(
        "order/receipt/<uuid:order_id>/",
        views.payment_receipt,
        name="payment_receipt",
    ),
    path(
        "staff/settings/email/",
        views.branch_notification_email,
        name="branch_notification_email",
    ),
    path(
        "staff/verify/<uuid:order_id>/",
        views.branch_verify_order,
        name="branch_verify_order",
    ),
    path("staff/scanner/", views.branch_scanner, name="branch_scanner"),
    path(
        "staff/scanner/verify/",
        views.scanner_order_action,
        name="scanner_order_action",
    ),
]

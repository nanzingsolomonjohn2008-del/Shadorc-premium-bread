import logging
import base64
import json
from decimal import Decimal
from html import escape
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.template.loader import render_to_string
from django.utils import timezone

from .models import EmailSettings


logger = logging.getLogger(__name__)

RESEND_API_URL = "https://api.resend.com/emails"


class ResendError(Exception):
    pass


def send_password_reset_link(email, reset_url):
    return send_resend_email(
        [email],
        "Reset your Shadorc Bakery password",
        text=(
            "We received a request to reset your Shadorc Bakery password.\n\n"
            f"Set a new password using this secure link:\n{reset_url}\n\n"
            "If you did not request this, you can safely ignore this email."
        ),
        html=render_to_string(
            "shop/password_reset_email.html",
            {"reset_url": reset_url},
        ),
    )


def send_password_reset_code(email, code):
    return send_resend_email(
        [email],
        "Your Shadorc password reset code",
        text=(
            "Use this code to reset your Shadorc account password:\n\n"
            f"{code}\n\n"
            "This code expires in 10 minutes and can only be used once. "
            "If you did not request a password reset, you can safely ignore this email."
        ),
        html=render_to_string(
            "shop/password_reset_code_email.html",
            {"code": code},
        ),
    )


def send_resend_email(recipients, subject, text=None, html=None, attachments=None):
    configuration = EmailSettings.objects.filter(pk=1).first()
    sender_email = (
        configuration.sender_email
        if configuration and configuration.sender_email
        else settings.RESEND_FROM_EMAIL
    )
    api_key = settings.RESEND_API_KEY
    if configuration and configuration.encrypted_api_key:
        try:
            api_key = configuration.get_api_key()
        except ImproperlyConfigured as error:
            raise ResendError("The saved Resend API key is unavailable.") from error
    if not sender_email or not api_key:
        raise ResendError("Email Settings are not configured.")

    payload = {
        "from": sender_email,
        "to": recipients,
        "subject": subject,
    }
    if text is not None:
        payload["text"] = text
    if html:
        payload["html"] = html
    if attachments:
        payload["attachments"] = [
            {
                "filename": filename,
                "content": base64.b64encode(content).decode("ascii"),
            }
            for filename, content in attachments
        ]
    requested_url = settings.RESEND_API_URL.strip()
    if not requested_url.startswith("https://"):
        raise ResendError(
            f"Invalid Resend API URL: {requested_url or '(empty)'}. "
            "The URL must start with https://."
        )
    request = Request(
        requested_url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=15) as response:
            if not 200 <= response.status < 300:
                logger.error(
                    "Resend returned HTTP %s for URL %s.",
                    response.status,
                    requested_url,
                )
                raise ResendError(
                    f"Resend returned HTTP {response.status} for {requested_url}."
                )
    except HTTPError as error:
        try:
            response_body = error.read().decode("utf-8", errors="replace").strip()
        except OSError:
            response_body = ""
        logger.error(
            "Resend HTTP error: URL=%s, status=%s, reason=%s, response=%s",
            requested_url,
            error.code,
            error.reason,
            response_body or "(empty)",
        )
        detail = f": {response_body}" if response_body else ""
        raise ResendError(
            f"Resend returned HTTP {error.code} for {requested_url}{detail}"
        ) from error
    except URLError as error:
        logger.error(
            "Resend network error: URL=%s, reason=%r",
            requested_url,
            error.reason,
        )
        raise ResendError(
            f"Could not connect to Resend at {requested_url}: {error.reason}"
        ) from error
    except (TimeoutError, OSError) as error:
        logger.error(
            "Resend request failed: URL=%s, error=%s",
            requested_url,
            error,
        )
        raise ResendError(
            f"Could not connect to Resend at {requested_url}: {error}"
        ) from error
    return True


def send_order_email(
    email,
    orders,
    payment_received=False,
    receipt_url="",
    receipt_qr_pngs=None,
):
    subject = "Payment receipt — Shadorc Bakery" if payment_received else "Your Shadorc Bakery order"
    lines = ["Thank you for ordering from Shadorc Bakery.", ""]
    html_lines = [
        "<h1>Payment receipt — Shadorc Bakery</h1>",
        "<p>Thank you for your order. Payment is confirmed.</p>",
    ]
    for order in orders:
        lines.extend([
            f"{order.pickup_code} — {order.branch.display_name}",
            f"Pickup address: {order.branch.address or 'Address not provided'}",
            f"Branch hours: {order.branch.opening_hours or 'Hours not provided'}",
            f"Payment method: {order.get_payment_method_display()}",
            f"Payment status: {'PAID' if order.is_paid else 'Unpaid'}",
            "",
        ])
        html_lines.extend([
            f"<h2>{escape(order.pickup_code)} — {escape(order.branch.display_name)}</h2>",
            (
                f"<p>Pickup address: {escape(order.branch.address or 'Address not provided')}"
                f"<br>Branch hours: {escape(order.branch.opening_hours or 'Hours not provided')}</p>"
            ),
            "<strong>PAID</strong>",
            "<ul>",
        ])
        for item in order.items.all():
            item_line = (
                f"{item.quantity} x {item.product_name} — "
                f"₦{item.line_total:,.2f}"
            )
            lines.append(item_line)
            html_lines.append(f"<li>{escape(item_line)}</li>")
        lines.extend([
            f"Total: ₦{order.total_amount:,.2f}",
            f"Service fee: ₦{order.service_fee:,.2f}",
            "",
        ])
        html_lines.extend([
            "</ul>",
            f"<p>Items: ₦{order.total_amount:,.2f} · Service fee: ₦{order.service_fee:,.2f}</p>",
        ])
    total_paid = sum((order.payment_total for order in orders), Decimal("0.00"))
    lines.append(f"TOTAL PAID: ₦{total_paid:,.2f}")
    html_lines.append(f"<h2>TOTAL PAID: ₦{total_paid:,.2f}</h2>")
    if receipt_url:
        lines.extend(["View your receipt and QR pickup code:", receipt_url])
        html_lines.append(f'<p><a href="{receipt_url}">View your receipt and QR pickup code</a></p>')
    html_lines.append("<p>Total paid includes the ₦50 service fee.</p>")
    attachments = [
        (f"{order.pickup_code}-pickup-qr.png", receipt_qr_pngs[order.id])
        for order in orders
        if receipt_qr_pngs and order.id in receipt_qr_pngs
    ]
    try:
        return send_resend_email(
            [email],
            subject,
            "\n".join(lines),
            "".join(html_lines),
            attachments=attachments,
        )
    except ResendError:
        logger.exception("Could not send Shadorc order email to %s", email)
        return False


def send_branch_order_email(
    order,
    receipt_url="",
    receipt_qr_png=None,
    scanner_url="",
):
    recipient = order.branch.email or (
        order.branch.staff_user.email if order.branch.staff_user_id else ""
    )
    if not recipient:
        logger.error("No notification email is configured for branch %s.", order.branch_id)
        return False
    lines = [
        f"Payment receipt for {order.pickup_code}.",
        f"Order type: {order.get_order_type_display()}",
        f"Branch: {order.branch.display_name}",
        f"Customer: {order.customer_name} ({order.customer_phone})",
        f"Branch item subtotal: ₦{order.total_amount:,.2f}",
        f"Service fee: ₦{order.service_fee:,.2f}",
        f"Total paid: ₦{order.payment_total:,.2f}",
        f"Payment reference: {order.payment_reference}",
        "Items:",
    ]
    html_lines = [
        f"<h1>Payment receipt — {escape(order.pickup_code)}</h1>",
        f"<p>Order type: {escape(order.get_order_type_display())}</p>",
        f"<p>Customer: {escape(order.customer_name)} ({escape(order.customer_phone)})</p>",
        f"<p>Branch: {escape(order.branch.display_name)}</p>",
        "<strong>PAID</strong><ul>",
    ]
    if order.order_type == "retailer":
        pickup_time = (
            timezone.localtime(order.pickup_time).strftime("%d %b %Y, %I:%M %p")
            if order.pickup_time
            else "Not selected"
        )
        retailer_details = [
            f"Business: {order.retailer_business_name}",
            f"Email: {order.customer_email}",
            f"Pickup date and time: {pickup_time}",
        ]
        lines[2:2] = retailer_details
        html_lines.insert(
            2,
            f"<p>Business: {escape(order.retailer_business_name)} "
            f"({escape(order.customer_email)})</p>",
        )
        html_lines.insert(
            3,
            f"<p>Pickup date and time: {escape(pickup_time)}</p>",
        )
    for item in order.items.all():
        line = f"{item.quantity} x {item.product_name} — ₦{item.line_total:,.2f}"
        lines.append(line)
        html_lines.append(f"<li>{escape(line)}</li>")
    lines.append(
        f"Customer service fee (not part of branch settlement): ₦{order.service_fee:,.2f}"
    )
    html_lines.extend([
        "</ul>",
        f"<p>Customer service fee (not part of branch settlement): ₦{order.service_fee:,.2f}</p>",
        f"<p>Total paid: ₦{order.payment_total:,.2f}</p>",
        f"<p>Payment reference: {escape(order.payment_reference)}</p>",
    ])
    if receipt_url:
        lines.extend(["Pickup verification link:", receipt_url])
        html_lines.append(
            f'<p><a href="{escape(receipt_url)}">Open pickup verification</a></p>'
        )
    if scanner_url:
        lines.extend([
            "Open the branch QR scanner (sign in with your assigned staff account if prompted):",
            scanner_url,
        ])
        html_lines.append(
            f'<p><a href="{escape(scanner_url)}">Open branch QR scanner</a> '
            "(sign in with your assigned branch staff account if prompted.)</p>"
        )
    attachments = (
        [(f"{order.pickup_code}-pickup-qr.png", receipt_qr_png)]
        if receipt_qr_png
        else None
    )
    try:
        return send_resend_email(
            [recipient],
            f"Payment receipt — {order.pickup_code}",
            "\n".join(lines),
            "".join(html_lines),
            attachments=attachments,
        )
    except ResendError:
        logger.exception("Could not send paid-order email to branch %s.", order.branch_id)
        return False

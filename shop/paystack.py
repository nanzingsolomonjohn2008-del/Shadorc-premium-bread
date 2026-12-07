import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from django.core.exceptions import ImproperlyConfigured

from .models import PaystackSettings


PAYSTACK_API_URL = "https://api.paystack.co"


class PaystackError(Exception):
    pass


def _request(secret_key, path, method, payload=None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(
        f"{PAYSTACK_API_URL}{path}",
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {secret_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (
        HTTPError,
        URLError,
        TimeoutError,
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ) as error:
        raise PaystackError(
            "Paystack could not be reached. Please try again later."
        ) from error
    if not isinstance(result, dict) or result.get("status") is not True:
        raise PaystackError("Paystack could not process this request.")
    return result.get("data")


def get_secret_key():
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


def list_nigerian_banks(secret_key):
    data = _request(secret_key, "/bank?country=nigeria&perPage=100", "GET")
    if not isinstance(data, list):
        raise PaystackError("Paystack returned an invalid Nigerian banks response.")
    banks = []
    for bank in data:
        if (
            isinstance(bank, dict)
            and isinstance(bank.get("name"), str)
            and isinstance(bank.get("code"), (str, int))
        ):
            banks.append({"name": bank["name"], "code": str(bank["code"])})
    if not banks:
        raise PaystackError("Paystack did not return any Nigerian banks.")
    return banks


def resolve_bank_account(secret_key, account_number, bank_code):
    query = urlencode({
        "account_number": account_number,
        "bank_code": bank_code,
    })
    data = _request(secret_key, f"/bank/resolve?{query}", "GET")
    if (
        not isinstance(data, dict)
        or data.get("account_number") != account_number
        or not isinstance(data.get("account_name"), str)
        or not data["account_name"].strip()
    ):
        raise PaystackError("Paystack could not verify this bank account.")
    return data


def _subaccount_payload(business_name, bank_code, account_number):
    return {
        "business_name": business_name,
        "settlement_bank": bank_code,
        "account_number": account_number,
        "percentage_charge": 0,
    }


def create_subaccount(secret_key, business_name, bank_code, account_number):
    data = _request(
        secret_key,
        "/subaccount",
        "POST",
        _subaccount_payload(business_name, bank_code, account_number),
    )
    if not isinstance(data, dict) or not str(data.get("subaccount_code", "")).startswith("ACCT_"):
        raise PaystackError("Paystack returned an invalid subaccount response.")
    return data["subaccount_code"]


def update_subaccount(secret_key, subaccount_code, business_name, bank_code, account_number):
    data = _request(
        secret_key,
        f"/subaccount/{quote(subaccount_code, safe='')}",
        "PUT",
        _subaccount_payload(business_name, bank_code, account_number),
    )
    if not isinstance(data, dict) or data.get("subaccount_code") != subaccount_code:
        raise PaystackError("Paystack returned an invalid subaccount update response.")
    return subaccount_code


def create_split(secret_key, name, subaccounts):
    data = _request(
        secret_key,
        "/split",
        "POST",
        {
            "name": name,
            "type": "flat",
            "currency": "NGN",
            "subaccounts": subaccounts,
            "bearer_type": "account",
        },
    )
    if not isinstance(data, dict) or not str(data.get("split_code", "")).startswith("SPL_"):
        raise PaystackError("Paystack returned an invalid split response.")
    return data["split_code"]


def build_branch_split(secret_key, orders):
    subaccounts = []
    for order in orders:
        if not order.branch.paystack_subaccount_code:
            raise PaystackError(
                f"{order.branch.display_name} does not have a Paystack bank account configured."
            )
        subaccounts.append({
            "subaccount": order.branch.paystack_subaccount_code,
            "share": int(order.total_amount * 100),
        })
    if not subaccounts:
        raise PaystackError("No branch accounts were found for this order.")
    reference = orders[0].payment_reference
    split_code = create_split(
        secret_key,
        f"Shadorc order {reference[:50]}",
        subaccounts,
    )
    return split_code


def initialize_transaction(
    secret_key,
    email,
    amount_kobo,
    reference,
    callback_url,
    metadata,
    split_code=None,
    transaction_charge=None,
):
    payload = {
        "email": email,
        "amount": amount_kobo,
        "currency": "NGN",
        "reference": reference,
        "callback_url": callback_url,
        "metadata": metadata,
    }
    if split_code:
        payload["split_code"] = split_code
    if transaction_charge is not None and transaction_charge > 0:
        payload["transaction_charge"] = transaction_charge
    data = _request(secret_key, "/transaction/initialize", "POST", payload)
    if (
        not isinstance(data, dict)
        or data.get("reference") != reference
        or not str(data.get("authorization_url", "")).startswith(
            "https://checkout.paystack.com/"
        )
    ):
        raise PaystackError("Paystack returned an invalid checkout response.")
    return data["authorization_url"]


def verify_transaction(secret_key, reference):
    return _request(
        secret_key,
        f"/transaction/verify/{quote(reference, safe='')}",
        "GET",
    )

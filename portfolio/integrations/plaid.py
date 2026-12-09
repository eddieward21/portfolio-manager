"""Call Plaid Sandbox and encrypt the access tokens used for brokerage sync."""

import requests
from cryptography.fernet import Fernet
from django.conf import settings


SANDBOX_URL = "https://sandbox.plaid.com"
PROD_URL = "https://production.plaid.com"

class PlaidError(Exception):
    """Report a Plaid request failure without exposing credentials."""


def _post(endpoint, **payload):
    if not settings.PLAID_CLIENT_ID or not settings.PLAID_SECRET:
        raise PlaidError("Plaid Production credentials are missing.")

    try:
        response = requests.post(
            f"{PROD_URL}{endpoint}",
            headers={
                "PLAID-CLIENT-ID": settings.PLAID_CLIENT_ID,
                "PLAID-SECRET": settings.PLAID_SECRET,
            },
            json=payload,
            timeout=20,
        )
    except requests.RequestException as exc:
        raise PlaidError(
            f"Could not reach Plaid for {endpoint} ({type(exc).__name__})."
        ) from None

    try:
        result = response.json()
    except ValueError:
        raise PlaidError(
            f"Plaid returned a non-JSON response for {endpoint} "
            f"(HTTP {response.status_code})."
        ) from None

    if not response.ok:
        code = result.get("error_code", "UNKNOWN_ERROR")
        request_id = result.get("request_id", "unavailable")
        raise PlaidError(
            f"Plaid rejected {endpoint} (HTTP {response.status_code}, "
            f"{code}, request ID {request_id})."
        )

    return result

def create_link_token(user_id):
    result = _post(
        "/link/token/create",
        user={"client_user_id": f"django-user-{user_id}"},
        client_name="Portfolio Tracker",
        products=["investments"],
        country_codes=["US"],
        language="en",
    )
    return result["link_token"]


def exchange_public_token(public_token):
    return _post("/item/public_token/exchange", public_token=public_token)


def fetch_accounts(access_token):
    return _post("/accounts/get", access_token=access_token)


def fetch_institution_name(institution_id):
    result = _post(
        "/institutions/get_by_id",
        institution_id=institution_id,
        country_codes=["US"],
    )
    return result["institution"]["name"]

def fetch_holdings(access_token):
    return _post("/investments/holdings/get", access_token=access_token)

def token_cipher():
    try:
        return Fernet(settings.PLAID_TOKEN_KEY.encode())
    except ValueError:
        raise PlaidError("PLAID_TOKEN_KEY must contain a valid Fernet key.") from None

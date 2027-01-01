"""Call Plaid Sandbox and encrypt the access tokens used for brokerage sync."""

import requests
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.utils.dateparse import parse_datetime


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


def remove_item(encrypted_token):
    try:
        token = token_cipher().decrypt(encrypted_token.encode()).decode()
    except InvalidToken:
        raise PlaidError("Unable to unlock this connection.") from None
    _post("/item/remove", access_token=token)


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

def investments_last_updated_at(access_token):
    result = _post("/item/get", access_token=access_token)
    if (result.get("item") or {}).get("error"):
        return None
    investments = (result.get("status") or {}).get("investments") or {}
    updated_at = investments.get("last_successful_update")
    return parse_datetime(updated_at) if updated_at else None


def fetch_investment_transactions(access_token, start_date, end_date, account_ids, *, before_page=None):
    transactions = []
    securities = {}
    covered_accounts = None
    total = None
    seen = set()

    while True:
        if before_page:
            before_page()
        page = _post(
            "/investments/transactions/get",
            access_token=access_token,
            start_date=start_date.isoformat(),
            end_date=end_date.isoformat(),
            options={
                "account_ids": account_ids, "count": 100, "offset": len(transactions),
            },
        )
        batch = page["investment_transactions"]
        page_total = page["total_investment_transactions"]
        page_ids = {row["investment_transaction_id"] for row in batch}
        if (total is not None and page_total != total) or seen & page_ids or len(page_ids) != len(batch):
            raise PlaidError("Plaid transaction history changed during pagination. Retry the sync.")
        total = page_total
        seen.update(page_ids)
        transactions.extend(batch)
        securities.update({
            security["security_id"]: security for security in page["securities"]
        })
        page_accounts = {account["account_id"] for account in page.get("accounts", [])}
        covered_accounts = (
            page_accounts if covered_accounts is None else covered_accounts & page_accounts
        )
        if len(transactions) == total:
            return transactions, securities, covered_accounts
        if not batch or len(transactions) > total:
            raise PlaidError("Plaid returned an incomplete transaction page.")


def token_cipher():
    try:
        return Fernet(settings.PLAID_TOKEN_KEY.encode())
    except ValueError:
        raise PlaidError("PLAID_TOKEN_KEY must contain a valid Fernet key.") from None

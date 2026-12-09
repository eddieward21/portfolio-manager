from django.shortcuts import render

# Create your views here.

"""Serve the signed-in user's portfolio dashboard."""

from django.db.models import Max

from django.db.models import Max, Sum

from portfolio.models import (
    AccountValuation,
    BrokerageAccount,
    BrokerConnection,
    HoldingSnapshot,
)
import json

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from portfolio.integrations import plaid
from portfolio.models import BrokerageAccount, BrokerConnection

from decimal import Decimal, InvalidOperation

from cryptography.fernet import InvalidToken


def _get_equity_by_currency(connections):
    totals = {}

    try:
        cipher = plaid.token_cipher()

        for connection in connections:
            access_token = cipher.decrypt(
                connection.encrypted_access_token.encode()
            ).decode()
            result = plaid.fetch_accounts(access_token)

            for account in result["accounts"]:
                if account["type"] != "investment":
                    continue

                balances = account.get("balances") or {}
                current = balances.get("current")
                currency = balances.get("iso_currency_code")

                if current is None or not currency:
                    return {}

                amount = Decimal(str(current))
                totals[currency] = totals.get(currency, Decimal("0")) + amount

    except (plaid.PlaidError, InvalidToken, InvalidOperation):
        return {}

    return dict(sorted(totals.items()))


        
@login_required
def dashboard(request):
    connections = list(
        BrokerConnection.objects.filter(
            owner=request.user,
            provider=BrokerConnection.Provider.PLAID,
        )
        .prefetch_related("accounts")
        .order_by("institution_name")
    )
    active_connections = [
        connection
        for connection in connections
        if connection.status == BrokerConnection.Status.ACTIVE
    ]
    valuations = AccountValuation.objects.filter(
    account__connection__in=active_connections,
    account__is_active=True,
    )
    latest_snapshot_date = valuations.aggregate(
        latest_date=Max("valuation_date")
    )["latest_date"]

    latest_valuations = valuations.filter(valuation_date=latest_snapshot_date)
    last_snapshot_at = latest_valuations.aggregate(
        latest_observation=Max("observed_at")
    )["latest_observation"]

    sector_rows = (
        HoldingSnapshot.objects.filter(
            valuation__in=latest_valuations,
            security__asset_type="equity",
        )
        .values("security__sector", "security__currency")
        .annotate(market_value=Sum("market_value"))
        .order_by("security__currency", "-market_value")
    )

    return render(
        request,
        "portfolio/dashboard.html",
        {
            "broker_connections": connections,
            "equity_by_currency": _get_equity_by_currency(active_connections),
            "last_snapshot_at": last_snapshot_at,
            "latest_snapshot_date": latest_snapshot_date,
            "sector_rows": sector_rows,
        },
    )

@login_required
@require_POST
def plaid_link_token(request):
    try:
        # Validate storage configuration before the user starts Link.
        plaid.token_cipher()
        link_token = plaid.create_link_token(request.user.pk)
    except plaid.PlaidError as exc:
        return JsonResponse({"error": str(exc)}, status=502)

    return JsonResponse({"link_token": link_token})


@login_required
@require_POST
def plaid_exchange(request):
    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeError):
        return JsonResponse({"error": "Expected a JSON request."}, status=400)

    public_token = payload.get("public_token") if isinstance(payload, dict) else None
    if not isinstance(public_token, str) or not public_token.strip():
        return JsonResponse({"error": "Missing Plaid public token."}, status=400)

    try:
        cipher = plaid.token_cipher()
        item = plaid.exchange_public_token(public_token)
        access_token = item["access_token"]
    except plaid.PlaidError as exc:
        return JsonResponse({"error": str(exc)}, status=502)

    connection, _ = BrokerConnection.objects.get_or_create(
        provider=BrokerConnection.Provider.PLAID,
        provider_connection_id=item["item_id"],
        defaults={
            "owner": request.user,
            "institution_name": "Linked brokerage",
            "credential_ref": "",
            "encrypted_access_token": cipher.encrypt(access_token.encode()).decode(),
            "status": BrokerConnection.Status.ACTIVE,
        },
    )
    if connection.owner_id != request.user.pk:
        return JsonResponse({"error": "This Plaid Item is already linked."}, status=409)

    # Save the Item before fetching accounts so a follow-up sync can retry
    # if Plaid is temporarily unavailable after the token exchange.
    try:
        result = plaid.fetch_accounts(access_token)
        institution_id = result["item"].get("institution_id")
        institution_name = (
            plaid.fetch_institution_name(institution_id)
            if institution_id
            else connection.institution_name
        )
    except plaid.PlaidError:
        return JsonResponse(
            {"status": "linked", "accounts_pending": True},
            status=202,
        )

    with transaction.atomic():
        connection.institution_name = institution_name
        connection.save(update_fields=["institution_name"])

        for account in result["accounts"]:
            if account["type"] != "investment":
                continue

            balances = account.get("balances") or {}
            BrokerageAccount.objects.update_or_create(
                connection=connection,
                provider_account_id=account["account_id"],
                defaults={
                    "name": account["name"],
                    "mask": account.get("mask") or "",
                    "currency": balances.get("iso_currency_code") or "USD",
                    "is_active": True,
                },
            )

    return JsonResponse({"status": "linked"})
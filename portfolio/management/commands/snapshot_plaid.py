from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from cryptography.fernet import InvalidToken
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from portfolio.integrations import plaid
from portfolio.models import (
    AccountValuation,
    BrokerageAccount,
    BrokerConnection,
    HoldingSnapshot,
    Security,
)

NEW_YORK = ZoneInfo("America/New_York")


def connection_queryset():
    return BrokerConnection.objects.filter(
        provider=BrokerConnection.Provider.PLAID,
        status=BrokerConnection.Status.ACTIVE,
        owner__isnull=False,
    ).order_by("pk")


def decimal_value(value):
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("Non-finite amount")
    return amount


@transaction.atomic
def save_snapshots(connection_id, payload, observed_at, *, midnight_date=None, market_close_date=None):
    """Store an account valuation and its holdings together."""
    connection = BrokerConnection.objects.select_for_update().get(
        pk=connection_id
    )
    if connection.status != BrokerConnection.Status.ACTIVE:
        return 0

    valuation_date = market_close_date or midnight_date or observed_at.astimezone(NEW_YORK).date()
    securities = {row["security_id"]: row for row in payload["securities"]}
    holdings_by_account = defaultdict(list)
    for holding in payload["holdings"]:
        holdings_by_account[holding["account_id"]].append(holding)

    excluded = set(connection.accounts.filter(is_active=False).values_list("provider_account_id", flat=True))
    saved = 0
    for row in payload["accounts"]:
        if row["type"] != "investment" or row["account_id"] in excluded:
            continue

        balances = row["balances"]
        currency = balances.get("iso_currency_code")
        current = balances.get("current")
        if current is None or not currency:
            raise ValueError("Investment account has no balance or ISO currency")

        account, _ = BrokerageAccount.objects.update_or_create(
            connection=connection,
            provider_account_id=row["account_id"],
            defaults={
                "name": row["name"],
                "mask": row.get("mask") or "",
                "currency": currency,
            },
        )

        existing = AccountValuation.objects.filter(
            account=account,
            valuation_date=valuation_date,
        ).first()
        if existing and (
            existing.status == AccountValuation.Status.CONFIRMED
            or existing.is_close_snapshot
            or (existing.is_midnight_snapshot and market_close_date is None)
            or existing.observed_at >= observed_at
        ):
            continue

        current_equity = decimal_value(current)
        # Keep manual flows and let transaction reconciliation revise unchanged intraday marks.
        preserve_flow = existing is not None and (
            not existing.plaid_flow_reconciled
            or (
                existing.net_equity == current_equity
                and existing.status == AccountValuation.Status.PROVISIONAL
                and market_close_date is None
                and midnight_date is None
            )
        )
        valuation, _ = AccountValuation.objects.update_or_create(
            account=account,
            valuation_date=valuation_date,
            defaults={
                "observed_at": observed_at,
                "market_session": market_close_date,
                "is_close_snapshot": market_close_date is not None,
                "is_midnight_snapshot": midnight_date is not None,
                "net_equity": current_equity,
                "cash_value": None,
                "net_external_flow": existing.net_external_flow if preserve_flow else None,
                "plaid_flow_reconciled": existing.plaid_flow_reconciled if preserve_flow else False,
                "status": AccountValuation.Status.PROVISIONAL,
            },
        )

        snapshots = []
        for holding in holdings_by_account[row["account_id"]]:
            security_data = securities[holding["security_id"]]
            security, _ = Security.objects.update_or_create(
                provider=BrokerConnection.Provider.PLAID,
                provider_security_id=security_data["security_id"],
                defaults={
                    "ticker": security_data.get("ticker_symbol") or "",
                    "name": (
                        security_data.get("name")
                        or security_data.get("ticker_symbol")
                        or security_data["security_id"]
                    ),
                    "asset_type": security_data.get("type") or "",
                    "sector": security_data.get("sector") or "",
                    "industry": security_data.get("industry") or "",
                    "currency": (
                        holding.get("iso_currency_code")
                        or security_data.get("iso_currency_code")
                        or currency
                    ),
                },
            )

            price = holding.get("institution_price")
            price_date = holding.get("institution_price_as_of")
            snapshots.append(
                HoldingSnapshot(
                    valuation=valuation,
                    security=security,
                    quantity=decimal_value(holding["quantity"]),
                    unit_price=decimal_value(price) if price is not None else None,
                    price_as_of=date.fromisoformat(price_date) if price_date else None,
                    market_value=decimal_value(holding["institution_value"]),
                )
            )

        # Replace the full set so a retry removes positions sold since the last fetch.
        valuation.holdings.all().delete()
        HoldingSnapshot.objects.bulk_create(snapshots)
        saved += 1

    return saved


class Command(BaseCommand):
    help = "Record daily valuations and holdings for active Plaid connections."

    def add_arguments(self, parser):
        parser.add_argument(
            "--midnight", action="store_true",
            help="Record the previous New York calendar day.",
        )

    def handle(self, *args, **options):
        midnight_date = None
        if options["midnight"]:
            midnight_date = timezone.localdate(timezone=NEW_YORK) - timedelta(days=1)

        def capture(connection, token):
            payload = plaid.fetch_holdings(token)
            return save_snapshots(connection.pk, payload, timezone.now(), midnight_date=midnight_date), 0

        saved, _ = run_connections(self, capture)
        self.stdout.write(f"Saved {saved} account snapshot(s).")


def run_connections(command, action):
    """Manual jobs report a failed Item without skipping other brokerages."""
    try:
        cipher = plaid.token_cipher()
    except plaid.PlaidError as exc:
        raise CommandError(str(exc)) from exc

    saved = changed = failed = 0
    for connection in connection_queryset().prefetch_related("accounts"):
        try:
            token = cipher.decrypt(connection.encrypted_access_token.encode()).decode()
            count, reconciled = action(connection, token)
            saved += count
            changed += reconciled
        except (plaid.PlaidError, InvalidToken, InvalidOperation, KeyError, TypeError, ValueError) as exc:
            failed += 1
            command.stderr.write(f"Connection {connection.pk} failed ({type(exc).__name__}).")
    if failed:
        raise CommandError(f"{failed} Plaid connection(s) failed.")
    return saved, changed

from datetime import date

from cryptography.fernet import InvalidToken
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from portfolio.integrations import plaid
from portfolio.market_calendar import NEW_YORK, market_close
from portfolio.models import AccountValuation, BenchmarkClose, BrokerageAccount, BrokerConnection

from .snapshot_plaid import decimal_value, save_snapshots
from .sync_sp500 import SYMBOL


def connection_queryset():
    return BrokerConnection.objects.filter(
        provider=BrokerConnection.Provider.PLAID,
        status=BrokerConnection.Status.ACTIVE,
        owner__isnull=False,
    ).order_by("pk")


def holdings_ready(payload, session, expected_accounts):
    accounts = {
        row["account_id"]: row
        for row in payload["accounts"] if row["type"] == "investment"
    }
    if not accounts or not expected_accounts <= accounts.keys():
        return False

    for account in accounts.values():
        balances = account["balances"]
        if balances.get("current") is None or not balances.get("iso_currency_code"):
            return False
        decimal_value(balances["current"])

    securities = {row["security_id"]: row for row in payload["securities"]}
    for holding in payload["holdings"]:
        if holding["account_id"] not in accounts:
            continue
        security = securities[holding["security_id"]]
        if security.get("is_cash_equivalent") or security.get("type") in {"cash", "cryptocurrency"}:
            continue
        if not decimal_value(holding["quantity"]):
            continue
        as_of = holding.get("institution_price_as_of")
        if not as_of or date.fromisoformat(as_of) != session:
            return False
    return True


class Command(BaseCommand):
    help = "Try once to save today's estimated portfolio close after the NYSE closes."

    def handle(self, *args, **options):
        now = timezone.now()
        session = now.astimezone(NEW_YORK).date()
        close = market_close(session)
        if close is None or now < close:
            return

        connections = list(connection_queryset().prefetch_related("accounts"))
        if not connections:
            self.stdout.write("No active Plaid connections.")
            return

        active_accounts = BrokerageAccount.objects.filter(
            connection__in=connections, is_active=True,
        )
        completed = AccountValuation.objects.filter(
            account__in=active_accounts, valuation_date=session,
            market_session=session,
        )
        if active_accounts.exists() and completed.count() == active_accounts.count():
            self.stdout.write(f"Portfolio close for {session} is already saved.")
            return

        if not BenchmarkClose.objects.filter(symbol=SYMBOL, session_date=session).exists():
            try:
                call_command("sync_sp500", session_date=session, stdout=self.stdout, stderr=self.stderr)
            except CommandError:
                self.stdout.write(f"Pending S&P 500 close for {session}. Will retry.")
                return

        try:
            cipher = plaid.token_cipher()
        except plaid.PlaidError as exc:
            raise CommandError(str(exc)) from exc

        collected = {}
        credentials = {}
        for connection in connections:
            expected = {
                account.provider_account_id for account in connection.accounts.all()
                if account.is_active
            }
            try:
                access_token = cipher.decrypt(connection.encrypted_access_token.encode()).decode()
                updated_at = plaid.investments_last_updated_at(access_token)
                if updated_at is None or timezone.is_naive(updated_at) or updated_at < close:
                    self.stdout.write(f"Connection {connection.pk}: waiting for a post-close Plaid update.")
                    return
                payload = plaid.fetch_holdings(access_token)
                if not holdings_ready(payload, session, expected):
                    self.stdout.write(f"Connection {connection.pk}: waiting for {session} holdings and balances.")
                    return
                collected[connection.pk] = (payload, timezone.now())
                credentials[connection.pk] = connection.encrypted_access_token
            except (plaid.PlaidError, InvalidToken, KeyError, TypeError, ValueError, ArithmeticError) as exc:
                self.stderr.write(f"Connection {connection.pk}: close sync pending ({type(exc).__name__}).")
                return

        with transaction.atomic():
            locked = list(connection_queryset().select_for_update())
            if {row.pk: row.encrypted_access_token for row in locked} != credentials:
                self.stdout.write("Linked accounts changed during the sync. Will retry.")
                return
            if timezone.localdate(timezone=NEW_YORK) != session:
                self.stdout.write(f"The retry window for {session} ended before the fetch completed.")
                return

            saved = 0
            for connection in locked:
                payload, observed_at = collected[connection.pk]
                account_ids = {row["account_id"] for row in payload["accounts"] if row["type"] == "investment"}
                pending_accounts = connection.accounts.filter(is_active=True).exclude(provider_account_id__in=account_ids)
                if pending_accounts.exists():
                    raise CommandError("Linked accounts changed during the sync. Will retry.")
                saved += save_snapshots(
                    connection.pk, payload, observed_at, market_close_date=session,
                )

            refreshed_accounts = BrokerageAccount.objects.filter(connection__in=locked, is_active=True)
            complete_count = AccountValuation.objects.filter(
                account__in=refreshed_accounts, valuation_date=session, market_session=session,
            ).count()
            if complete_count != refreshed_accounts.count():
                raise CommandError("A preserved valuation has no matching market session. No close was saved.")

        self.stdout.write(f"Saved {saved} estimated closing valuation(s) for {session}.")

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from portfolio.models import AccountValuation, BrokerConnection


COMMAND_MODULE = "portfolio.management.commands.snapshot_plaid"
TOKEN_KEY = Fernet.generate_key()


@override_settings(PLAID_TOKEN_KEY=TOKEN_KEY.decode())
class SnapshotPlaidTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username="snapshot-user")
        self.connection = BrokerConnection.objects.create(
            owner=user,
            provider=BrokerConnection.Provider.PLAID,
            provider_connection_id="test-item",
            institution_name="Test brokerage",
            credential_ref="",
            status=BrokerConnection.Status.ACTIVE,
            encrypted_access_token=Fernet(TOKEN_KEY)
            .encrypt(b"test-access-token")
            .decode(),
        )
        # Dec 9 at 01:00 UTC is still Dec 8 in New York.
        self.observed_at = datetime(2026, 12, 9, 1, tzinfo=timezone.utc)

    def run_snapshot(self, balance, observed_at, holdings):
        payload = {
            "accounts": [
                {
                    "account_id": "test-account",
                    "name": "Brokerage",
                    "type": "investment",
                    "balances": {
                        "current": balance,
                        "iso_currency_code": "USD",
                    },
                },
            ],
            "securities": [
                {
                    "security_id": "test-security",
                    "ticker_symbol": "VTI",
                    "name": "Total Stock Market ETF",
                    "iso_currency_code": "USD",
                },
            ],
            "holdings": holdings,
        }
        with (
            patch(f"{COMMAND_MODULE}.plaid.fetch_holdings", return_value=payload)
            as fetch_holdings,
            patch(f"{COMMAND_MODULE}.timezone.now", return_value=observed_at),
        ):
            call_command("snapshot_plaid", stdout=StringIO())

        fetch_holdings.assert_called_once_with("test-access-token")

    def test_saves_equity_and_holdings_for_new_york_date(self):
        self.run_snapshot(
            1250.50,
            self.observed_at,
            [
                {
                    "account_id": "test-account",
                    "security_id": "test-security",
                    "quantity": 5,
                    "institution_price": 200,
                    "institution_price_as_of": "2026-12-08",
                    "institution_value": 1000,
                },
            ],
        )

        valuation = AccountValuation.objects.get()
        self.assertEqual(valuation.account.connection_id, self.connection.pk)
        self.assertEqual(valuation.valuation_date, date(2026, 12, 8))
        self.assertEqual(valuation.observed_at, self.observed_at)
        self.assertEqual(valuation.net_equity, Decimal("1250.50"))
        self.assertIsNone(valuation.net_external_flow)
        self.assertEqual(valuation.status, AccountValuation.Status.PROVISIONAL)

        holding = valuation.holdings.get()
        self.assertEqual(holding.security.ticker, "VTI")
        self.assertEqual(holding.quantity, Decimal("5"))
        self.assertEqual(holding.market_value, Decimal("1000"))
        self.assertEqual(holding.price_as_of, date(2026, 12, 8))

    def test_same_day_retry_replaces_holdings_and_preserves_confirmed_value(self):
        self.run_snapshot(
            1250,
            self.observed_at,
            [
                {
                    "account_id": "test-account",
                    "security_id": "test-security",
                    "quantity": 5,
                    "institution_value": 1000,
                },
            ],
        )
        valuation = AccountValuation.objects.get()

        self.run_snapshot(1300, self.observed_at + timedelta(minutes=5), [])

        valuation.refresh_from_db()
        self.assertEqual(AccountValuation.objects.count(), 1)
        self.assertEqual(valuation.net_equity, Decimal("1300"))
        self.assertFalse(valuation.holdings.exists())

        valuation.status = AccountValuation.Status.CONFIRMED
        valuation.save(update_fields=["status"])
        self.run_snapshot(1400, self.observed_at + timedelta(minutes=10), [])

        valuation.refresh_from_db()
        self.assertEqual(valuation.net_equity, Decimal("1300"))
        self.assertEqual(valuation.status, AccountValuation.Status.CONFIRMED)
from datetime import date, datetime, timezone
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from portfolio.integrations import plaid
from portfolio.models import AccountValuation, BrokerageAccount, BrokerConnection, InvestmentTransaction


KEY = Fernet.generate_key()
TODAY = date(2026, 12, 11)
REFRESHED = datetime(2026, 12, 11, 15, tzinfo=timezone.utc)


def activity(identifier, account, subtype, amount, provider_type="cash", **extra):
    return {
        "investment_transaction_id": identifier,
        "account_id": account,
        "type": provider_type,
        "subtype": subtype,
        "date": "2026-12-10",
        "amount": amount,
        "iso_currency_code": "USD",
        **extra,
    }


@override_settings(PLAID_TOKEN_KEY=KEY.decode())
class PlaidFlowTests(TestCase):
    def setUp(self):
        owner = get_user_model().objects.create_user(username="flow-owner")
        connection = BrokerConnection.objects.create(
            owner=owner, provider="plaid", provider_connection_id="item-flow",
            institution_name="Test", encrypted_access_token=Fernet(KEY).encrypt(b"token").decode(),
        )
        self.ending = {}
        for name in ("first", "second"):
            account = BrokerageAccount.objects.create(
                connection=connection, name=name, provider_account_id=name,
            )
            for day in (9, 10):
                self.ending[name] = AccountValuation.objects.create(
                    account=account, valuation_date=date(2026, 12, day),
                    observed_at=datetime(2026, 12, day, 23, tzinfo=timezone.utc),
                    net_equity=1000,
                )

    @patch.object(plaid, "_post")
    def test_disconnect_live_accounts(self, post):
        link = BrokerConnection.objects.get(provider_connection_id="item-flow")
        other = get_user_model().objects.create_user(username="other")
        for owner, provider in [(other, "plaid"), (link.owner, "paper")]:
            BrokerConnection.objects.create(owner=owner, provider=provider, provider_connection_id=provider,
                                            encrypted_access_token=link.encrypted_access_token)
        url = "/settings/"
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(link.owner)
        self.assertNotContains(self.client.get(url), 'id="monitor-link"')
        self.assertEqual(self.client.post(url).status_code, 400)
        post.assert_not_called()
        post.side_effect = [plaid.PlaidError("offline"), {}]
        self.assertContains(self.client.post(url, {"confirm": "disconnect"}, follow=True), "Please retry")
        self.assertTrue(link.accounts.filter(is_active=True).exists())
        self.assertContains(self.client.post(url, {"confirm": "disconnect"}, follow=True), "are disconnected")
        post.assert_called_with("/item/remove", access_token="token")
        self.assertEqual(post.call_count, 2)
        link.refresh_from_db()
        self.assertEqual((link.status, link.encrypted_access_token), ("disabled", ""))
        self.assertFalse(link.accounts.filter(is_active=True).exists())
        self.assertEqual(BrokerConnection.objects.filter(status="active").count(), 2)
        self.assertEqual(AccountValuation.objects.count(), 4)

    @patch.object(plaid, "_post")
    def test_account_actions(self, post):
        account = self.ending["first"].account
        link = account.connection
        self.client.force_login(link.owner)
        url = "/settings/"
        page = self.client.get(url)
        self.assertContains(page, "Delete all accounts")
        self.assertContains(page, "Disconnect all accounts")
        self.assertNotContains(page, ">Disconnect</button>")
        self.client.post(url, {"confirm": "disconnect", "account": account.pk})
        account.refresh_from_db()
        self.assertFalse(account.is_active)
        self.assertEqual(account.valuations.count(), 2)
        self.client.post(url, {"confirm": "delete", "account": account.pk})
        self.assertFalse(account.valuations.exists())
        self.assertTrue(link.accounts.get(pk=account.pk).data_deleted)
        self.assertEqual(self.ending["second"].account.valuations.count(), 2)
        post.assert_not_called()
        self.client.post(url, {"confirm": "delete", "account": "all"})
        post.assert_called_once_with("/item/remove", access_token="token")
        self.assertFalse(BrokerConnection.objects.filter(pk=link.pk).exists())

    def sync(self, rows, *, securities=None, updated_at=REFRESHED, covered=("first", "second"), today=TODAY):
        command = "portfolio.management.commands.sync_plaid_trades"
        with (
            patch(f"{command}.timezone.localdate", return_value=today),
            patch.object(plaid, "investments_last_updated_at", return_value=updated_at),
            patch.object(plaid, "fetch_investment_transactions",
                         return_value=(rows, securities or {}, set(covered))),
        ):
            call_command("sync_plaid_trades", stdout=StringIO(), stderr=StringIO())

    def flow(self, account):
        self.ending[account].refresh_from_db()
        return self.ending[account].net_external_flow

    def test_deposits_withdrawals_and_same_day_internal_transfers(self):
        self.sync([
            activity("deposit", "first", "deposit", -500),
            activity("withdrawal", "first", "withdrawal", 75),
            activity("out", "first", "transfer", 100),
            activity("in", "second", "transfer", -100),
            activity("buy", "second", "buy", 60, "buy"),
            activity("dividend", "second", "dividend", -12),
        ])
        self.assertEqual(self.flow("first"), Decimal("325"))
        self.assertEqual(self.flow("second"), Decimal("100"))
        self.assertEqual(InvestmentTransaction.objects.count(), 6)

    def test_cash_security_transfer_requires_matching_currency(self):
        transfer = activity("in", "first", "transfer", -250, "transfer", security_id="usd")
        cash = {"type": "cash", "iso_currency_code": "USD", "ticker_symbol": "CUR:USD"}
        self.sync([transfer], securities={"usd": cash})
        self.assertEqual(self.flow("first"), Decimal("250"))
        self.sync([{**transfer, "amount": 250}], securities={"usd": cash})
        self.assertEqual(self.flow("first"), Decimal("-250"))
        for details in ({}, {"type": "cash"}, {**cash, "type": "equity"},
                        {**cash, "iso_currency_code": "EUR"}):
            with self.subTest(details=details):
                self.sync([transfer], securities={"usd": details} if details else {})
                self.assertIsNone(self.flow("first"))
        self.sync([{**transfer, "iso_currency_code": "EUR"}], securities={"usd": cash})
        self.assertIsNone(self.flow("first"))

    def test_late_activity_and_cancellation_replace_previous_values(self):
        self.sync([])
        self.assertEqual(self.flow("first"), Decimal("0"))
        deposit = activity("deposit", "first", "deposit", -500)
        self.sync([deposit])
        self.assertEqual(self.flow("first"), Decimal("500"))
        cancel = activity("void", "first", None, None, "cancel", cancel_transaction_id="deposit")
        self.sync([cancel, deposit])
        self.sync([cancel, deposit])
        self.assertEqual(self.flow("first"), Decimal("0"))
        self.assertTrue(InvestmentTransaction.objects.get(provider_transaction_id="deposit").is_canceled)
        self.assertEqual(InvestmentTransaction.objects.count(), 2)

    def test_unknown_flow_and_missing_coverage_leave_interval_pending(self):
        self.sync([], updated_at=datetime(2026, 12, 9, 22, tzinfo=timezone.utc))
        self.assertIsNone(self.flow("first"))
        self.sync([], covered=("first",))
        self.assertEqual(self.flow("first"), Decimal("0"))
        self.assertIsNone(self.flow("second"))
        self.sync([activity("inkind", "first", "transfer", None, "transfer", security_id="stock")])
        self.assertIsNone(self.flow("first"))
        self.assertEqual(self.flow("second"), Decimal("0"))

    def test_preserves_manual_flow_and_handles_uncertain_cutoffs(self):
        first = self.ending["first"]
        first.net_external_flow = Decimal("40")
        first.save(update_fields=["net_external_flow"])
        second = self.ending["second"]
        second.observed_at = datetime(2026, 12, 10, 14, tzinfo=timezone.utc)
        second.save(update_fields=["observed_at"])
        self.sync([])
        self.assertEqual(self.flow("first"), Decimal("40"))
        self.assertEqual(self.flow("second"), Decimal("0"))

        self.sync([activity("uncertain", "second", "deposit", -25)])
        self.assertIsNone(self.flow("second"))

    def test_current_day_is_reconciled_and_late_activity_revises_it(self):
        today = date(2026, 12, 10)
        stale = datetime(2026, 12, 9, 22, tzinfo=timezone.utc)
        fresh = datetime(2026, 12, 10, 22, tzinfo=timezone.utc)
        self.sync([], today=today, updated_at=stale)
        self.assertIsNone(self.flow("first"))

        self.sync([], today=today, updated_at=fresh)
        self.assertEqual(self.flow("first"), Decimal("0"))

        self.sync([activity("late", "first", "deposit", -75)], today=today)
        self.assertEqual(self.flow("first"), Decimal("75"))

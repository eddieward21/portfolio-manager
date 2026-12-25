from datetime import datetime, timedelta
from io import StringIO
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from portfolio.integrations import plaid
from portfolio.management.commands import stream_portfolio as worker
from portfolio.market_calendar import NEW_YORK, market_close
from portfolio.models import AccountValuation, BenchmarkClose, BrokerConnection

KEY = Fernet.generate_key()


@override_settings(PLAID_TOKEN_KEY=KEY.decode())
class PortfolioWorkerTests(TestCase):
    def setUp(self):
        self.worker = worker.Command(stdout=StringIO(), stderr=StringIO())
        self.now = datetime(2026, 12, 14, 10, tzinfo=NEW_YORK)
        BrokerConnection.objects.create(
            owner=get_user_model().objects.create_user(username="owner"),
            provider="plaid", provider_connection_id="one",
            encrypted_access_token=Fernet(KEY).encrypt(b"token").decode(),
        )

    def poll(self, balance, rows=()):
        day = self.now.date()
        payload = {"accounts": [{
            "account_id": "a", "type": "investment", "name": "Test",
            "balances": {"current": balance, "iso_currency_code": "USD"},
        }], "securities": [], "holdings": []}
        with (
            patch.object(worker.timezone, "now", return_value=self.now),
            patch.object(plaid, "fetch_holdings", return_value=payload) as holdings,
            patch.object(plaid, "investments_last_updated_at", return_value=self.now) as status,
            patch.object(plaid, "fetch_investment_transactions", return_value=(rows, {}, {"a"})) as trades,
        ):
            self.worker.sync(day, market_close(day))
            for method in (holdings, status, trades):
                method.assert_called_once()
        self.now += timedelta(seconds=5)

    def test_overwrite_rollover_and_reconcile(self):
        self.poll(100)
        self.poll(110)
        self.assertEqual(AccountValuation.objects.get().net_equity, 110)
        self.now = self.now.replace(day=15, hour=0)
        self.poll(120)
        self.assertEqual(list(AccountValuation.objects.order_by("valuation_date").values_list(
            "net_equity", flat=True)), [110, 120])
        self.assertEqual(AccountValuation.objects.latest("valuation_date").net_external_flow, 0)

    def test_failed_reconciliation_rolls_back_holdings(self):
        first = self.now
        self.poll(100)
        self.assertEqual(BrokerConnection.objects.get().last_successful_sync_at, first)
        with patch.object(worker, "save_and_reconcile", side_effect=ValueError), self.assertRaises(ValueError):
            self.poll(200)
        self.assertEqual(AccountValuation.objects.get().net_equity, 100)
        self.assertEqual(BrokerConnection.objects.get().last_successful_sync_at, first)

    def test_close_preserved_and_later_transactions_reconciled(self):
        self.now = self.now.replace(day=13, hour=18)
        self.poll(100)
        self.now = self.now.replace(day=14)
        BenchmarkClose.objects.create(symbol="^SP500TR", session_date=self.now.date(), close=123)
        self.poll(110)
        self.poll(150, [{"account_id": "a", "investment_transaction_id": "x",
                         "type": "cash", "subtype": "deposit", "amount": -10,
                         "iso_currency_code": "USD", "date": "2026-12-14"}])
        close = AccountValuation.objects.get(is_close_snapshot=True)
        self.assertEqual((close.net_equity, close.net_external_flow), (110, 10))

    def test_spx_rejects_cached_and_stale_and_keeps_total_return_separate(self):
        quote = {"status": "cached", "value": 100, "as_of": self.now.isoformat()}
        with patch.object(worker, "snapshot", return_value={"indices": {"SPX": quote}}):
            worker.sample_spx(self.now, Mock())
            quote["status"] = "live"
            worker.sample_spx(self.now + timedelta(minutes=5), Mock())
            self.assertFalse(BenchmarkClose.objects.exists())
            worker.sample_spx(self.now, Mock())
            quote["value"] = 120
            worker.sample_spx(self.now, Mock())
        row = BenchmarkClose.objects.get()
        self.assertEqual((row.symbol, row.close), ("SPX", 120))

    def test_daily_jobs_run_once_and_failed_jobs_back_off(self):
        with patch.object(worker, "call_command") as call:
            for _ in range(2):
                self.worker.daily("sync_sofr", self.now.date())
            call.assert_called_once_with("sync_sofr")
        fail = Mock(side_effect=ValueError)
        self.worker.run_job("Plaid", fail)
        self.worker.run_job("Plaid", fail)
        fail.assert_called_once()

    def test_manual_flow_survives_intraday_refresh(self):
        self.poll(100)
        AccountValuation.objects.update(net_external_flow=7)
        self.poll(125)
        self.assertEqual(AccountValuation.objects.get().net_external_flow, 7)

    def test_transaction_page_budget(self):
        times = worker.deque([0] * 26, maxlen=26)
        with patch.object(worker, "monotonic", return_value=55), patch.object(worker, "sleep") as wait:
            worker.limit_pages(times)
        wait.assert_called_once_with(6)

    def test_risk_daily_and_retry(self):
        cache = Mock()
        cache.get.return_value = None
        day = self.now.date()
        with (patch.object(worker, "caches", {"market_data": cache}),
              patch.object(worker, "monotonic", return_value=10) as clock,
              patch.object(worker, "call_command", side_effect=[ValueError, None]) as sync):
            def tick():
                self.worker.schedule_risk(day)
                self.worker.risk_thread.join(2)
            tick()
            tick()
            self.assertEqual(sync.call_count, 1)
            clock.return_value = 3611
            tick()
            tick()
            self.assertEqual(sync.call_count, 2)
            self.assertEqual(sync.call_args.args, ("sync_risk_data",))
            cache.get.return_value = self.now
            self.worker = worker.Command()
            tick()
            self.assertEqual(sync.call_count, 2)

from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.urls import reverse

from portfolio import paper_trading as paper
from portfolio.management.commands.snapshot_plaid import connection_queryset
from portfolio.management.commands.stream_paper_portfolio import subscribe
from portfolio.management.commands.sync_risk_data import held_securities
from portfolio.market_calendar import NEW_YORK
from portfolio.models import BrokerConnection, RiskSettings
from portfolio.portfolio_scope import paper_accounts
from portfolio.risk_engine import calibrate_portfolio

NOW = datetime(2026, 12, 24, 10, tzinfo=NEW_YORK)


@override_settings(CACHES={k: {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                              "LOCATION": "paper-test-" + k} for k in ("default", "market_data")})
class PaperTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="investor")
        self.client.force_login(self.owner)
        self.cache = caches["market_data"]
        self.addCleanup(self.cache.clear)
        clock = patch("portfolio.paper_trading.timezone.now", return_value=NOW)
        self.now = clock.start()
        self.addCleanup(clock.stop)
        self.client.post(reverse("portfolio_mode"), {"mode": "paper"})
        self.account = paper_accounts().get()
        self.ticket = dict(symbol="AAPL", account_id=self.account.pk, quantity=10, side="buy", request_id=uuid4())
        self.quote()

    def quote(self, **updates):
        data = dict(status="live", bid=Decimal("99"), ask=Decimal("101"), received=NOW.timestamp(),
                    conid=1, name="Apple", asset="equity", sector="Technology")
        self.cache.set(paper.quote_key("AAPL"), dict(data, **updates))

    def test_modes_isolate_dashboard_risk_and_plaid_worker(self):
        live = BrokerConnection.objects.create(owner=self.owner, provider="plaid", institution_name="Live only")
        live.accounts.create(provider_account_id="broker", name="Live brokerage")
        self.assertEqual(list(connection_queryset()), [live])
        url = reverse("dashboard")
        response = self.client.get(url)
        self.assertContains(response, "Place simulated trade")
        self.assertNotContains(response, "Live only")
        self.assertNotContains(response, "Connect brokerage")
        self.assertEqual(response.context["equity_by_currency"], {"USD": paper.CAPITAL})
        self.client.post(reverse("risk_control"), {"mode": "paper", "var_limit": 2})
        self.assertTrue(RiskSettings.objects.get().paper)
        self.client.post(reverse("portfolio_mode"), {"mode": "live"})
        self.assertContains(self.client.get(url), "Live only")
        self.assertFalse(self.client.get(url).context["equity_points"])
        self.assertEqual(self.client.get(url, {"account": self.account.pk}).status_code, 404)
        self.assertEqual(self.client.get(url, {"refresh": "metrics", "mode": "paper"}).status_code, 409)
        self.assertEqual(self.client.post(reverse("paper_order"), self.ticket).status_code, 404)
        self.assertIsNone(self.client.get(url).context["risk_limits"])
        with self.assertRaisesMessage(ValueError, "No complete portfolio snapshot"):
            calibrate_portfolio(self.owner)
        self.client.post(reverse("portfolio_mode"), {"mode": "paper"})
        self.assertEqual(paper_accounts().get(), self.account)

    def test_buy_mark_partial_exit_then_sell_all(self):
        url = reverse("paper_order")
        self.client.post(url, dict(self.ticket, price="1"))
        self.client.post(url, self.ticket)
        self.assertEqual(self.account.transactions.count(), 1)
        self.assertEqual(held_securities().get().ticker, "AAPL")
        valuation = self.account.valuations.get()
        self.assertEqual(valuation.cash_value, 998990)
        self.assertEqual(valuation.net_equity, 999990)
        self.assertEqual(valuation.holdings.get().quantity, 10)
        self.quote(bid=Decimal(110), ask=Decimal(112))
        paper.mark_account(self.account.pk)
        valuation.refresh_from_db()
        self.assertEqual(valuation.net_equity, 1000100)
        for qty in (4, 6):
            self.client.post(url, dict(self.ticket, side="sell", quantity=qty, request_id=uuid4()))
            valuation.refresh_from_db()
            self.assertEqual(paper.summary(valuation)["realized"], (qty if qty == 4 else 10) * 9)
        self.assertFalse(valuation.holdings.exists())
        self.assertEqual(valuation.cash_value, 1000090)
        self.assertEqual(valuation.net_external_flow, 0)
        self.assertFalse(held_securities().exists())

    def test_rejections_are_atomic(self):
        for changes in (dict(side="sell"), dict(quantity=10000), dict(quantity=-1), dict(side="short")):
            self.client.post(reverse("paper_order"), dict(self.ticket, **changes))
        for changes in (dict(status="delayed"), dict(received=NOW.timestamp()-16), dict(bid=Decimal(102))):
            self.quote(**changes)
            self.client.post(reverse("paper_order"), self.ticket)
        self.quote()
        self.now.return_value = NOW.replace(hour=13)  # NYSE Christmas Eve early close
        self.client.post(reverse("paper_order"), self.ticket)
        self.assertFalse(self.account.transactions.exists())
        self.assertEqual(self.account.valuations.get().cash_value, paper.CAPITAL)

    def test_owner_and_reset_protection(self):
        other = get_user_model().objects.create_user(username="other")
        with self.assertRaises(ValueError):
            paper.execute(other, **self.ticket)
        self.client.post(reverse("paper_order"), self.ticket)
        self.client.post(reverse("paper_reset"), {"account_id": self.account.pk, "confirm": "reset"})
        new = paper_accounts().get()
        self.assertNotEqual(new, self.account)
        self.assertEqual(new.valuations.get().net_equity, paper.CAPITAL)
        self.client.post(reverse("paper_order"), dict(self.ticket, request_id=uuid4()))
        self.assertFalse(new.transactions.exists())
        self.assertEqual(self.account.transactions.count(), 1)
        self.assertNotContains(self.client.get(reverse("dashboard")), "Apple")

    def test_read_only_subscription_and_quote_endpoint(self):
        ib = Mock()
        ib.reqContractDetails.return_value = [SimpleNamespace(
            contract=SimpleNamespace(conId=1), stockType="COMMON", industry="Technology", longName="Apple")]
        subscribe(ib, self.cache, "AAPL")
        tick = ib.reqMktData.return_value
        tick.bid, tick.ask, tick.bidSize, tick.askSize = 99, 101, 10, 10
        tick.ticks = [SimpleNamespace(tickType=n, time=NOW) for n in (1, 2)]
        update = tick.updateEvent.connect.call_args.args[0]
        update(tick)
        self.assertIsNone(paper.live_quote("AAPL", NOW))
        tick.marketDataType = 1
        update(tick)
        response = self.client.get(reverse("paper_quote"), {"symbol": "AAPL", "account_id": self.account.pk})
        self.assertEqual(response.json()["status"], "live")
        self.assertEqual(self.cache.get(paper.demand_key(self.account.pk)), "AAPL")
        ib.placeOrder.assert_not_called()

    def test_closed_session_and_weekend_carry(self):
        paper.execute(self.owner, **self.ticket)
        self.now.return_value = NOW.replace(hour=14)
        paper.mark_account(self.account.pk)
        self.assertTrue(self.account.valuations.get().is_close_snapshot)
        self.now.return_value = NOW + timedelta(days=1)
        paper.mark_account(self.account.pk)
        latest = self.account.valuations.latest("valuation_date")
        self.assertEqual(latest.net_equity, 999990)
        self.assertEqual(latest.holdings.get().price_as_of, NOW.date())

    def test_overnight_actions_apply_once_and_do_not_change_yesterday(self):
        paper.execute(self.owner, **self.ticket)
        monday = NOW + timedelta(days=4)
        self.now.return_value = monday
        self.quote(received=monday.timestamp(), bid=Decimal("49"), ask=Decimal("51"))
        events = {("AAPL", NOW.date(), monday.date()): [(monday.date(), Decimal(2), Decimal("0.5"))]}
        paper.mark_account(self.account.pk, events)
        paper.mark_account(self.account.pk, events)
        before, after = self.account.valuations.order_by("valuation_date")
        self.assertEqual(before.holdings.get().quantity, 10)
        self.assertEqual(after.holdings.get().quantity, 20)
        self.assertEqual(after.cash_value, 999000)
        self.assertEqual(paper.summary(after)["unrealized"], -10)
        self.assertEqual(paper.summary(after)["realized"], 10)
        self.assertEqual(self.account.transactions.count(), 3)

    def test_stale_marks_retained_without_allowing_execution(self):
        paper.execute(self.owner, **self.ticket)
        self.now.return_value = NOW + timedelta(minutes=1)
        paper.mark_account(self.account.pk)
        v = self.account.valuations.get()
        self.assertEqual(v.net_equity, 999990)
        self.assertEqual(paper.summary(v)["stale"], ["AAPL"])
        self.assertContains(self.client.get(reverse("dashboard")), "Last known prices")

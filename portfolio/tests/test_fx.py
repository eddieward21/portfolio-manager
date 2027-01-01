from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from portfolio.integrations import ibkr_fx as feed
from portfolio.integrations.bond_snapshots import LIVE_KEY
from portfolio.management.commands.stream_ibkr_fx import stream


@override_settings(CACHES={name: {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                                 "LOCATION": "test-fx-" + name} for name in ("default", "market_data")})
class FXTests(TestCase):
    def setUp(self):
        self.cache = caches["market_data"]
        self.cache.clear()
        self.client.force_login(get_user_model().objects.create_user(username="fx", is_staff=True))
        self.now = timezone.now()
        self.quote = dict(mode="live", bid=1.1, ask=1.1002, close=1.09, bid_at=self.now, ask_at=self.now)
        self.bars = [SimpleNamespace(date=date(2026, 1, d), close=1.09) for d in (5, 6)]

    def test_page_and_endpoints(self):
        page = self.client.get(reverse("fx"))
        self.assertContains(page, "Major pairs")
        for pair in feed.PAIRS:
            self.assertContains(page, f'value="{pair}"')
        for endpoint in ("fx_live_data", "fx_history"):
            url = reverse(endpoint)
            self.assertIn("no-store", self.client.get(url)["Cache-Control"])
            self.assertEqual(self.client.post(url).status_code, 405)
        self.client.logout()
        for endpoint in ("fx_live_data", "fx_history"):
            self.assertEqual(self.client.get(reverse(endpoint)).status_code, 302)

    def test_midpoints_modes_and_spreads(self):
        self.cache.set(feed.QUOTES, {"EURUSD": self.quote, "GBPUSD": dict(self.quote, bid=2),
                                    "USDJPY": dict(self.quote, mode="delayed", bid=151, ask=151.012)})
        quotes = self.client.get(reverse("fx_live_data")).json()["quotes"]
        self.assertAlmostEqual(quotes["EURUSD"]["spot"], 1.1001)
        self.assertAlmostEqual(quotes["EURUSD"]["change"], (1.1001 / 1.09 - 1) * 100)
        self.assertAlmostEqual(quotes["EURUSD"]["spread"], 2)
        self.assertAlmostEqual(quotes["USDJPY"]["spread"], 1.2)
        self.assertEqual(quotes["USDJPY"]["status"], "delayed")
        self.assertEqual(quotes["GBPUSD"]["status"], "unavailable")
        self.assertEqual(quotes["AUDUSD"]["status"], "unavailable")

    def test_old_side_and_gateway_alert(self):
        self.quote["bid_at"] -= timedelta(minutes=1)
        self.cache.set(feed.QUOTES, {"EURUSD": self.quote})
        self.cache.set(LIVE_KEY, {"offline_since": self.now.timestamp() - 310})
        data = self.client.get(reverse("fx_live_data")).json()
        self.assertEqual(data["gateway"], "attention")
        self.assertEqual(data["quotes"]["EURUSD"]["status"], "stale")

    def test_failed_refresh_preserves_history(self):
        feed.save_bars(self.cache, "EURUSD", self.bars, self.now.timestamp())
        self.assertFalse(feed.save_bars(self.cache, "EURUSD", [], self.now.timestamp()))
        history = self.client.get(reverse("fx_history")).json()
        self.assertEqual(history["EURUSD"]["bars"][0], ["2026-01-05", 1.09])
        self.assertContains(self.client.get(reverse("monitoring")), "1/7 histories")

    def test_stream_publishes_two_sided_ticks_and_recovers_from_history_failure(self):
        from ib_async import Ticker, util

        ib = Mock()
        def qualify(*contracts):
            for i, contract in enumerate(contracts, 1):
                contract.conId = i
            return contracts

        ib.qualifyContracts.side_effect = qualify
        ib.isConnected.side_effect = [True] * 6 + [False]
        tickers = []

        def subscribe(contract, snapshot):
            tickers.append(Ticker(contract=contract))
            return tickers[-1]

        def advance(_):
            t = tickers[0]
            t.marketDataType, t.bid, t.ask = 1, 1.12, 1.13
            t.ticks = [SimpleNamespace(tickType=i) for i in (1, 2)]
            t.updateEvent.emit(t)
            util.sleep(0)

        ib.reqMktData.side_effect = subscribe
        ib.sleep.side_effect = advance
        ib.reqHistoricalDataAsync = AsyncMock(side_effect=[TimeoutError(), self.bars, []])
        warn = Mock()
        stream(ib, self.cache, warn)
        util.sleep(0)
        warn.assert_called_once()
        self.assertEqual(len(tickers), 7)
        self.assertEqual(feed.snapshot(self.cache, timezone.now())["EURUSD"]["status"], "live")
        self.assertIn("USDJPY", feed.histories(self.cache))
        ib.placeOrder.assert_not_called()

    def test_real_subscription_registry_skips_unqualified_pairs(self):
        from ib_async import IB, Forex

        ib = IB()
        ib.client.getReqId = Mock(side_effect=[1, 2])
        ib.client.reqMktData = Mock()
        ib.qualifyContracts = Mock(return_value=[
            Forex("EURUSD", conId=1), None, Forex("GBPUSD", conId=2), *([None] * 4)])
        warn = Mock()
        stream(ib, self.cache, warn)
        self.assertEqual([call.args[1].conId for call in ib.client.reqMktData.call_args_list], [1, 2])
        warn.assert_any_call("IBKR could not qualify USDJPY.")

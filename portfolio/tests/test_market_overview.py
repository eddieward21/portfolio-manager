from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.urls import reverse

from portfolio.integrations import ibkr_market_overview as market

NOW = datetime(2026, 12, 11, 16, tzinfo=timezone.utc)


@override_settings(CACHES={
    name: {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "indices-" + name}
    for name in ("default", "market_data")
})
class MarketOverviewTests(TestCase):
    def setUp(self):
        self.cache = caches["market_data"]
        self.addCleanup(self.cache.clear)
        self.url = reverse("equity_market_overview")
        self.ib = Mock()
        self.ib.reqMktData.side_effect = lambda contract, **kwargs: Mock(contract=contract)
        self.worker = market.MarketOverview(self.ib, self.cache)

    def test_requires_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertIsNone(self.cache.get(market.DEMAND))

    def test_page_and_demand(self):
        self.client.force_login(get_user_model().objects.create_user(username="overview"))
        page = self.client.get(reverse("equity"))
        self.assertContains(page, "data-market-index=", count=6)
        self.assertLess(page.content.index(b"market-overview\" aria"), page.content.index(b'id="add-company-title"'))
        self.assertEqual(self.client.post(self.url).status_code, 405)
        response = self.client.get(self.url)
        self.assertTrue(self.cache.get(market.DEMAND))
        self.assertEqual(response.json()["indices"]["SPX"]["status"], "connecting")
        self.assertIn("no-store", response["Cache-Control"])

    def test_percentage(self):
        self.assertAlmostEqual(market.reading("SPX", 101, 100)["change"], 1)

    def test_yield(self):
        result = market.reading("TNX", 48.83, 49.29)
        self.assertAlmostEqual(result["value"], 4.883)
        self.assertAlmostEqual(result["change"], -4.6)
        self.assertEqual(result["unit"], "bp")

    def test_invalid_ticks_and_missing_close(self):
        for invalid in (None, -1, 0, float("nan"), float("inf")):
            self.assertIsNone(market.reading("NDX", invalid, 10))
            self.assertIsNone(market.reading("NDX", 12, invalid)["change"])

    def test_partial_cache_fallback(self):
        self.cache.set(market.SAVED, {"VIX": {"value": 16, "status": "live", "received": 10}})
        self.cache.set(market.LIVE, {"SPX": {"value": 6000, "status": "live"}})
        quotes = market.snapshot(self.cache)["indices"]
        self.assertEqual(quotes["SPX"]["status"], "live")
        self.assertEqual(quotes["VIX"], {"value": 16, "status": "cached", "received": 10})
        self.assertEqual(quotes["DX"]["status"], "unavailable")

    def send(self, mode, tick, stamp=NOW):
        ticker, _, _, update = self.worker.feeds["SPX"]
        ticker.marketDataType = mode
        ticker.ticks = [SimpleNamespace(tickType=tick)]
        ticker.last = 101
        ticker.close = 100
        ticker.lastTimestamp = ticker.delayedLastTimestamp = stamp
        with patch("portfolio.integrations.ibkr_market_overview.timezone.now", return_value=NOW):
            update(ticker)

    def test_missing_stream_retries_without_disrupting_live_quotes(self):
        self.worker.refresh(NOW, 0)
        self.send(1, 4)
        self.worker.refresh(NOW, 13)
        self.assertEqual(self.ib.cancelMktData.call_count, 5)
        self.assertEqual(self.worker.feeds["SPX"][2], 3)
        self.assertEqual(self.worker.feeds["DX"][2], 4)
        self.assertEqual(self.cache.get(market.LIVE)["SPX"]["status"], "live")

    def test_old_live_timestamp_is_not_reported_as_live(self):
        self.worker.refresh(NOW, 0)
        self.send(1, 4, NOW - timedelta(hours=1))
        self.worker.refresh(NOW, 2)
        self.assertIsNone(self.cache.get(market.LIVE))

    def test_delayed_frozen_does_not_relabel_as_live(self):
        sunday = NOW + timedelta(days=2)
        self.worker.refresh(sunday, 0)
        self.assertEqual(self.worker.feeds["SPX"][2], 4)
        self.send(4, 68)
        self.worker.refresh(sunday, 2)
        self.assertEqual(self.cache.get(market.LIVE)["SPX"]["status"], "delayed frozen")

    def test_release_and_restore(self):
        self.worker.refresh(NOW, 0)
        self.send(1, 4)
        self.worker.refresh(NOW, 2)
        self.worker.stop()
        self.assertEqual(self.ib.cancelMktData.call_count, 6)
        self.assertIsNone(self.cache.get(market.LIVE))
        self.assertEqual(market.snapshot(self.cache)["indices"]["SPX"]["status"], "cached")

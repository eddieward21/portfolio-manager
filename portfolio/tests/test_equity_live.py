from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from portfolio.integrations import ibkr_equities as feeds
from portfolio.integrations.yahoo_finance import fetch_price_chart
from portfolio.management.commands.stream_ibkr_equities import Command, requested_symbols
from portfolio.models import ResearchCompany

NOW = datetime(2026, 12, 11, 10, 0, 5, tzinfo=feeds.NEW_YORK)


def trade(stamp=NOW, price=101, volume=20):
    return SimpleNamespace(time=stamp, open_=100, high=max(price, 102), low=99,
                           close=price, volume=volume)


class CandleTests(SimpleTestCase):
    def test_buckets_are_ordered_and_volume_is_counted_once(self):
        snapshot = feeds.aggregate(None, trade(), NOW)
        self.assertIsNone(feeds.aggregate(snapshot, trade(), NOW))
        later = NOW + timedelta(seconds=5)
        feeds.aggregate(snapshot, trade(later, 104), later)
        self.assertEqual(snapshot["bars"][0]["volume"], 40)
        self.assertEqual(snapshot["bars"][0]["high"], 104)
        self.assertEqual(snapshot["bars"][0]["close"], 104)
        end = NOW + timedelta(minutes=5)
        feeds.aggregate(snapshot, trade(end), end)
        self.assertEqual(len(snapshot["bars"]), 2)
        monday = NOW + timedelta(days=3)
        new = feeds.aggregate(snapshot, trade(monday), monday)
        self.assertEqual(len(new["bars"]), 1)

    def test_stale_invalid_and_after_hours_bars_are_rejected(self):
        self.assertIsNone(feeds.aggregate(None, trade(), NOW + timedelta(seconds=16)))
        self.assertIsNone(feeds.aggregate(None, trade(price=float("nan")), NOW))
        self.assertIsNone(feeds.aggregate(None, trade(volume=-1), NOW))
        for stamp in (NOW.replace(hour=9), NOW.replace(hour=16), NOW + timedelta(days=1)):
            self.assertIsNone(feeds.aggregate(None, trade(stamp), stamp))

    @patch("portfolio.integrations.yahoo_finance.yf.Ticker")
    def test_previous_session_is_only_used_for_warmup_and_change(self, factory):
        ticker = factory.return_value
        ticker.get_history_metadata.return_value = {"currency": "USD"}
        times = pd.DatetimeIndex([NOW - timedelta(days=1), NOW])
        ticker.history.side_effect = [
            pd.DataFrame({"Open": [95, 100], "High": [98, 103], "Low": [91, 99],
                          "Close": [97, 101], "Volume": [5, 80]}, index=times),
            pd.DataFrame({"Close": [96, 101]}, index=times),
        ]
        result = fetch_price_chart("JPM", "1D")
        self.assertEqual(result["warmup"], [97])
        self.assertEqual(result["previous_close"], 96)
        self.assertEqual(result["bars"], [{"open": 100, "high": 103, "low": 99,
                                          "close": 101, "volume": 80, "time": int(NOW.timestamp() * 1000)}])

    @patch("portfolio.management.commands.stream_ibkr_equities.timezone.now", return_value=NOW)
    @patch("portfolio.management.commands.stream_ibkr_equities.requested_symbols")
    @patch("portfolio.management.commands.stream_ibkr_equities.subscribe_equity")
    def test_subscription_is_reused_then_cancelled(self, subscribe, wanted, _now):
        from collections import deque

        wanted.side_effect = [{"JPM"}, {"JPM"}, set()]
        ib, cache = Mock(), Mock()
        cache.get.return_value = None
        Command().stream(ib, cache, deque(), {})
        subscribe.assert_called_once_with(ib, "JPM", cache)
        ib.cancelRealTimeBars.assert_called_once_with(subscribe.return_value)


@override_settings(CACHES={
    name: {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "test-equity-" + name}
    for name in ("default", "market_data")
})
class EquityFeedTests(TransactionTestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="viewer")
        ResearchCompany.objects.create(owner=self.owner, ticker="JPM")
        self.url = reverse("equity_live_data")
        self.market = caches["market_data"]
        self.addCleanup(self.market.clear)
        self.addCleanup(caches["default"].clear)

    def test_only_saved_symbols_can_request_a_stream(self):
        query = {"symbol": "JPM"}
        self.assertEqual(self.client.get(self.url, query).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user(username="other"))
        self.assertEqual(self.client.get(self.url, query).status_code, 404)
        self.assertEqual(self.client.get(self.url, {"symbol": "!"}).status_code, 400)
        self.assertEqual(requested_symbols(self.market), set())

    @patch("portfolio.views.timezone.now", return_value=NOW)
    def test_freshness_and_shared_demand(self, clock):
        self.client.force_login(self.owner)
        query = {"symbol": "jpm"}
        self.assertEqual(self.client.get(self.url, query).json()["status"], "historical")
        self.assertEqual(requested_symbols(self.market), {"JPM"})
        self.market.set(feeds.stream_key("JPM"), feeds.aggregate(None, trade(), NOW))
        response = self.client.get(self.url, query).json()
        self.assertEqual(response["status"], "live")
        self.assertEqual(response["remaining_ms"], 15000)
        clock.return_value += timedelta(seconds=16)
        self.assertEqual(self.client.get(self.url, query).json()["status"], "historical")

    @patch("portfolio.views.yahoo_finance.fetch_price_chart")
    def test_last_history_survives_failed_reload(self, fetch):
        self.client.force_login(self.owner)
        url = reverse("research_price_history")
        fetch.side_effect = [{"points": [{"price": 104}], "range": "1D"}, None]
        self.client.get(url, {"symbol": "JPM"})
        caches["default"].clear()
        recovered = self.client.get(url, {"symbol": "JPM"}).json()
        self.assertTrue(recovered["cached"])
        self.assertEqual(recovered["points"][0]["price"], 104)

    @patch("portfolio.views.timezone.now", return_value=NOW)
    def test_cursor_returns_only_new_points_across_hour_boundary(self, clock):
        self.client.force_login(self.owner)
        first = NOW - timedelta(seconds=10)
        snapshot = feeds.aggregate(None, trade(first), first)
        feeds.append_point(self.market, "JPM", snapshot)
        cursor = snapshot["as_of"]
        feeds.append_point(self.market, "JPM", feeds.aggregate(snapshot, trade(price=103), NOW))
        self.assertEqual(len(self.client.get(self.url, {"symbol": "JPM"}).json()["points"]), 2)
        query = {"symbol": "JPM", "since": cursor}
        result = self.client.get(self.url, query).json()
        self.assertEqual(result["points"], [[result["as_of"], 103]])
        query["since"] = result["as_of"]
        self.assertEqual(self.client.get(self.url, query).json()["points"], [])
        query["since"] = "bad"
        self.assertEqual(self.client.get(self.url, query).status_code, 400)

    @patch("portfolio.integrations.yahoo_finance.fetch_risk_prices")
    @patch("portfolio.views.timezone.now", return_value=NOW)
    def test_after_close_retry_cleanup_and_daily_return(self, clock, fetch):
        from portfolio import research_closes
        from portfolio.models import ResearchClose

        self.client.force_login(self.owner)
        snapshot = feeds.aggregate(None, trade(), NOW)
        feeds.append_point(self.market, "JPM", snapshot)
        self.client.get(self.url, {"symbol": "JPM"})
        day = NOW.date()
        clock.return_value = NOW.replace(hour=16, minute=1)
        research_closes.reconcile(clock.return_value)
        fetch.assert_not_called()
        clock.return_value += timedelta(minutes=20)
        fetch.return_value = {day - timedelta(days=1): (100, 99)}
        research_closes.reconcile(clock.return_value)
        self.assertTrue(ResearchClose.objects.filter(close=None).exists())
        self.assertIsNotNone(self.market.get(feeds.stream_key("JPM")))
        fetch.return_value[day] = (105, 104)
        research_closes.reconcile(clock.return_value)
        research_closes.reconcile(clock.return_value)
        self.assertEqual(fetch.call_count, 2)
        self.assertIsNone(self.market.get(feeds.stream_key("JPM")))
        self.assertEqual(feeds.read_points(self.market, "JPM", snapshot, 0), [])
        result = self.client.get(reverse("research_price_history"), {"symbol": "JPM"}).json()
        self.assertTrue(result["finalized"])
        self.assertEqual(len(result["points"]), 1)
        self.assertEqual(result["latest"], 105)
        self.assertAlmostEqual(result["change_percent"], .05)
        monday = NOW + timedelta(days=3)
        clock.return_value = monday
        feeds.append_point(self.market, "JPM", feeds.aggregate(None, trade(monday, 107), monday))
        live = self.client.get(self.url, {"symbol": "JPM"}).json()
        self.assertEqual(live["previous_close"], 105)
        self.assertEqual(live["baseline_date"], day.isoformat())
        self.assertEqual(len(live["points"]), 1)

    def test_holidays_and_half_days(self):
        self.assertFalse(feeds.regular_hours(NOW.replace(day=25)))
        self.assertTrue(feeds.regular_hours(NOW.replace(day=24, hour=12)))
        self.assertFalse(feeds.regular_hours(NOW.replace(day=24, hour=13)))

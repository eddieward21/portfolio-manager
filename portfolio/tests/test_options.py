from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from portfolio.integrations import ibkr_options as feed
from portfolio.management.commands.stream_ibkr_options import Streams
from portfolio.models import OptionWatchlist
from portfolio.options_analytics import analyze, expected_move, payoff
from portfolio.options_views import chain_data

EXP = "20990116"
SELECTION = ("SPY", "", 9, 0.0, False)
RAW = dict(mode="live", bid=4, ask=6, bid_at=100, ask_at=101, iv=.25, model_at=102)
CACHE = {name: {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "opts-" + name}
         for name in ("default", "market_data")}


class PricingTests(SimpleTestCase):
    def test_long_contract(self):
        self.assertEqual(payoff(110, 100, "C", 5), 500)
        self.assertEqual(payoff(110, 100, "P", 5), -500)
        self.assertEqual(payoff(95, 100, "P", 5), 0)
        self.assertEqual(expected_move(100, .2, 365), 20)
        self.assertIsNone(expected_move(100, None, 10))
        put = analyze(dict(mid=5, strike=100, right="P", multiplier=100), 101, None)
        self.assertEqual((put["loss"], put["profit"], put["breakeven"]), (500, 9500, 95))

    def test_quote_age_and_model_age_are_independent(self):
        q = feed.reading(RAW, 116)
        self.assertEqual((q["status"], q["model_status"]), ("stale", "live"))
        self.assertEqual(feed.reading(RAW, 110, True)["status"], "cached")
        self.assertEqual(feed.reading(dict(RAW, mode="delayed"), 110)["status"], "delayed")
        self.assertIsNone(feed.reading(dict(RAW, bid=7), 110)["mid"])
        self.assertIsNone(feed.number(float("nan")))
        self.assertIsNone(feed.number(float("inf")))

    def test_term_and_chain(self):
        raw = dict(RAW, strike=100, right="C", multiplier=100)
        snap = dict(stock=dict(RAW, bid=99, ask=101), expiry=EXP, strikes=[100],
                    options=[dict(raw, expiry=d) for d in (EXP, "20990220")])
        data = chain_data(snap, 110, False)
        self.assertEqual(len(data["term"]), 2)
        self.assertEqual(len(data["options"]), 1)
        self.assertEqual(data["options"][0]["breakeven"], 105)


@override_settings(CACHES=CACHE)
class FeedTests(SimpleTestCase):
    def setUp(self):
        self.cache = caches["market_data"]
        self.cache.clear()

    def test_lease_and_deduplication(self):
        with patch.object(feed, "time", return_value=100):
            feed.requests(self.cache, "a", SELECTION)
            self.assertEqual(feed.requests(self.cache, "b", SELECTION), [SELECTION])
        with patch.object(feed, "time", return_value=121):
            self.assertFalse(feed.requests(self.cache))

    def test_tick_events(self):
        ib = Mock()
        ticker = ib.reqMktData.return_value
        ticker.modelGreeks = None
        _, quote, update = feed.subscribe(ib, SimpleNamespace(secType="OPT", right="C"))
        ticker.marketDataType = 1
        ticker.ticks = [SimpleNamespace(tickType=n) for n in (1, 2)]
        ticker.ask, ticker.bid, ticker.volume, ticker.callOpenInterest = 6, 4, 200, 700
        ticker.modelGreeks = SimpleNamespace(impliedVol=.3, delta=.55, gamma=.02, theta=-.1, vega=.2)
        update(ticker)
        self.assertEqual((quote["iv"], quote["oi"], quote["bid"]), (.3, 700, 4))
        ticker.marketDataType = 2
        ticker.ticks = []
        update(ticker)
        self.assertNotIn("bid", quote)
        self.assertNotIn("iv", quote)

    def test_worker_caps_subscriptions_skips_invalid_and_cancels(self):
        ib = Mock()
        ib.reqSecDefOptParams.return_value = [SimpleNamespace(exchange="SMART", multiplier="100",
            underlyingConId=1, tradingClass="SPY", expirations=[EXP], strikes=[95, 100, 105])]

        def qualify(*contracts):
            for i, c in enumerate(contracts):
                if c.secType == "OPT":
                    c.localSymbol = f"SPY   990116{c.right}{int(c.strike * 1000):08d}"
                c.conId = i + (1 if c.secType == "STK" else 100)
            return [None if c.strike == 95 and c.right == "P" else c for c in contracts]

        ib.qualifyContracts.side_effect = qualify
        ib.reqMktData.side_effect = lambda c, **kwargs: Mock(contract=c)
        worker = Streams(ib, self.cache, 5)
        worker.cycle([SELECTION])
        worker.active["SPY"][1].update(last=100, last_at=100)
        worker.cycle([SELECTION])
        snap = self.cache.get(feed.snapshot_key(SELECTION))
        self.assertTrue(snap["limited"])
        self.assertEqual(snap["invalid"], 1)
        self.assertEqual(len(snap["options"]), 3)
        self.assertIn("SPY990116P00100000", [q["occ"] for q in snap["options"]])
        worker.cycle([SELECTION])
        self.assertEqual(len(worker.active), 5)
        worker.cycle([])
        self.assertEqual(ib.cancelMktData.call_count, 5)
        ib.placeOrder.assert_not_called()


@override_settings(CACHES=CACHE)
class OptionsPageTests(TestCase):
    def setUp(self):
        self.cache = caches["market_data"]
        self.cache.clear()
        self.user = get_user_model().objects.create_user(username="first")
        self.client.force_login(self.user)
        self.url = reverse("option_chain")
        self.watch = reverse("option_watchlist")

    def test_demand_and_validation(self):
        params = dict(symbol="spy", depth="9")
        page = self.client.get(reverse("options"))
        self.assertContains(page, "Contract watchlist")
        self.assertContains(page, 'type="date" id="expiry"')
        self.assertContains(page, 'id="matches" role="listbox" aria-label="Matching symbols" hidden')
        self.assertIn("no-store", page["Cache-Control"])
        self.assertEqual(self.client.get(self.url, params).json()["status"], "waiting")
        self.assertEqual(feed.requests(self.cache), [SELECTION])
        for invalid in [dict(depth=500), dict(expiry="bad"), dict(symbol="!"), dict(center=-1)]:
            self.assertEqual(self.client.get(self.url, params | invalid).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(self.url, params).status_code, 302)

    def test_asset_filters_and_exact_occ_lookup(self):
        page = self.client.get(reverse("options"))
        for group, ticker in zip(("Equity", "Fixed Income", "Commodities", "FX", "Volatility"),
                                 ("SPY", "TLT", "GLD", "FXE", "VXX")):
            self.assertContains(page, f">{group}</button>")
            self.assertIn(ticker, page.context["assets"][group])
        selection = ("TLT", EXP, 9, 99.5, False)
        leg = dict(RAW, expiry=EXP, strike=99.5, right="P", multiplier=100, occ="TLT990116P00099500")
        self.cache.set(feed.snapshot_key(selection), dict(stock=RAW, expiry=EXP, strikes=[99.5], options=[leg]))
        response = self.client.get(self.url, dict(symbol="TLT", expiry=EXP, depth=9, center="99.5"))
        self.assertEqual(response.json()["options"][0]["occ"], leg["occ"])

    def test_cache_fallback(self):
        snap = dict(stock=RAW, expiry=EXP, strikes=[100], options=[])
        self.cache.set(feed.snapshot_key(SELECTION) + ":saved", snap)
        data = self.client.get(self.url, dict(symbol="SPY", depth=9)).json()
        self.assertEqual(data["spot_status"], "cached")

    def test_watchlist_owner_and_server_metadata(self):
        params = dict(conid=123, action="add", strike=999)
        self.assertEqual(self.client.post(self.watch, params).status_code, 400)
        self.cache.set("options:contract:123", dict(underlying="SPY", expiration=EXP, strike=100,
                                                   right="C", trading_class="SPY", exchange="SMART"))
        for _ in range(2):
            self.assertTrue(self.client.post(self.watch, params).json()["ok"])
        item = OptionWatchlist.objects.get()
        self.assertEqual((item.expiration, item.strike), (date(2099, 1, 16), 100))
        self.assertContains(self.client.get(reverse("options")), 'data-conid="123"')
        self.client.force_login(get_user_model().objects.create_user(username="second"))
        self.assertNotContains(self.client.get(reverse("options")), 'data-conid="123"')
        self.client.post(self.watch, dict(conid=123, action="remove"))
        self.assertTrue(OptionWatchlist.objects.exists())
        self.client.force_login(self.user)
        self.client.post(self.watch, dict(conid=123, action="remove"))
        self.assertFalse(OptionWatchlist.objects.exists())

    def test_monitoring_shows_subscription_budget(self):
        self.user.is_staff = True
        self.user.save()
        self.cache.set(feed.HEALTH, dict(active=27, limit=27, limited=True, total=26,
            prices=20, latest=100, models=10, model_at=100, stocks=1, fresh_stocks=1, stock_at=100))
        response = self.client.get(reverse("monitoring"))
        self.assertContains(response, "Option Greeks")
        self.assertContains(response, "20/26 fresh")
        self.assertContains(response, "27/27 lines")

    def test_invalid_and_expired_contracts_are_rejected(self):
        self.cache.set("options:contract:123", {"expiration": "20200101"})
        self.assertEqual(self.client.post(self.watch, {"action": "add", "conid": 123}).status_code, 400)
        self.assertEqual(self.client.get(self.watch).status_code, 405)
        self.assertEqual(self.client.post(self.watch, {"action": "add", "conid": "bad"}).status_code, 400)
        self.assertFalse(OptionWatchlist.objects.exists())

    def test_tab_replaces_previous_request(self):
        for symbol in ("SPY", "AAPL"):
            self.client.get(self.url, {"symbol": symbol, "depth": 9, "tab": "one"})
        self.assertEqual(feed.requests(self.cache), [("AAPL", "", 9, 0.0, False)])

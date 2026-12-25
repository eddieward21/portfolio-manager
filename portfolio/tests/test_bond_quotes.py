from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock, patch

from dateutil.relativedelta import relativedelta

from django.core.cache.backends.locmem import LocMemCache
from django.test import SimpleTestCase

from portfolio.integrations.bond_analytics import build_snapshot
from portfolio.integrations.bond_reference import treasury_benchmarks
from portfolio.integrations.bond_snapshots import LIVE_KEY, gateway_status, publish, read_snapshot
from portfolio.integrations.ibkr_bonds import retry_missing, stream_contract


class BondQuoteTests(SimpleTestCase):
    def setUp(self):
        self.cache = LocMemCache(self.id(), {})
        self.now = datetime(2026, 12, 14, 0, 30, tzinfo=timezone.utc)
        self.bonds = [
            dict(cusip=str(year), maturity=date(year, 6, 1), coupon=0, benchmark=True, asset_class="UST")
            for year in (2027, 2028, 2029)
        ]
        self.quotes = {
            row["cusip"]: dict(mode="frozen", bid=95, ask=96, bid_at=self.now, ask_at=self.now)
            for row in self.bonds
        }

    def snapshot(self):
        return build_snapshot(self.bonds, self.quotes, date(2026, 12, 13), self.now, timedelta(minutes=1), None)

    def full_curve(self):
        self.bonds, self.quotes = [], {}
        for months in (1, 3, 6, 12, 24, 36, 60, 84, 120, 240, 357):
            maturity = date(2026, 12, 14) + relativedelta(months=months)
            self.bonds.append(dict(cusip=str(months), maturity=maturity, coupon=0,
                                   benchmark=True, asset_class="UST"))
            price = 100 / 1.04 ** (months / 12)
            self.quotes[str(months)] = dict(mode="frozen", bid=price, ask=price,
                                            bid_at=self.now, ask_at=self.now)

    def test_frozen_curve_and_analytics(self):
        self.full_curve()
        snapshot = self.snapshot()
        self.assertEqual(snapshot["status"], "frozen")
        self.assertTrue(snapshot["curve"])
        for field in ("bid_ytm", "ask_ytm", "duration", "convexity", "dv01"):
            self.assertGreater(snapshot["securities"][0][field], 0)

    def test_crossed_frozen_benchmarks_restore_coverage(self):
        self.full_curve()
        publish(self.cache, self.snapshot())
        for key in ("60", "84"):
            self.quotes[key]["bid"] += 0.0078
        snapshot = self.snapshot()
        self.assertEqual(snapshot["coverage"], 8)
        self.assertTrue(snapshot["curve"])
        self.assertEqual(snapshot["curve_crosses"], ["60", "84"])
        publish(self.cache, snapshot)
        row = read_snapshot(self.cache)["securities"][6]
        self.assertTrue(row["indicative"])
        self.assertEqual(row["bid"], self.quotes["60"]["bid"])
        for key in ("60", "84"):
            self.quotes[key]["bid"] += 0.01
        self.assertEqual(self.snapshot()["coverage"], 7)
        self.assertFalse(self.snapshot()["curve"])

    def test_cross_limits(self):
        quote = self.quotes["2027"]
        for mode, bid, ask, expected in [
            ("frozen", 99.1601, 99.16, True),
            ("delayed frozen", 98.5078, 98.5, True),
            ("frozen", 99.01, 99, True),
            ("frozen", 99.0101, 99, False),
            ("live", 99.001, 99, False),
            ("delayed", 99.001, 99, False),
            ("frozen", 99, None, False),
        ]:
            quote.update(mode=mode, bid=bid, ask=ask)
            row = self.snapshot()["securities"][0]
            self.assertEqual(bool(row.get("indicative")), expected)
            self.assertEqual("mid_ytm" in row, expected)
        quote.update(ask=98.999)
        self.bonds[0]["benchmark"] = False
        self.assertNotIn("indicative", self.snapshot()["securities"][0])
        self.bonds[0]["benchmark"] = True
        self.now += timedelta(hours=2)
        self.assertNotIn("indicative", self.snapshot()["securities"][0])

    def test_retry_respects_accepted_crosses(self):
        ib = Mock()
        self.quotes["2027"].update(bid=96.001)
        self.quotes["2028"].update(bid=96.1)
        feeds = {key: Mock() for key in self.quotes}
        rejected = feeds["2028"].contract
        retry_missing(ib, feeds, self.quotes, 2, {"2027"})
        ib.cancelMktData.assert_called_once_with(rejected)

    def test_sources_are_separate(self):
        self.full_curve()
        self.quotes["120"]["mode"] = "live"
        self.assertFalse(self.snapshot()["curve"])

    def test_missing_prices_and_restart_preserve_original_marks(self):
        publish(self.cache, self.snapshot())
        self.quotes.clear()
        self.now += timedelta(days=2)
        publish(self.cache, self.snapshot())
        self.cache.delete(LIVE_KEY)
        saved = read_snapshot(self.cache)
        self.assertEqual(saved["status"], "cached")
        row = saved["securities"][0]
        self.assertEqual(row["bid"], 95)
        self.assertEqual(row["status"], "cached")
        self.assertEqual(row["quote_at"], (self.now - timedelta(days=2)).isoformat())

    def test_empty_start(self):
        self.assertIsNone(read_snapshot(self.cache))
        self.quotes.clear()
        publish(self.cache, self.snapshot())
        self.assertEqual(read_snapshot(self.cache)["securities"][0]["status"], "unavailable")

    def test_retry_skips_live_and_restores_streaming(self):
        ib = Mock()
        feeds = {key: Mock() for key in self.quotes}
        self.quotes["2027"]["mode"] = "live"
        self.quotes["2028"].clear()
        retry_missing(ib, feeds, self.quotes, 2)
        self.assertEqual(ib.cancelMktData.call_count, 1)
        ib.reqMarketDataType.assert_called_with(2)
        retry_missing(ib, feeds, self.quotes, 3)
        ib.reqMarketDataType.assert_called_with(3)
        self.assertEqual(ib.cancelMktData.call_count, 3)

    def test_invalid_ticks_do_not_create_timestamps(self):
        quote = {}
        ticker = stream_contract(Mock(), Mock(), quote)
        ticker.close = float("nan")
        ticker.marketDataType = 2
        ticker.ticks = [Mock(tickType=1), Mock(tickType=2)]
        ticker.bid, ticker.ask = -1, float("nan")
        ticker.updateEvent.connect.call_args.args[0](ticker)
        self.assertEqual(quote, {"mode": "frozen"})

    def test_weekend_maturity_with_following_payment(self):
        self.bonds[0].update(issue_date=date(2026, 9, 30), maturity=date(2028, 9, 30), coupon=4.75)
        row = self.snapshot()["securities"][0]
        self.assertGreater(row["bid_ytm"], 0)
        self.assertGreater(row["duration"], 0)

    def test_both_sides_must_be_eligible_in_the_same_session(self):
        self.full_curve()
        for quote in self.quotes.values():
            quote["mode"] = "live"
        self.quotes["1"]["bid_at"] -= timedelta(minutes=20)
        self.assertEqual(self.snapshot()["securities"][0]["status"], "stale")
        self.assertTrue(self.snapshot()["curve"])
        self.quotes["1"]["bid_at"] -= timedelta(hours=1)
        self.assertFalse(self.snapshot()["curve"])

    def test_prior_session_not_reused_across_evening_boundary(self):
        self.now = self.now.replace(day=13, hour=23, minute=5)
        self.full_curve()
        self.quotes["120"]["ask_at"] -= timedelta(minutes=10)
        self.assertFalse(self.snapshot()["curve"])

    def test_sparse_and_wide_market_inputs_rejected(self):
        self.assertFalse(self.snapshot()["curve"])
        self.full_curve()
        self.quotes["240"]["ask"] += 1
        self.assertFalse(self.snapshot()["curve"])

    def test_bounded_terminal_extension(self):
        self.full_curve()
        last = self.snapshot()["curve"][-1]
        self.assertTrue(last["estimated"])
        self.assertAlmostEqual(last["spot_pct"], 3.92, places=2)
        self.assertNotIn("forward_1y_pct", last)
        self.bonds[-1]["maturity"] = date(2056, 5, 1)
        self.assertFalse(self.snapshot()["curve"])

    @patch("portfolio.integrations.bond_reference.requests.get")
    def test_latest_issued_nominal_benchmarks(self, get):
        note = dict(type="Note", securityTerm="9-Year 11-Month", originalSecurityTerm="10-Year",
                    issueDate="2026-12-10", datedDate="2026-11-15", maturityDate="2036-11-15",
                    interestRate="5", cusip="current")
        get.return_value.json.return_value = [
            note, dict(note, issueDate="2026-12-15", cusip="future"),
            dict(note, type="TIPS", issueDate="2026-12-11"),
            dict(note, type="Bill", securityTerm="13-Week", issueDate="2026-10-01"),
        ]
        row, = treasury_benchmarks(date(2026, 12, 13))
        self.assertEqual(row["cusip"], "current")
        self.assertEqual(row["issue_date"], date(2026, 11, 15))

    def test_benchmark_mid_yield_and_previous_close(self):
        self.quotes["2027"]["close"] = 96
        first, second, _ = self.snapshot()["securities"]
        self.assertLess(first["ask_ytm"], first["mid_ytm"])
        self.assertLess(first["mid_ytm"], first["bid_ytm"])
        self.assertGreater(first["change_bp"], 0)
        self.assertNotIn("change_bp", second)

    def test_move_changes_in_points(self):
        from portfolio.integrations.ibkr_bonds import move_quote
        ticker = Mock(last=94.60, close=96.05, marketDataType=4, delayedLastTimestamp=self.now)
        self.assertAlmostEqual(move_quote(ticker)["change"], -1.45)
        ticker.last = float("nan")
        self.assertIsNone(move_quote(ticker))

    @patch("portfolio.views.cache")
    @patch("portfolio.views.requests.get")
    def test_sofr_uses_two_overnight_fixings(self, get, cache):
        from portfolio.views import _overnight_sofr
        cache.get.return_value = None
        get.return_value.json.return_value = {"refRates": [
            {"effectiveDate": "2026-12-09", "percentRate": 3.91},
            {"effectiveDate": "2026-12-10", "percentRate": 4.15},
        ]}
        result = _overnight_sofr()
        self.assertEqual(result["value"], 4.15)
        self.assertAlmostEqual(result["change"], 24)
        cache.set.assert_called_once()


class GatewayStatusTests(SimpleTestCase):
    def test_disconnect_and_recovery(self):
        cache = LocMemCache(self.id(), {})
        now = datetime(2026, 12, 14, 16, tzinfo=timezone.utc)
        self.assertEqual(gateway_status(cache, now)["state"], "unknown")
        cache.set(LIVE_KEY, {"status": "disconnected", "offline_since": now.timestamp()})
        self.assertEqual(gateway_status(cache, now + timedelta(seconds=299))["state"], "reconnecting")
        self.assertEqual(gateway_status(cache, now + timedelta(seconds=300))["state"], "attention")
        row = {"status": "live", "quote_at": now.isoformat()}
        cache.set(LIVE_KEY, {"status": "live", "securities": [row]})
        self.assertEqual(gateway_status(cache, now)["state"], "live")
        self.assertEqual(gateway_status(cache, now + timedelta(seconds=61))["state"], "stale")
        row["status"] = "frozen"
        cache.set(LIVE_KEY, {"status": "frozen", "securities": [row]})
        self.assertEqual(gateway_status(cache, now)["state"], "stale")
        self.assertEqual(gateway_status(cache, now + timedelta(hours=7))["state"], "closed")

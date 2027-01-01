from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from portfolio.backtest_data import month_ends
from portfolio.models import ResearchCompany


class ReturnTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse("backtest_returns")
        self.params = dict(symbol="AAA", end="2008-12", months=12)
        user = get_user_model().objects.create_user(username="tester")
        ResearchCompany.objects.create(owner=user, ticker="AAA")
        self.client.force_login(user)

    def test_start_uses_month_end_before_returns(self):
        url = reverse("backtest_start")
        response = self.client.get(url, {"end": "2023-11", "months": 36})
        self.assertEqual(response.json(), {"start": "2020-11-30"})
        self.assertEqual(self.client.get(url, {"end": "2009-05", "months": 12}).json(),
                         {"start": "2008-05-30"})
        self.assertEqual(self.client.get(url, {"months": 12}).status_code, 400)

    @patch("portfolio.backtest_data.fetch_risk_prices")
    def test_covid_window(self, fetch):
        params = dict(self.params, end="2020-03", months=2)
        days = [date(2020, 1, 31), date(2020, 2, 28), date(2020, 3, 31)]
        fetch.return_value = {d: (v, v) for d, v in zip(days, [100, 90, 81])}
        self.assertEqual(self.client.get(reverse("backtest_start"), params).json()["start"], "2020-01-31")
        result = self.client.get(self.url, params).json()
        self.assertEqual(result["dates"], [d.isoformat() for d in days])
        self.assertAlmostEqual(result["returns"][1], -.1)
        self.assertEqual(self.client.get(self.url, dict(params, months=0)).status_code, 400)

    @patch("portfolio.backtest_data.fetch_risk_prices")
    def test_adjusted_month_ends(self, fetch):
        dates = month_ends(date(2008, 12, 1), 12)
        self.assertEqual(dates[0], date(2007, 12, 31))
        self.assertEqual(dates[-1], date(2008, 12, 31))
        self.assertIn(date(2008, 5, 30), dates)
        fetch.return_value = {day: (50, 100 + i) for i, day in enumerate(dates)}
        response = self.client.get(self.url, self.params).json()
        self.assertEqual(len(response["returns"]), 12)
        value = 100
        for r in response["returns"]:
            value *= 1 + r
        self.assertAlmostEqual(value, 112)
        self.client.get(self.url, self.params)
        fetch.assert_called_once_with("AAA", dates[0], dates[-1])

    @patch("portfolio.backtest_data.fetch_risk_prices", return_value={})
    def test_no_fallback(self, fetch):
        self.assertEqual(self.client.get(self.url, dict(self.params, symbol="XYZ")).status_code, 403)
        self.assertEqual(self.client.get(self.url, dict(self.params, end="2999-01")).status_code, 400)
        fetch.assert_not_called()
        self.assertEqual(self.client.get(self.url, self.params).status_code, 422)
        self.client.logout()
        self.assertEqual(self.client.get(self.url, self.params).status_code, 302)

    @patch("portfolio.backtest_data.fetch_risk_prices")
    def test_daily_adjusted_sessions_and_prior_history(self, fetch):
        from exchange_calendars import get_calendar

        params = dict(self.params, daily=252, period=2, months=3, end="2020-03")
        def prices(symbol, start, end):
            sessions = get_calendar("XNYS", start=start.isoformat(), end=end.isoformat()).sessions
            return {d.date(): (10, 100+i) for i,d in enumerate(sessions)}

        fetch.side_effect = prices
        data = self.client.get(self.url, params).json()
        self.assertEqual(data["sessions"][252], "2020-01-31")
        self.assertEqual(data["sessions"][-1], "2020-03-31")
        self.assertAlmostEqual(data["daily"][0], .01)
        self.assertEqual(len(data["returns"]), 3)
        self.assertEqual(self.client.get(self.url, dict(params, daily=999)).status_code, 400)
        self.assertEqual(self.client.get(self.url, dict(params, period=4)).status_code, 400)
        fetch.side_effect = lambda *args: {d:v for d,v in prices(*args).items() if d != date(2020,2,5)}
        self.assertEqual(self.client.get(self.url, dict(params, daily=0)).status_code, 422)

    @patch("portfolio.backtest_data.fetch_risk_prices")
    def test_optional_risk_prehistory_preserves_required_closes(self, fetch):
        from exchange_calendars import get_calendar

        params = dict(self.params, daily="optional", period=2, months=2, end="2020-03")
        sessions = get_calendar("XNYS", start="2020-01-29", end="2020-03-31").sessions
        fetch.return_value = {s.date(): (100, 100) for s in sessions}
        data = self.client.get(self.url, params).json()
        self.assertEqual(data["sessions"][0], "2020-01-29")
        self.assertEqual(data["dates"][0], "2020-01-31")
        self.assertEqual(self.client.get(self.url, dict(params, daily=252)).status_code, 422)
        self.assertEqual(self.client.get(self.url, dict(params, months=3)).status_code, 422)
        cache.clear()
        del fetch.return_value[date(2020, 2, 4)]
        self.assertEqual(self.client.get(self.url, params).status_code, 422)

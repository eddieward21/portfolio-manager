from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from unittest.mock import patch

import pandas as pd
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from portfolio.models import ResearchCompany
from portfolio.integrations.yahoo_finance import _financial_metrics, _price_metrics, fetch_price_chart, fetch_stock_research


class ResearchCalculationTests(SimpleTestCase):
    @patch("portfolio.integrations.yahoo_finance.timezone.localdate", return_value=date(2026, 12, 11))
    def test_price_indicators_use_completed_sessions(self, _clock):
        dates = pd.bdate_range(end="2026-12-11", periods=300, tz="America/New_York")
        completed_prices = [100 + index % 2 for index in range(299)]
        history = pd.DataFrame({
            "Close": [*([100] * 299), 900],
            "Adj Close": [*completed_prices, 900],
            "Dividends": [*([0] * 298), 2, 0],
        }, index=dates)

        result = _price_metrics(history, 125)
        self.assertEqual(result["last_close_date"], date(2026, 12, 10))
        self.assertAlmostEqual(result["moving_average_delta"], 0.25)
        self.assertAlmostEqual(result["dividend_yield"], 2 / 125)
        self.assertGreater(result["volatility"], 0)
        self.assertEqual(_price_metrics(history.tail(2), None)["price"], 100)
        self.assertNotIn("volatility", _price_metrics(history.tail(2), None))

    def test_reports_periods_and_leaves_missing_values_empty(self):
        quarter = pd.DataFrame(
            {pd.Timestamp("2026-09-27"): [150], pd.Timestamp("2025-09-28"): [100]},
            index=["TotalRevenue"],
        )
        income = pd.DataFrame(
            {pd.Timestamp("2026-09-27"): [500, -15, 100]},
            index=["TotalRevenue", "NetIncome", "OperatingIncome"],
        )
        balance = pd.DataFrame(
            {pd.Timestamp("2026-09-27"): [300, 125]},
            index=["TotalAssets", "TotalLiabilitiesNetMinorityInterest"],
        )

        result = _financial_metrics(quarter, income, balance)
        self.assertEqual(result["revenue_growth"], 0.5)
        self.assertEqual(result["net_income"], -15)
        self.assertEqual(result["operating_margin"], 0.2)
        self.assertIsNone(result["eps"])
        self.assertEqual(result["liabilities"], 125)


    @patch("portfolio.integrations.yahoo_finance.yf.Ticker")
    def test_falls_back_to_equivalent_yahoo_summary_fields(self, ticker):
        stock = ticker.return_value
        stock.history.return_value = pd.DataFrame()
        stock.fast_info = {"last_price": 100}
        stock.get_info.return_value = {
            "sector": " Technology ", "industry": "Consumer Electronics",
            "revenueGrowth": 0, "trailingEps": 3.25, "operatingMargins": 0.3,
        }
        stock.get_income_stmt.return_value = pd.DataFrame()
        stock.get_balance_sheet.return_value = pd.DataFrame()

        row = fetch_stock_research("AAPL")
        self.assertEqual(row["sector"], "Technology")
        self.assertEqual(row["industry"], "Consumer Electronics")
        self.assertEqual(row["revenue_growth"], 0)
        self.assertEqual(row["eps"], 3.25)
        self.assertEqual(row["operating_margin"], 0.3)


class ResearchPageTests(TestCase):
    @patch("portfolio.management.commands.backfill_research_metadata.fetch_stock_research")
    def test_backfill_missing_sectors_once(self, fetch):
        from django.core.management import call_command
        fetch.return_value = {"sector": "Technology"}
        for name in ("first", "second"):
            owner = get_user_model().objects.create_user(username=name)
            ResearchCompany.objects.create(owner=owner, ticker="ZZOLD")
        call_command("backfill_research_metadata")
        call_command("backfill_research_metadata")
        fetch.assert_called_once_with("ZZOLD")
        self.assertEqual(ResearchCompany.objects.filter(sector="Technology").count(), 2)

    def test_backtest_tab(self):
        owner = get_user_model().objects.create_user(username="backtest")
        self.client.force_login(owner)
        url = reverse("equity") + "?view=backtest"
        other = get_user_model().objects.create_user(username="other")
        ResearchCompany.objects.create(owner=other, ticker="MSFT")
        self.assertContains(self.client.get(url), "Add stocks in Research")
        ResearchCompany.objects.create(owner=owner, ticker="ZZTEST")
        response = self.client.get(url)
        self.assertContains(response, f'href="{url}" aria-current="page">Backtest</a>')
        self.assertTemplateUsed(response, "portfolio/equity_backtest.html")
        self.assertEqual([stock["s"] for stock in response.context["stocks"]], ["ZZTEST"])
        self.assertContains(response, "equity_backtest.js")
        self.assertNotContains(response, "research_chart.js")

    @patch("portfolio.views.treasury.latest_yield_curve", return_value=None)
    def test_equity_sections_and_bookmarks(self, _curve):
        self.client.force_login(get_user_model().objects.create_user(username="equity-reader"))
        url = reverse("equity")
        response = self.client.get(url)
        self.assertContains(response, 'id="research"', count=1)
        self.assertContains(response, 'id="company-news"', count=1)
        self.assertContains(response, "Add companies in")
        self.assertRedirects(self.client.get(reverse("news")), url + "#company-news",
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse("research"), {"symbol": "AAA"}),
                             url + "?symbol=AAA#research", fetch_redirect_response=False)
        for name in ("dashboard", "equity", "bonds"):
            page = self.client.get(reverse(name))
            self.assertContains(page, f'href="{url}"')
            self.assertNotContains(page, 'href="/news/"')
            self.assertNotContains(page, 'href="/research/"')

    @patch("portfolio.views.yahoo_finance.fetch_stock_research")
    def test_research_requires_login_and_reuses_cached_data(self, fetch):
        url = reverse("equity")
        self.assertEqual(self.client.get(url).status_code, 302)
        user = get_user_model().objects.create_user(username="research-tester")
        self.client.force_login(user)
        self.assertContains(self.client.get(url), "Add company")
        self.assertContains(self.client.get(url, {"symbol": "invalid / ticker"}), "Enter a ticker")
        fetch.assert_not_called()

        key = "portfolio:research:yahoo:v3:ZZTEST"
        cache.delete(key)
        self.addCleanup(cache.delete, key)
        fetch.return_value = {
            "price": 100, "trading_currency": "USD", "dividend_yield": 0,
            "moving_average_delta": -0.025,
        }
        page = self.client.get(url, {"symbol": "zztest"})
        self.assertNotContains(page, 'data-news-symbol="ZZTEST"')
        self.assertContains(page, "100.00 USD")
        self.assertContains(page, "0.00%")
        self.assertContains(page, "Below by 2.50%")
        self.assertContains(page, "—")
        self.assertContains(self.client.get(url, {"symbol": "ZZTEST"}), "100.00 USD")
        fetch.assert_called_once_with("ZZTEST")


    @patch("portfolio.views.yahoo_finance.fetch_price_chart")
    def test_price_chart_endpoint_validates_range_and_caches_separately(self, fetch):
        url = reverse("research_price_history")
        self.assertEqual(self.client.get(url, {"symbol": "ZZCHART"}).status_code, 302)
        user = get_user_model().objects.create_user(username="chart-tester")
        self.client.force_login(user)
        self.assertEqual(self.client.get(url, {"symbol": "ZZCHART", "range": "10Y"}).status_code, 400)
        fetch.assert_not_called()
        for chart_range in ("1D", "5Y"):
            key = f"portfolio:research:price-chart:ZZCHART:{chart_range}"
            cache.delete(key)
            self.addCleanup(cache.delete, key)
            fetch.return_value = {"range": chart_range, "latest": 100}
            query = {"symbol": "zzchart", "range": chart_range}
            self.assertEqual(self.client.get(url, query).json()["range"], chart_range)
            self.assertEqual(self.client.get(url, query).status_code, 200)
        self.assertEqual([call.args for call in fetch.call_args_list],
                         [("ZZCHART", "1D"), ("ZZCHART", "5Y")])


    @patch("portfolio.views.yahoo_finance.fetch_stock_research")
    def test_saved_research_companies_are_unique_and_private(self, fetch):
        url = reverse("equity")
        owner = get_user_model().objects.create_user(username="research-owner")
        other = get_user_model().objects.create_user(username="research-other")
        self.client.force_login(owner)
        fetch.side_effect = lambda symbol: {"price": 100, "sector": "Energy"} if symbol != "ZZINVALID" else {}
        for ticker in ("ZZFIRST", "ZZSECOND", "ZZINVALID"):
            key = f"portfolio:research:yahoo:v3:{ticker}"
            cache.delete(key)
            self.addCleanup(cache.delete, key)

        for ticker in ("zzfirst", "ZZFIRST", "ZZSECOND"):
            self.assertRedirects(self.client.post(url, {"symbol": ticker}), url,
                                 fetch_redirect_response=False)
        self.assertEqual(ResearchCompany.objects.filter(owner=owner, sector="Energy").count(), 2)
        self.assertContains(self.client.post(url, {"symbol": "ZZINVALID"}), "Yahoo Finance returned no data")
        response = self.client.get(url)
        self.assertContains(response, 'data-chart-symbol="ZZFIRST"')
        self.assertContains(response, 'data-chart-symbol="ZZSECOND"')
        self.assertContains(response, 'data-news-symbol="ZZFIRST"', count=1)
        self.assertContains(response, 'data-news-symbol="ZZSECOND"', count=1)
        self.assertNotContains(response, "ZZINVALID")
        self.client.force_login(other)
        self.assertNotContains(self.client.get(url), "ZZFIRST")


    def test_add_company_form_precedes_independent_research_filters(self):
        owner = get_user_model().objects.create_user(username="filter-owner")
        self.client.force_login(owner)
        url = reverse("equity")
        self.assertContains(self.client.get(url), "Add a company above to start your research.")
        ResearchCompany.objects.create(owner=owner, ticker="ZZFILTER")
        response = self.client.get(url)
        html = response.content.decode()
        form_end = html.index("</form>", html.index('id="research-search"'))
        self.assertLess(html.index('id="research-search-input"'), form_end)
        self.assertLess(form_end, html.index('id="research"'))
        self.assertLess(html.index('id="research"'), html.index('id="company-filter"'))
        self.assertLess(html.index('id="company-filter"'), html.index('id="sector-filter"'))
        self.assertContains(response, 'id="company-filter"', count=1)

    @patch("portfolio.views.yahoo_finance.fetch_stock_research")
    def test_cold_research_page_renders_without_fetching_saved_rows(self, fetch):
        owner = get_user_model().objects.create_user(username="deferred-research")
        self.client.force_login(owner)
        for ticker in ("ZZCACHED", "ZZCOLD"):
            ResearchCompany.objects.create(owner=owner, ticker=ticker)
            cache_key = f"portfolio:research:yahoo:v3:{ticker}"
            cache.delete(cache_key)
            self.addCleanup(cache.delete, cache_key)

        cache.set("portfolio:research:yahoo:v3:ZZCACHED", {
            "price": 123, "company_name": "Cached Industries", "sector": "Industrials",
        })
        response = self.client.get(reverse("equity"))
        self.assertContains(response, 'data-load-ticker="ZZCOLD"')
        self.assertContains(response, "123.00")
        self.assertContains(response, "Cached Industries")
        self.assertContains(response, 'id="sector-filter"', count=1)
        self.assertContains(response, 'data-sector="Industrials"')
        self.assertContains(response, '<td data-sector-name>Industrials</td>')
        self.assertContains(response, "Toggle price chart for ZZCACHED")
        self.assertNotContains(response, 'data-load-ticker="ZZCACHED"')
        fetch.assert_not_called()

    @patch("portfolio.views.yahoo_finance.fetch_stock_research", return_value={"price": 100})
    def test_missing_sector_is_unclassified_in_api_and_cached_page(self, fetch):
        owner = get_user_model().objects.create_user(username="sector-owner")
        self.client.force_login(owner)
        ResearchCompany.objects.create(owner=owner, ticker="ZZNONE")
        key = "portfolio:research:yahoo:v3:ZZNONE"
        cache.delete(key)
        self.addCleanup(cache.delete, key)
        response = self.client.get(reverse("research_company_data"), {"symbol": "ZZNONE"})
        self.assertEqual(response.json()["sector"], "Unclassified")
        self.assertContains(self.client.get(reverse("equity")), 'data-sector="Unclassified"')
        fetch.assert_called_once_with("ZZNONE")

    @patch("portfolio.views.yahoo_finance.fetch_stock_research")
    def test_row_endpoint_requires_ownership_and_caches_a_successful_fetch(self, fetch):
        owner = get_user_model().objects.create_user(username="deferred-row-owner")
        other = get_user_model().objects.create_user(username="deferred-row-other")
        ResearchCompany.objects.create(owner=owner, ticker="ZZROW")
        cache_key = "portfolio:research:yahoo:v3:ZZROW"
        cache.delete(cache_key)
        self.addCleanup(cache.delete, cache_key)
        url = reverse("research_company_data")
        self.assertEqual(self.client.get(url, {"symbol": "ZZROW"}).status_code, 302)
        self.client.force_login(other)
        self.assertEqual(self.client.get(url, {"symbol": "ZZROW"}).status_code, 404)
        fetch.assert_not_called()

        self.client.force_login(owner)
        fetch.side_effect = [{}, {"price": 125, "trading_currency": "USD", "sector": "Technology"}]
        self.assertEqual(self.client.get(url, {"symbol": "ZZROW"}).status_code, 503)
        for _ in range(2):
            response = self.client.get(url, {"symbol": "zzrow"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["cells"][0], "125.00 USD")
            self.assertEqual(response.json()["sector"], "Technology")
        self.assertEqual(fetch.call_count, 2)
        cache.delete(cache_key)
        stocks = self.client.get(reverse("equity"), {"view": "backtest"}).context["stocks"]
        self.assertEqual(stocks[0]["sector"], "Technology")
        self.assertEqual(fetch.call_count, 2)
        fetch.side_effect = [{"price": 125, "sector": "Unclassified"}]
        self.assertEqual(self.client.get(url, {"symbol": "ZZROW"}).json()["sector"], "Technology")


    @patch("portfolio.views.yahoo_finance.search_companies")
    def test_company_search_requires_login_and_caches_name_query(self, search):
        url = reverse("research_search")
        self.assertEqual(self.client.get(url, {"q": "JPMorgan"}).status_code, 302)
        user = get_user_model().objects.create_user(username="name-search")
        self.client.force_login(user)
        self.assertEqual(self.client.get(url, {"q": "J"}).status_code, 400)
        search.assert_not_called()
        digest = sha256(b"jpmorgan chase").hexdigest()
        cache_key = f"portfolio:research:search:{digest}"
        cache.delete(cache_key)
        self.addCleanup(cache.delete, cache_key)
        search.return_value = [{"ticker": "JPM", "name": "JPMorgan Chase", "exchange": "NYSE"}]
        for query in (" JPMorgan   Chase ", "jpmorgan chase"):
            response = self.client.get(url, {"q": query})
            self.assertEqual(response.json()["matches"][0]["ticker"], "JPM")
        search.assert_called_once_with("JPMorgan Chase")


    def test_remove_research_company_requires_owner_post_and_csrf(self):
        owner = get_user_model().objects.create_user(username="remove-research-owner")
        other = get_user_model().objects.create_user(username="remove-research-other")
        ResearchCompany.objects.create(owner=owner, ticker="ZZREMOVE")
        ResearchCompany.objects.create(owner=other, ticker="ZZKEEP")
        url = reverse("remove_research_company", args=["ZZREMOVE"])

        self.assertEqual(self.client.post(url).status_code, 302)
        self.client.force_login(other)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_login(owner)
        self.assertEqual(self.client.get(url).status_code, 405)

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(owner)
        self.assertEqual(csrf_client.post(url).status_code, 403)
        self.assertTrue(ResearchCompany.objects.filter(owner=owner, ticker="ZZREMOVE").exists())

        page = csrf_client.get(reverse("equity"))
        self.assertContains(page, 'id="research-remove-dialog"')
        self.assertContains(page, f'data-remove-url="{url}"')
        token = csrf_client.cookies["csrftoken"].value
        self.assertRedirects(csrf_client.post(url, {"csrfmiddlewaretoken": token}),
                             reverse("equity"), fetch_redirect_response=False)
        self.assertNotContains(csrf_client.get(reverse("equity")), "ZZREMOVE")
        self.assertFalse(ResearchCompany.objects.filter(owner=owner, ticker="ZZREMOVE").exists())
        self.assertTrue(ResearchCompany.objects.filter(owner=other, ticker="ZZKEEP").exists())


class ResearchChartTests(SimpleTestCase):
    @patch("portfolio.integrations.yahoo_finance.yf.Ticker")
    def test_intraday_change_is_measured_from_prior_daily_close(self, ticker):
        stock = ticker.return_value
        stock.get_history_metadata.return_value = {"currency": "USD"}
        intraday = pd.DataFrame({"Close": [95, 102, 105]}, index=pd.DatetimeIndex(
            ["2026-12-10 15:55", "2026-12-11 09:30", "2026-12-11 09:35"],
            tz="America/New_York",
        ))
        daily = pd.DataFrame({"Close": [100, 105]}, index=pd.DatetimeIndex(
            ["2026-12-10", "2026-12-11"], tz="America/New_York",
        ))
        stock.history.side_effect = [intraday, daily]

        result = fetch_price_chart("AAPL", "1D")

        self.assertEqual([p["price"] for p in result["points"]], [102, 105])
        self.assertEqual(result["baseline_date"], "2026-12-10")
        self.assertEqual(result["change"], 5)
        self.assertAlmostEqual(result["change_percent"], 0.05)



class NewsEndpointTests(TestCase):
    @patch("portfolio.views.yahoo_finance.fetch_company_news")
    def test_news_endpoint_filters_expired_articles_on_fetch_and_cache_hit(self, fetch):
        owner = get_user_model().objects.create_user(username="news-owner")
        ResearchCompany.objects.create(owner=owner, ticker="ZZNEWS")
        self.client.force_login(owner)

        key = "portfolio:news:ZZNEWS"
        cache.delete(key)
        self.addCleanup(cache.delete, key)
        now = datetime.now(timezone.utc)
        recent = {"title": "Recent article", "published_at": (now - timedelta(days=1)).isoformat()}
        expired = {"title": "Expired article", "published_at": (now - timedelta(days=8)).isoformat()}
        fetch.return_value = [recent, expired]

        for _ in range(2):
            response = self.client.get(reverse("news_company_data"), {"symbol": "ZZNEWS"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"articles": [recent]})
        fetch.assert_called_once_with("ZZNEWS")

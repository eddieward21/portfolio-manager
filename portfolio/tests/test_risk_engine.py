import json
from datetime import date

import numpy as np
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from exchange_calendars import get_calendar

from portfolio.models import (
    AccountValuation, BrokerageAccount, BrokerConnection, FactorReturn, HoldingSnapshot,
    Security, SecurityPrice,
)
from portfolio.risk_engine import FACTORS, calibrate_portfolio, fit_factors, fit_pca


class RegressionTests(SimpleTestCase):
    def setUp(self):
        self.data = np.random.default_rng(18).normal(0, .01, (126, 6))

    def test_pca_variance_and_standardized_shocks(self):
        assets = self.data.copy()
        assets[:, -1] = 0
        w = np.full(6, 1 / 6)
        result = fit_pca(assets, w, .80)
        shares = result["variance_shares"]
        k = len(result["factor_order"])
        self.assertLess(sum(shares[:k-1]), .80)
        self.assertGreaterEqual(result["retained_share"], .80)
        self.assertAlmostEqual(sum(shares), 1)
        np.testing.assert_allclose(result["factor_covariance"], np.eye(k), atol=1e-12)
        np.testing.assert_allclose(result["asset_covariance"], np.cov(assets.T), atol=1e-12)
        np.testing.assert_allclose(np.add(result["fitted_daily"], result["residual_daily"]),
                                   assets @ w, atol=1e-12)
        self.assertEqual(result["positions"][-1]["loadings"]["PC1"], 0)
        single = fit_pca(assets[:, :1], [1])
        self.assertAlmostEqual(single["portfolio"]["loadings"]["PC1"], assets[:, 0].std(ddof=1))
        with self.assertRaises(ValueError):
            fit_pca(assets[:, -1:], [1])

    def test_capm_beta(self):
        market, rf = self.data[:, 0], self.data[:, -1]
        returns = rf + .001 + 1.2 * market
        result = fit_factors(self.data[:, [0, -1]], returns[:, None], [1], ("market_excess",))
        self.assertAlmostEqual(result["portfolio"]["loadings"]["market_excess"], 1.2)
        self.assertAlmostEqual(result["portfolio"]["alpha"], .001)
        self.assertAlmostEqual(result["factor_covariance"][0][0], market.var(ddof=1))
        self.assertAlmostEqual(result["factor_correlation"][0][0], 1)

    def test_known_loadings_and_rf(self):
        beta = np.array([1.2, -.1, .2, .3, -.4])
        y = self.data[:, :5] @ beta + self.data[:, 5] + .001
        result = fit_factors(self.data, y[:, None], [1])
        p = result["portfolio"]
        np.testing.assert_allclose(list(p["loadings"].values()), beta)
        self.assertAlmostEqual(p["alpha"], .001)
        self.assertAlmostEqual(p["r_squared"], 1)
        self.assertAlmostEqual(p["annualized_residual_volatility"], 0)
        self.assertEqual(len(result["asset_covariance"]), 1)

    def test_correlated_residuals_recover_sample_covariance(self):
        noise = np.random.default_rng(7).normal(0, .015, (126, 1))
        excess = self.data[:, :2] + noise
        w = np.array([.3, .7])
        r = fit_factors(self.data, excess + self.data[:, 5:], w)
        np.testing.assert_allclose(r["asset_covariance"], np.cov(excess.T))
        np.testing.assert_allclose(np.diag(r["factor_correlation"]), 1)
        p = r["portfolio"]
        self.assertAlmostEqual(p["annualized_volatility"], np.std(excess @ w, ddof=1) * np.sqrt(252))
        self.assertAlmostEqual(p["factor_variance"] + p["residual_variance"], np.var(excess @ w, ddof=1))
        self.assertGreater(r["residual_covariance"][0][1], 0)

    def test_invalid_inputs(self):
        for x in (np.zeros_like(self.data), self.data * np.nan):
            with self.assertRaises(ValueError):
                fit_factors(x, self.data[:, :1], [1])


class CalibrationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="owner")
        self.other = get_user_model().objects.create_user(username="other")
        link = BrokerConnection.objects.create(owner=self.user, provider="plaid", status="active")
        days = get_calendar("XNYS").sessions_in_range("2025-01-02", "2025-09-30").date[-127:]
        rng = np.random.default_rng(4)
        FactorReturn.objects.bulk_create([
            FactorReturn(session_date=d, risk_free=.0001, **dict(zip(FACTORS, rng.normal(0, .01, 5))))
            for d in days[1:]
        ])
        self.accounts = []
        for i, ticker in enumerate(("AAA", "AAA", "CWS", "TLT")):
            a = BrokerageAccount.objects.create(connection=link, provider_account_id=str(i))
            self.accounts.append(a)
            v = AccountValuation.objects.create(account=a, valuation_date=date(2025, 10, 1),
                observed_at=timezone.now(), net_equity=100)
            s = Security.objects.create(provider="plaid", provider_security_id=str(i),
                ticker=ticker, asset_type="equity" if i < 2 else "etf")
            HoldingSnapshot.objects.create(valuation=v, security=s, quantity=1, market_value=100)
            SecurityPrice.objects.bulk_create([
                SecurityPrice(security=s, session_date=d, close=100, adjusted_close=100 + j / 10,
                              source_symbol=ticker) for j, d in enumerate(days)
            ])

    def test_backtest_sources(self):
        from portfolio.backtest_sources import portfolio_sources

        from portfolio.market_calendar import NEW_YORK

        AccountValuation.objects.update(valuation_date=timezone.localdate(timezone=NEW_YORK))
        current, paper, history = portfolio_sources(self.user)
        self.assertEqual(current[0]["capital"], 400)
        self.assertEqual(history[0]["capital"], 100)
        self.assertEqual(current[0]["weights"], {"AAA": 50, "CWS": 25, "TLT": 25})
        self.assertEqual(len(history), 4)
        self.assertFalse(paper)
        AccountValuation.objects.update(valuation_date=date(2000, 1, 1))
        self.assertFalse(portfolio_sources(self.user)[0])
        BrokerConnection.objects.filter(owner=self.user).update(provider="paper")
        self.assertEqual(portfolio_sources(self.user)[1][0]["capital"], 100)
        self.assertEqual(portfolio_sources(self.other), [[], [], []])

    def test_weights_coverage_and_scope(self):
        r = calibrate_portfolio(self.user, 126)
        json.dumps(r, allow_nan=False)
        self.assertEqual(r["coverage"], .75)
        self.assertEqual(r["end"], "2025-09-30")
        self.assertEqual(r["snapshot_date"], "2025-10-01")
        self.assertEqual(r["excluded"][0]["ticker"], "TLT")
        self.assertEqual([p["ticker"] for p in r["positions"]], ["AAA", "CWS"])
        self.assertAlmostEqual(r["positions"][0]["weight"], 2 / 3)
        self.assertGreater(r["portfolio"]["annualized_volatility"], 0)
        pk = self.accounts[0].pk
        self.assertEqual(calibrate_portfolio(self.user, 126, pk)["coverage"], 1)
        with self.assertRaises(ValueError):
            calibrate_portfolio(self.other, 126, pk)

    def test_missing_prices_and_sessions(self):
        SecurityPrice.objects.filter(source_symbol="CWS", session_date="2025-09-05").delete()
        result = calibrate_portfolio(self.user, 126)
        self.assertEqual(result["coverage"], .5)
        self.assertEqual(result["excluded"][-1]["reason"], "Incomplete adjusted prices")
        FactorReturn.objects.filter(session_date="2025-09-05").update(session_date="2025-09-06")
        with self.assertRaisesMessage(ValueError, "trading dates"):
            calibrate_portfolio(self.user, 126)

    def test_risk_page_views(self):
        from django.urls import reverse
        url = reverse("equity_risk")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("equity")), url)
        self.assertContains(self.client.get(url, {"model":"ff5", "days":252}), "Insufficient factor history")
        self.assertEqual(self.client.get(url, {"days": "0"}).status_code, 404)
        response = self.client.get(url, {"model": "ff5", "days": "126"})
        self.assertContains(response, "Choose a risk model")
        self.assertContains(response, "Fama–French 5", count=1)
        self.assertContains(response, "Fama–French 6", count=1)
        self.assertContains(response, "--coverage: 75.0%")
        self.assertContains(response, "Next · Risk Exposures")
        self.assertEqual(len(response.context["tabs"]), 5)
        self.assertContains(response, "2025-09-30")
        self.assertContains(response, "AAA · 66.7%")
        self.assertNotContains(response, "research_chart.js")
        self.assertIn("no-store", response["Cache-Control"])
        for tab, mode, expected in [
            ("loadings", "raw", "Asset factor matrix"),
            ("loadings", "weighted", "Columns sum"),
            ("covariance", "covariance", "squared percentage points"),
            ("covariance", "correlation", "1.00"),
        ]:
            response = self.client.get(url, {"model": "ff5", "days": "126", "view": tab, "mode": mode})
            self.assertNotContains(response, "Choose a risk model")
            self.assertContains(response, expected)
            self.assertContains(response, "Mkt−RF")
        self.client.force_login(self.other)
        response = self.client.get(url, {"model": "ff5", "days": "126"})
        self.assertContains(response, "Calibration unavailable")
        self.assertNotContains(response, "AAA")

    def risk_step(self, view, model="ff5", days=126, **kwargs):
        choices = {"loadings": {"mode": "raw"}, "var": {"confidence": 95},
                   "covariance": {"mode": "scree" if model == "pca" else "covariance"}}
        return self.client.get("/equity/risk/", dict(view=view, model=model, days=days, **kwargs)
                               | choices.get(view, {}))

    def test_defaults_without_shortcuts(self):
        self.client.force_login(self.user)
        url = "/equity/risk/"
        self.assertNotContains(self.client.get(url), "Next ·")
        page = self.client.get(url, {"model": "pca"})
        self.assertEqual((page.context["days"], page.context["target"]), ("252", "90"))
        params = dict(model="pca", days=126)
        self.assertContains(self.client.get(url, params), "Next · Risk Exposures")
        self.assertRedirects(self.risk_step("stress", model="pca"), url, fetch_redirect_response=False)
        for view, mode in [("loadings", "raw"), ("covariance", "scree")]:
            page = self.client.get(url, params | {"view": view})
            self.assertEqual(page.context["mode"], mode)
            self.assertNotIn("simulation", page.context)
        self.risk_step("overview")
        self.risk_step("loadings")
        page = self.client.get(url, dict(view="covariance", model="ff5", days=126))
        self.assertEqual(page.context["mode"], "covariance")
        page = self.client.get(url, dict(view="var", model="ff5", days=126))
        self.assertEqual(page.context["confidence"], "95")
        self.assertNotIn("simulation", page.context)
        self.assertRedirects(self.risk_step("stress"), url, fetch_redirect_response=False)
        self.risk_step("var")
        self.assertNotContains(self.risk_step("stress"), 'value="-3"')
        self.assertRedirects(self.risk_step("stress", model="capm"), url, fetch_redirect_response=False)

    def start_risk(self):
        for view in ("overview", "loadings", "covariance"):
            self.risk_step(view)

    def test_pca_workflow_without_external_factors(self):
        FactorReturn.objects.all().delete()
        Security.objects.filter(ticker="TLT").update(ticker="LTC", asset_type="cryptocurrency")
        self.client.force_login(self.user)
        url = "/equity/risk/"
        params = dict(model="pca", days=126, target=95)
        for view, expected in [("overview", "Asset variance captured"), ("loadings", "Principal component exposures"),
                               ("covariance", "Asset variance by component"), ("var", "historical component move"),
                               ("stress", "data-sigma")]:
            response = self.risk_step(view, **params)
            self.assertContains(response, expected)
            self.assertContains(response, "target=95")
            self.assertEqual(response.context["coverage"], "100.0%")
            self.assertEqual(response.context["observations"], 126)
            self.assertEqual(response.context["headers"][0][0], "PC1")
        self.assertContains(response, "data-sigma", count=1)
        self.assertContains(response, "LTC")
        params.update(view="covariance")
        self.assertContains(self.client.get(url, params | {"mode": "cumulative"}), "Cumulative asset variance")
        self.assertContains(self.client.get(url, params | {"mode": "correlation"}), "Asset correlations")
        self.assertEqual(self.client.get(url, params | {"target": 0}).status_code, 404)
        SecurityPrice.objects.filter(security__ticker="LTC").delete()
        self.assertContains(self.client.get(url, params), "Incomplete adjusted prices")

    def test_capm_views(self):
        self.client.force_login(self.user)
        for view in ("overview", "loadings", "covariance", "var", "stress"):
            response = self.risk_step(view, model="capm")
            self.assertContains(response, "model=capm")
            self.assertEqual(list(response.context["model"]["loadings"]), ["market_excess"])
            self.assertEqual(response.context["coverage"], "75.0%")
        self.assertContains(response, 'type="range"', count=1)

    def test_ff6(self):
        self.client.force_login(self.user)
        url = "/equity/risk/"
        params = dict(days=126, model="ff6")
        self.assertContains(self.client.get(url, params), "requires daily momentum")
        self.assertEqual(self.client.get(url, {"model": "bad"}).status_code, 404)
        factors = list(FactorReturn.objects.all())
        rng = np.random.default_rng(5)
        for row in factors:
            row.momentum = rng.normal(0, .01)
        FactorReturn.objects.bulk_update(factors, ["momentum"])
        for view in ("overview", "loadings", "covariance", "var", "stress"):
            response = self.risk_step(view, **params)
            self.assertIn("momentum", response.context["model"]["loadings"])
            self.assertContains(response, "model=ff6")
        self.assertContains(response, 'type="range"', count=6)

    def test_ff6_japan(self):
        self.client.force_login(self.user)
        Security.objects.filter(ticker="TLT").update(ticker="JPY")
        params = dict(model="ff6_japan", days=126)
        rng = np.random.default_rng(22)
        for row in FactorReturn.objects.all():
            row.momentum, row.jp_market_excess = rng.normal(0, .01, 2)
            row.save()
        self.assertEqual(calibrate_portfolio(self.user, 126, ff6=True)["coverage"], .75)
        for view in ("overview", "loadings", "covariance", "var", "stress"):
            response = self.risk_step(view, **params)
            self.assertContains(response, "model=ff6_japan")
            self.assertIn("jp_market_excess", response.context["model"]["loadings"])
            self.assertEqual(response.context["coverage"], "100.0%")
        self.assertContains(response, 'type="range"', count=7)
        FactorReturn.objects.update(jp_market_excess=None)
        self.assertContains(self.client.get("/equity/risk/", params), "Japan market history unavailable")

    def test_industries(self):
        self.client.force_login(self.user)
        params = dict(model="ff6_industries", days=126)
        rng = np.random.default_rng(17)
        for row in FactorReturn.objects.all():
            row.momentum, row.manufacturing, row.business_equipment, row.energy = rng.normal(0, .01, 4)
            row.save()
        for view in ("overview", "loadings", "covariance", "var", "stress"):
            response = self.risk_step(view, **params)
            self.assertEqual(len(response.context["model"]["loadings"]), 9)
            self.assertContains(response, "model=ff6_industries")
        self.assertContains(response, 'type="range"', count=9)
        FactorReturn.objects.update(energy=None)
        self.assertContains(self.client.get("/equity/risk/", params), "Missing daily industry returns")
        self.assertEqual(len(calibrate_portfolio(self.user, 126, ff6=True)["factor_order"]), 6)

    def test_ff6_rates(self):
        self.client.force_login(self.user)
        rng = np.random.default_rng(42)
        for row in FactorReturn.objects.all():
            row.momentum, row.short_rate, row.curve_level, row.curve_slope, row.curve_curvature = rng.normal(0, .001, 5)
            row.save()
        FactorReturn.objects.filter(pk=FactorReturn.objects.earliest("session_date").pk).update(short_rate=None)
        data = calibrate_portfolio(self.user, 126, rates=True)
        self.assertEqual((data["coverage"], data["observations"]), (1, 125))
        self.assertEqual(len(data["factor_covariance"]), 10)
        for view in ("overview", "loadings", "covariance", "var", "stress"):
            response = self.risk_step(view, model="ff6_rates")
            self.assertContains(response, "model=ff6_rates")
            self.assertContains(response, "125 of 126 sessions")
        self.assertContains(response, "data-bps", count=4)
        FactorReturn.objects.update(short_rate=None)
        with self.assertRaisesRegex(ValueError, "Treasury"):
            calibrate_portfolio(self.user, 126, rates=True)
        self.assertEqual(calibrate_portfolio(self.user, 126, ff6=True)["coverage"], .75)

    def test_ff6_cash(self):
        from portfolio.risk_engine import simulate_var
        self.client.force_login(self.user)
        rng = np.random.default_rng(7)
        for row in FactorReturn.objects.all():
            row.momentum = rng.normal(0, .01)
            row.save(update_fields=["momentum"])
        cash = Security.objects.create(provider="plaid", provider_security_id="usd", ticker="CUR:USD", asset_type="cash")
        for i, account in enumerate(self.accounts[:2]):
            v = AccountValuation.objects.get(account=account)
            v.net_equity, v.cash_value = 150, 50
            v.save()
            if not i:
                HoldingSnapshot.objects.create(valuation=v, security=cash, quantity=50, unit_price=1, market_value=50)
        base = calibrate_portfolio(self.user, 126, ff6=True)
        result = calibrate_portfolio(self.user, 126, ff6=True, include_cash=True)
        self.assertEqual((result["cash_value"], result["coverage"], result["equity_coverage"]), (100, .8, .6))
        self.assertEqual([p["ticker"] for p in result["excluded"]], ["TLT"])
        self.assertAlmostEqual(base["portfolio"]["r_squared"], result["portfolio"]["r_squared"])
        self.assertAlmostEqual(simulate_var(base, 95, 1)["loss"], simulate_var(result, 95, 1)["loss"])
        self.assertEqual(result["asset_covariance"][-1], [0, 0, 0])
        for view in ("overview", "loadings", "covariance", "var", "stress"):
            response = self.risk_step(view, model="ff6_cash")
            self.assertContains(response, "model=ff6_cash")
            self.assertContains(response, "80.0%")

    def test_simulation(self):
        from portfolio.risk_engine import simulate_var
        data = dict(modeled_value=1000, fitted_daily=[-.02], residual_daily=[-.01])
        for confidence in (95, 99):
            result = simulate_var(data, confidence, 1)
            self.assertAlmostEqual(result["loss"], 30)
            self.assertAlmostEqual(result["shortfall"], 30)
        with self.assertRaises(ValueError):
            simulate_var(data, 90, 1)

    def test_var_tab(self):
        self.client.force_login(self.user)
        self.start_risk()
        params = dict(model="ff5", days=126, view="var", confidence=99, run=2)
        response = self.client.get("/equity/risk/", params)
        self.assertContains(response, "Expected shortfall")
        self.assertContains(response, "One-day VaR · 99%")
        result = response.context["simulation"]
        self.assertGreaterEqual(result["shortfall"], result["loss"])
        self.assertEqual(result, self.client.get("/equity/risk/", params).context["simulation"])
        for bad in (dict(confidence=90), dict(run=-1)):
            self.assertEqual(self.client.get("/equity/risk/", params | bad).status_code, 404)

    def test_stress_view(self):
        self.client.force_login(self.user)
        self.start_risk()
        self.risk_step("var")
        params = dict(model="ff5", days=126, view="stress")
        response = self.client.get("/equity/risk/", params)
        self.assertContains(response, 'type="range"', count=5)
        self.assertContains(response, "equity_stress.js")
        positions = response.context["stress_positions"]
        self.assertEqual([p["ticker"] for p in positions], ["AAA", "CWS"])
        self.assertEqual(sum(p["value"] for p in positions), 300)
        model = calibrate_portfolio(self.user, 126)["portfolio"]
        for i, key in enumerate(FACTORS):
            impact = sum(p["value"] * p["beta"][i] for p in positions)
            self.assertAlmostEqual(impact, 300 * model["loadings"][key])
        self.client.force_login(self.other)
        self.assertRedirects(self.client.get("/equity/risk/", params), "/equity/risk/")

    def test_var_budget_boundaries(self):
        from portfolio.risk_engine import var_budget
        data = dict(portfolio_value=1000, modeled_value=1000, fitted_daily=[0],
                    residual_daily=[0], excluded=[])
        self.assertIsNone(var_budget(data, None))
        for loss, expected in [(0, "Within"), (.009, "Warning"), (.01, "Critical")]:
            data["fitted_daily"] = [-loss]
            self.assertEqual(var_budget(data, 1)["status"], expected)

    def test_budget_owner_and_confidence(self):
        from portfolio.models import RiskSettings
        self.client.force_login(self.user)
        RiskSettings.objects.create(owner=self.other, var_limit=1)
        self.start_risk()
        url = "/equity/risk/?model=ff5&days=126&view=var&confidence=95"
        self.assertContains(self.client.get(url), "No limit set")
        RiskSettings.objects.create(owner=self.user, var_limit=10)
        result = self.client.get(url).context["budget"]
        self.assertEqual(result["budget"], 40)
        self.assertEqual(result["status"], "Partial")
        self.assertEqual(result, self.client.get(url + "&confidence=99&run=4").context["budget"])

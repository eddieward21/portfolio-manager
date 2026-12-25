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
from portfolio.risk_engine import FACTORS, calibrate_portfolio, fit_factors


class RegressionTests(SimpleTestCase):
    def setUp(self):
        self.data = np.random.default_rng(18).normal(0, .01, (126, 6))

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
        self.assertContains(self.client.get(url), "Insufficient factor history")
        self.assertEqual(self.client.get(url, {"days": "0"}).status_code, 404)
        response = self.client.get(url, {"days": "126"})
        self.assertContains(response, "75.0%")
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
            response = self.client.get(url, {"days": "126", "view": tab, "mode": mode})
            self.assertContains(response, expected)
            self.assertContains(response, "Mkt−RF")
        self.client.force_login(self.other)
        response = self.client.get(url, {"days": "126"})
        self.assertContains(response, "Calibration unavailable")
        self.assertNotContains(response, "AAA")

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
        params = dict(days=126, view="var", confidence=99, run=2)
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
        params = dict(days=126, view="stress")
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
        self.assertNotContains(self.client.get("/equity/risk/", params), "stress-positions")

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
        url = "/equity/risk/?days=126&view=var"
        self.assertContains(self.client.get(url), "No limit set")
        RiskSettings.objects.create(owner=self.user, var_limit=10)
        result = self.client.get(url).context["budget"]
        self.assertEqual(result["budget"], 40)
        self.assertEqual(result["status"], "Partial")
        self.assertEqual(result, self.client.get(url + "&confidence=99&run=4").context["budget"])

from datetime import timedelta
from io import BytesIO, StringIO
from unittest.mock import patch
from zipfile import ZipFile

import pandas as pd
from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import TestCase
from django.utils import timezone

from portfolio.integrations.fama_french import fetch_factors, fetch_industries, fetch_momentum
from portfolio.integrations.yahoo_finance import fetch_risk_prices
from portfolio.models import (
    AccountValuation, BrokerageAccount, BrokerConnection, FactorReturn,
    HoldingSnapshot, Security, SecurityPrice,
)

CMD = "portfolio.management.commands.sync_risk_data"


class RiskHistoryTests(TestCase):
    def setUp(self):
        self.end = timezone.now().date() - timedelta(days=4)
        self.start = self.end - timedelta(days=1)

    @patch("portfolio.integrations.fama_french.requests.get")
    def test_factor_units_and_missing_values(self, get):
        for market in ("1.25", "-99.99", "NaN"):
            data = BytesIO()
            with ZipFile(data, "w") as archive:
                archive.writestr("daily.csv", "Metadata\n,Mkt-RF,SMB,HML,RMW,CMA,RF\n"
                                 f"{self.start:%Y%m%d},{market},-1,0,0,0,0.01\n")
            get.return_value.content = data.getvalue()
            if market == "1.25":
                row = fetch_factors(self.start, self.end)[self.start]
                self.assertEqual(row, (0.0125, -0.01, 0, 0, 0, 0.0001))
            else:
                with self.assertRaises(ValueError):
                    fetch_factors(self.start, self.end)

    @patch("portfolio.integrations.fama_french.requests.get")
    def test_daily_momentum(self, get):
        data = BytesIO()
        with ZipFile(data, "w") as archive:
            archive.writestr("daily.csv", f"Metadata\n, Mom  \n{self.start:%Y%m%d},-1.25\n")
        get.return_value.content = data.getvalue()
        self.assertEqual(fetch_momentum(self.start, self.end)[self.start], (-0.0125,))

    @patch("portfolio.integrations.yahoo_finance.yf.Ticker")
    def test_prices(self, factory):
        ticker = factory.return_value
        ticker.history_metadata = {"currency": "USD"}
        frame = pd.DataFrame({"Close": [100], "Adj Close": [93]}, index=[pd.Timestamp(self.start)])
        ticker.history.return_value = frame
        self.assertEqual(fetch_risk_prices("ABC", self.start, self.end)[self.start], (100, 93))
        frame["Adj Close"] = 0
        with self.assertRaises(ValueError):
            fetch_risk_prices("ABC", self.start, self.end)

    @patch("portfolio.integrations.fama_french.requests.get")
    def test_industry_order(self, get):
        data = BytesIO()
        with ZipFile(data, "w") as archive:
            archive.writestr("daily.csv", " Average Value Weighted Returns -- Daily\n"
                ",NoDur,Durbl,Manuf,Enrgy,Chems,BusEq,Telcm,Utils,Shops,Hlth,Money,Other\n"
                f"{self.start:%Y%m%d},0,0,1,2,0,3,0,0,0,0,0,0\n")
        get.return_value.content = data.getvalue()
        self.assertEqual(fetch_industries(self.start, self.end)[self.start], (.01, .03, .02))

    @patch(CMD + ".fetch_japan")
    @patch(CMD + ".rate_changes")
    @patch(CMD + ".fetch_industries")
    @patch(CMD + ".fetch_momentum")
    @patch(CMD + ".fetch_factors")
    @patch(CMD + ".fetch_risk_prices")
    @patch(CMD + ".caches")
    def test_current_positions_preview_and_refresh(self, caches, prices, factors, momentum, industries, rates, japan):
        japan.return_value = {self.end: -.0085}
        rates.return_value = {self.end: (.001, .002, .003, .004)}
        industries.return_value = {self.end: (.01, .03, .02)}
        momentum.return_value = {self.end: (0.012,)}
        stamp = caches["market_data"].set
        owner = get_user_model().objects.create_user(username="risk")
        conn = BrokerConnection.objects.create(owner=owner, provider="plaid", status="active")
        account = BrokerageAccount.objects.create(connection=conn, name="Demo")
        for day, ticker in [(self.start, "OLD"), (self.end, "BRK.A")]:
            v = AccountValuation.objects.create(account=account, valuation_date=day,
                observed_at=timezone.now(), net_equity=100)
            sec = Security.objects.create(provider="plaid", provider_security_id=ticker,
                ticker=ticker, asset_type="equity")
            HoldingSnapshot.objects.create(valuation=v, security=sec, quantity=1, market_value=100)
        factors.return_value = {d: (0.01,) * 6 for d in (self.start, self.end)}
        prices.return_value = {d: (100, 90) for d in factors.return_value}
        call_command("sync_risk_data", dry_run=True, stdout=StringIO())
        stamp.assert_not_called()
        self.assertEqual(prices.call_count, 1)
        self.assertEqual(prices.call_args.args[0], "BRK-A")
        self.assertFalse(FactorReturn.objects.exists() or SecurityPrice.objects.exists())
        for adjusted in (90, 95):
            prices.return_value[self.end] = (100, adjusted)
            call_command("sync_risk_data", stdout=StringIO())
        self.assertEqual(SecurityPrice.objects.count(), 2)
        self.assertEqual(FactorReturn.objects.count(), 2)
        self.assertEqual(SecurityPrice.objects.get(session_date=self.end).adjusted_close, 95)
        self.assertEqual(FactorReturn.objects.get(pk=self.end).momentum, 0.012)
        self.assertEqual(FactorReturn.objects.get(pk=self.end).business_equipment, .03)
        self.assertEqual(FactorReturn.objects.get(pk=self.end).curve_slope, .003)
        self.assertEqual(FactorReturn.objects.get(pk=self.end).jp_market_excess, -.0085)
        self.assertEqual(stamp.call_count, 2)
        sec.asset_type, sec.ticker = "cryptocurrency", "LTC"
        sec.save()
        call_command("sync_risk_data", dry_run=True, stdout=StringIO())
        self.assertEqual(prices.call_args.args[0], "LTC-USD")
        stamp.reset_mock()
        momentum.side_effect = TimeoutError()
        with self.assertRaises(CommandError):
            call_command("sync_risk_data", stdout=StringIO(), stderr=StringIO())
        stamp.assert_not_called()
        momentum.side_effect = None
        prices.side_effect = TimeoutError()
        with self.assertRaises(CommandError):
            call_command("sync_risk_data", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(SecurityPrice.objects.count(), 2)
        stamp.assert_not_called()

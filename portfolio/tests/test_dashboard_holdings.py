from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from portfolio.models import AccountValuation, BrokerageAccount, BrokerConnection, HoldingSnapshot, Security


class DashboardHoldingsTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="holder")
        self.client.force_login(self.owner)
        self.account = self.make_account(self.owner, "Brokerage")
        self.latest = self.valuation(self.account)

    def make_account(self, owner, name):
        connection = BrokerConnection.objects.create(
            owner=owner, provider="plaid", provider_connection_id=name, institution_name=name,
        )
        return BrokerageAccount.objects.create(connection=connection, name=name, provider_account_id=name)

    def valuation(self, account, day=2):
        return AccountValuation.objects.create(
            account=account, observed_at=timezone.now(), net_equity=100,
            valuation_date=date(2026, 1, day),
        )

    def add(self, ticker, amount, sector="", asset="equity", currency="USD", valuation=None):
        security, _ = Security.objects.get_or_create(
            provider="plaid", provider_security_id=ticker,
            defaults=dict(name=ticker, ticker=ticker, asset_type=asset, currency=currency, sector=sector),
        )
        HoldingSnapshot.objects.create(
            valuation=valuation or self.latest, security=security, quantity=1, market_value=amount,
        )

    def test_allocation_excludes_funds_and_preserves_account_rows(self):
        self.add("AAA", 40, "Finance")
        self.add("AAA", 20, "Finance", valuation=self.valuation(self.make_account(self.owner, "IRA")))
        self.add("BBB", 20)
        self.add("FUND", 20, asset="etf")
        response = self.client.get(reverse("dashboard"))
        group, = response.context["holding_groups"]
        self.assertEqual(group["total"], 100)
        self.assertEqual(group["equity"], 80)
        self.assertEqual([r["weight"] for r in group["rows"]], [40, 20, 20, 20])
        self.assertEqual([(s["name"], s["weight"]) for s in group["sectors"]],
                         [("Finance", 75), ("Unclassified", 25)])
        self.assertContains(response, "stroke-dashoffset=", count=2)
        self.assertContains(response, "<strong>AAA</strong>", count=2)

    def test_latest_active_accounts_for_owner_only(self):
        other = get_user_model().objects.create_user(username="other")
        disabled = self.make_account(self.owner, "Disabled")
        disabled.is_active = False
        disabled.save()
        self.add("PRIVATE", 10, valuation=self.valuation(self.make_account(other, "Private")))
        self.add("INACTIVE", 20, valuation=self.valuation(disabled))
        self.add("OLD", 30, valuation=self.valuation(self.account, 1))
        self.add("CURRENT", 40)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["holding_count"], 1)
        self.assertContains(response, "CURRENT")
        for ticker in ("PRIVATE", "INACTIVE", "OLD"):
            self.assertNotContains(response, ticker)

    def test_separate_currency_totals_and_zero_value(self):
        self.add("ONE", 150, currency="CAD")
        self.add("TWO", 0)
        cad, usd = self.client.get(reverse("dashboard")).context["holding_groups"]
        self.assertEqual(cad["rows"][0]["weight"], Decimal(100))
        self.assertTrue(cad["chartable"])
        self.assertFalse(usd["chartable"])
        self.assertIsNone(usd["rows"][0]["weight"])

    def test_empty_snapshot(self):
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "No holdings in the latest snapshot.")
        self.assertContains(response, "No equity holdings in the latest snapshot.")

    def test_account_filter_scopes_equity_sectors_holdings_and_trades(self):
        ira = self.make_account(self.owner, "IRA")
        self.add("AAA", 40, "Finance")
        self.add("BBB", 80, "Energy", valuation=self.valuation(ira))
        for account in (self.account, ira):
            account.transactions.create(kind="buy", trade_date=date(2026, 1, 2), provider_transaction_id="1")

        response = self.client.get(reverse("dashboard"), {"account": ira.pk})
        self.assertContains(response, f'value="{ira.pk}" selected')
        self.assertContains(response, "BBB")
        self.assertNotContains(response, "AAA")
        self.assertEqual(response.context["equity_by_currency"], {"USD": 100})
        group, = response.context["equity_groups"]
        self.assertEqual(group["total"], 80)
        self.assertEqual([s["name"] for s in group["sectors"]], ["Energy"])
        self.assertEqual([t.account_id for t in response.context["recent_trades"]], [ira.pk])

    def test_all_accounts_restores_combined_portfolio(self):
        self.valuation(self.make_account(self.owner, "IRA"))
        response = self.client.get(reverse("dashboard"), {"account": ""})
        self.assertEqual(response.context["equity_by_currency"], {"USD": 200})

    def test_metric_refresh_scopes_snapshots_and_skips_unchanged_data(self):
        url = reverse("dashboard")
        self.valuation(self.make_account(self.owner, "IRA"))
        params = {"refresh": "metrics", "account": self.account.pk}
        response = self.client.get(url, params)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(Decimal(response.json()["points"][0]["equity"]["USD"]), 100)
        self.assertFalse(response.json()["points"][0]["estimated"])
        headers = {"If-None-Match": response["ETag"]}
        self.assertEqual(self.client.get(url, params, headers=headers).status_code, 304)
        earlier = self.valuation(self.account, day=1)
        earlier.status = AccountValuation.Status.ESTIMATED
        earlier.save(update_fields=["status"])
        points = self.client.get(url, params, headers=headers).json()["points"]
        self.assertEqual([point["estimated"] for point in points], [True, False])
        self.client.force_login(get_user_model().objects.create_user(username="unrelated"))
        self.assertEqual(self.client.get(url, params).status_code, 404)

    def test_rejects_unavailable_accounts(self):
        other = get_user_model().objects.create_user(username="other")
        private = self.make_account(other, "Private")
        self.account.is_active = False
        self.account.save()
        for account in (private.pk, self.account.pk, "invalid"):
            with self.subTest(account=account):
                self.assertEqual(self.client.get(reverse("dashboard"), {"account": account}).status_code, 404)

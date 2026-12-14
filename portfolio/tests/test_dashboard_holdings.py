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

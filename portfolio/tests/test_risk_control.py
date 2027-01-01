from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from portfolio.models import RiskSettings


class RiskControlTests(TestCase):
    url = reverse("risk_control")

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="owner")
        self.client.force_login(self.user)

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.post(self.url, {"var_limit": "2"}).status_code, 302)
        self.assertFalse(RiskSettings.objects.exists())

    def test_dropdown_and_blank_defaults(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'popovertarget="account-menu"')
        self.assertContains(response, 'popover="auto"')
        self.assertContains(self.client.get(reverse("account_settings")), f'href="{self.url}"')
        self.assertContains(response, f'action="{reverse("account_logout")}"')
        self.assertContains(response, 'type="number"', count=5)
        self.assertFalse(RiskSettings.objects.exists())

    def test_signed_ratio_limits_and_zero_can_be_saved_and_cleared(self):
        self.client.post(self.url, {"sharpe_minimum": "0", "beta_maximum": "-0.25"})
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, 'data-limit="0.00" data-kind="minimum"')
        self.assertContains(page, 'data-limit="-0.25" data-kind="maximum"')
        self.client.post(self.url, {"sharpe_minimum": "", "beta_maximum": ""})
        self.assertNotContains(self.client.get(reverse("dashboard")), "data-limit=")

    def test_save_update_clear_and_isolate_by_user(self):
        other = get_user_model().objects.create_user(username="other")
        RiskSettings.objects.create(owner=other, var_limit=5)
        data = {"owner": other.pk, "var_limit": "1.25", "volatility_limit": "20", "drawdown_limit": "10"}
        response = self.client.post(self.url, data, follow=True)
        self.assertContains(response, "Risk limits saved.")
        self.assertContains(response, 'value="1.25"')
        limits = RiskSettings.objects.get(owner=self.user)
        self.assertEqual((limits.var_limit, limits.volatility_limit, limits.drawdown_limit), (Decimal("1.25"), 20, 10))
        self.client.post(self.url, {"var_limit": "", "drawdown_limit": "100"})
        limits.refresh_from_db()
        self.assertIsNone(limits.var_limit)
        self.assertEqual(limits.drawdown_limit, 100)
        self.assertEqual(RiskSettings.objects.get(owner=other).var_limit, 5)

    def test_dashboard_uses_only_enabled_limits_for_current_user(self):
        other = get_user_model().objects.create_user(username="other")
        RiskSettings.objects.create(owner=other, volatility_limit=45)
        self.assertNotContains(self.client.get(reverse("dashboard")), "data-limit=")
        self.client.post(self.url, {"drawdown_limit": "5.25", "volatility_limit": "20"})
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, 'data-limit="5.25"')
        self.assertContains(page, 'data-limit="20.00"')
        self.client.post(self.url, {"drawdown_limit": "5.25", "volatility_limit": ""})
        self.assertContains(self.client.get(reverse("dashboard")), "data-limit=", count=1)

    def test_invalid_limits_preserve_saved_values(self):
        limits = RiskSettings.objects.create(owner=self.user, var_limit=2)
        data = {"var_limit": "0", "volatility_limit": "-1", "drawdown_limit": "100.01"}
        response = self.client.post(self.url, data)
        self.assertEqual(set(response.context["form"].errors), set(data))
        limits.refresh_from_db()
        self.assertEqual(limits.var_limit, 2)

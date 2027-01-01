from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from portfolio.integrations.bond_snapshots import LIVE_KEY
from portfolio.models import BrokerConnection
from portfolio.telemetry import report


@override_settings(CACHES={name: {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                                 "LOCATION": "test-monitor-" + name} for name in ("default", "market_data")})
class MonitoringTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="operator", is_staff=True)
        self.client.force_login(self.user)
        self.cache = caches["market_data"]
        self.cache.clear()
        self.url = reverse("monitoring")

    def test_staff_and_owner_scope(self):
        other = get_user_model().objects.create_user(username="other")
        for user in (self.user, other):
            BrokerConnection.objects.create(owner=user, provider="plaid", provider_connection_id=user.username,
                                            institution_name=user.username + " broker")
        page = self.client.get(self.url)
        self.assertContains(page, "operator broker")
        self.assertNotContains(page, "other broker")
        self.assertContains(self.client.get(reverse("account_settings")), 'id="monitor-link"')
        self.assertContains(page, "SPX index")
        self.assertNotContains(page, "Telemetry")
        self.assertIn("no-store", page["Cache-Control"])
        self.client.force_login(other)
        for params in ({}, {"refresh": 1}, {"badge": 1}):
            self.assertEqual(self.client.get(self.url, params).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_worker_and_data_independent(self):
        now = timezone.now()
        report("bonds", success=True)
        self.cache.set(LIVE_KEY, {"status": "disconnected", "offline_since": now.timestamp() - 301})
        with patch("portfolio.telemetry.time", return_value=now.timestamp() - 121):
            report("paper")
        report("history", "Idle")
        page = self.client.get(self.url, {"refresh": 1})
        self.assertContains(page, "Check sign-in")
        self.assertContains(page, "Running")
        self.assertContains(page, "Unresponsive")
        self.assertContains(page, "Idle")
        self.assertNotContains(page, "<html")
        self.assertEqual(page.context["issues"], self.client.get(self.url, {"badge": 1}).json()["issues"])

    def test_failure_is_sanitized_and_recovers(self):
        report("sync_sp500", error=ValueError("private token"))
        page = self.client.get(self.url)
        self.assertContains(page, "ValueError")
        self.assertNotContains(page, "private token")
        self.assertContains(page, "Retry pending")
        report("sync_sp500", success=True)
        self.assertNotContains(self.client.get(self.url), "Retry pending")

    def test_cache_failure_does_not_stop_worker(self):
        with patch.object(self.cache, "set", side_effect=OSError):
            report("portfolio")
            self.assertContains(self.client.get(self.url), "Telemetry")

    @patch("portfolio.monitoring.session_open", return_value=True)
    def test_feed_staleness_and_partial_recovery(self, opened):
        from portfolio.integrations.ibkr_market_overview import LIVE

        now = timezone.now()
        self.cache.set(LIVE, {"SPX": {"status": "live", "received": now.timestamp() - 91}})
        rows = [{"status": "live", "quote_at": now.isoformat(), "bid": 100},
                {"status": "stale", "quote_at": (now - timedelta(minutes=2)).isoformat(), "bid": 99}]
        self.cache.set(LIVE_KEY, {"status": "live", "securities": rows})
        page = self.client.get(self.url)
        feeds = {row[0]: row[1] for row in page.context["groups"]["Market data"]}
        self.assertEqual(feeds["SPX index"], "Stale")
        self.assertEqual(feeds["Bond prices"], "Partial")
        self.assertEqual(feeds["Equity bars"], "No requests")
        self.cache.set(LIVE, {"SPX": {"status": "live", "received": now.timestamp()}})
        self.assertContains(self.client.get(self.url), "1/1 fresh · 90s")

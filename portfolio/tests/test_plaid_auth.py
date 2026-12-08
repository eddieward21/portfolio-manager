from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from portfolio.models import BrokerConnection


TEST_TOKEN_KEY = Fernet.generate_key().decode()
PLAID_POST = "portfolio.integrations.plaid.requests.post"


@override_settings(
    PLAID_CLIENT_ID="test-client-id",
    PLAID_SECRET="test-production-secret",
    PLAID_TOKEN_KEY=TEST_TOKEN_KEY,
)
class PlaidAuthenticationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="investor")
        self.link_url = reverse("plaid_link_token")
        self.exchange_url = reverse("plaid_exchange")

    @patch(PLAID_POST)
    def test_anonymous_requests_do_not_contact_plaid(self, plaid_post):
        for url in (self.link_url, self.exchange_url):
            with self.subTest(url=url):
                response = self.client.post(url)
                self.assertEqual(response.status_code, 302)
                self.assertTrue(
                    response.url.startswith(f"{reverse('account_login')}?")
                )

        plaid_post.assert_not_called()

    @patch(PLAID_POST)
    def test_link_token_uses_production_host_and_investments(self, plaid_post):
        self.client.force_login(self.user)
        plaid_post.return_value = Mock(ok=True)
        plaid_post.return_value.json.return_value = {"link_token": "test-link"}

        response = self.client.post(self.link_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"link_token": "test-link"})
        plaid_post.assert_called_once()
        args, kwargs = plaid_post.call_args
        self.assertEqual(
            args[0], "https://production.plaid.com/link/token/create"
        )
        self.assertEqual(kwargs["headers"]["PLAID-CLIENT-ID"], "test-client-id")
        self.assertEqual(
            kwargs["headers"]["PLAID-SECRET"], "test-production-secret"
        )
        self.assertEqual(kwargs["json"]["products"], ["investments"])
        self.assertEqual(
            kwargs["json"]["user"]["client_user_id"],
            f"django-user-{self.user.pk}",
        )

    @patch(PLAID_POST)
    def test_plaid_400_returns_safe_diagnostic(self, plaid_post):
        self.client.force_login(self.user)
        plaid_post.return_value = Mock(ok=False, status_code=400)
        plaid_post.return_value.json.return_value = {
            "error_code": "INVALID_API_KEYS",
            "request_id": "test-request-id",
        }

        response = self.client.post(self.link_url)

        self.assertEqual(response.status_code, 502)
        error = response.json()["error"]
        self.assertIn("INVALID_API_KEYS", error)
        self.assertIn("test-request-id", error)
        self.assertNotIn("test-production-secret", error)

    @patch("portfolio.views.plaid.fetch_accounts")
    @patch("portfolio.views.plaid.exchange_public_token")
    def test_exchange_encrypts_token_and_preserves_owner(
        self, exchange_public_token, fetch_accounts
    ):
        self.client.force_login(self.user)
        exchange_public_token.return_value = {
            "item_id": "test-item",
            "access_token": "test-access-token",
        }
        fetch_accounts.return_value = {"item": {}, "accounts": []}

        response = self.client.post(
            self.exchange_url,
            {"public_token": "test-public-token"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        exchange_public_token.assert_called_once_with("test-public-token")
        connection = BrokerConnection.objects.get(
            provider=BrokerConnection.Provider.PLAID,
            provider_connection_id="test-item",
        )
        self.assertEqual(connection.owner_id, self.user.pk)
        self.assertNotEqual(connection.encrypted_access_token, "test-access-token")
        self.assertEqual(
            Fernet(TEST_TOKEN_KEY).decrypt(
                connection.encrypted_access_token.encode()
            ),
            b"test-access-token",
        )
        self.assertNotIn(b"test-access-token", response.content)

        other_user = get_user_model().objects.create_user(username="other")
        self.client.force_login(other_user)
        response = self.client.post(
            self.exchange_url,
            {"public_token": "another-public-token"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 409)
        connection.refresh_from_db()
        self.assertEqual(connection.owner_id, self.user.pk)
        fetch_accounts.assert_called_once()
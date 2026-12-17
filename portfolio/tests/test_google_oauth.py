from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.providers.google.views import GoogleOAuth2Adapter
from allauth.socialaccount.providers.oauth2.client import OAuth2Client
from django.contrib.auth import SESSION_KEY
from django.test import Client, TestCase, override_settings
from django.urls import reverse


def fake_google_profile(adapter, request, app, token, **kwargs):
    return adapter.get_provider().sociallogin_from_response(
        request,
        {
            "sub": "google-user-123",
            "email": "investor@example.com",
            "email_verified": True,
            "given_name": "Test",
            "family_name": "Investor",
        },
    )


@override_settings(
    SOCIALACCOUNT_PROVIDERS={
        "google": {
            "APP": {
                "client_id": "test-google-client",
                "secret": "test-google-secret",
            },
            "SCOPE": ["profile", "email"],
        },
    },
    SOCIALACCOUNT_LOGIN_ON_GET=False,
    SOCIALACCOUNT_AUTO_SIGNUP=True,
    ACCOUNT_EMAIL_VERIFICATION="none",
)
class GoogleOAuthTests(TestCase):
    def test_google_confirmation_uses_themed_page_and_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        url = reverse("google_login") + "?next=/dashboard/"
        response = client.get(url)
        self.assertTemplateUsed(response, "socialaccount/login.html")
        for text in ("Sign in with Google", "Continue with Google", "Simulated feed", "Back to sign in"):
            self.assertContains(response, text)
        self.assertNotContains(response, 'type="password"')
        self.assertEqual(client.post(url).status_code, 403)
        result = client.post(url, {"csrfmiddlewaretoken": client.cookies["csrftoken"].value})
        self.assertEqual(urlsplit(result.url).hostname, "accounts.google.com")

    def test_google_connection_is_distinct_from_sign_in(self):
        page = self.client.get(reverse("google_login"), {"process": "connect"})
        self.assertContains(page, "Connect Google")
        self.assertContains(page, reverse("socialaccount_connections"))

    def start_sign_in(self):
        response = self.client.post(reverse("google_login"))

        self.assertEqual(response.status_code, 302)
        destination = urlsplit(response.url)
        self.assertEqual(destination.hostname, "accounts.google.com")
        params = parse_qs(destination.query)
        self.assertEqual(params["client_id"], ["test-google-client"])
        self.assertEqual(
            urlsplit(params["redirect_uri"][0]).path,
            reverse("google_callback"),
        )
        return params["state"][0]

    @patch.object(
        GoogleOAuth2Adapter,
        "complete_login",
        autospec=True,
        side_effect=fake_google_profile,
    )
    @patch.object(OAuth2Client, "get_access_token")
    def test_valid_callback_signs_in_and_opens_dashboard(
        self, token_exchange, complete_login
    ):
        token_exchange.return_value = {"access_token": "test-google-token"}
        state = self.start_sign_in()

        response = self.client.get(
            reverse("google_callback"),
            {"code": "test-code", "state": state},
        )

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False
        )
        token_exchange.assert_called_once()
        complete_login.assert_called_once()

        account = SocialAccount.objects.get(
            provider="google", uid="google-user-123"
        )
        self.assertEqual(
            self.client.session[SESSION_KEY], str(account.user_id)
        )
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    @patch.object(OAuth2Client, "get_access_token")
    def test_wrong_state_does_not_sign_in(self, token_exchange):
        state = self.start_sign_in()

        self.client.get(
            reverse("google_callback"),
            {"code": "test-code", "state": state + "-wrong"},
        )

        token_exchange.assert_not_called()
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertFalse(SocialAccount.objects.exists())

    @patch.object(OAuth2Client, "get_access_token")
    def test_callback_requires_original_session(self, token_exchange):
        state = self.start_sign_in()
        other_browser = Client()

        other_browser.get(
            reverse("google_callback"),
            {"code": "test-code", "state": state},
        )

        token_exchange.assert_not_called()
        self.assertNotIn(SESSION_KEY, other_browser.session)
        self.assertFalse(SocialAccount.objects.exists())

    @patch.object(OAuth2Client, "get_access_token")
    def test_provider_denial_does_not_sign_in(self, token_exchange):
        state = self.start_sign_in()

        self.client.get(
            reverse("google_callback"),
            {"error": "access_denied", "state": state},
        )

        token_exchange.assert_not_called()
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertFalse(SocialAccount.objects.exists())

class SignupTests(TestCase):
    def test_signup_page_and_validation(self):
        page = self.client.get(reverse("account_signup"))
        self.assertTemplateUsed(page, "account/signup.html")
        self.assertContains(page, reverse("google_login"))
        self.assertContains(page, "Simulated feed")
        invalid = self.client.post(reverse("account_signup"), {"email": "new@example.com", "password1": "123"})
        self.assertContains(invalid, 'class="errorlist"')
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_email_signup(self):
        response = self.client.post(reverse("account_signup"), {
            "email": "new@example.com", "password1": "Peach-Bamboo-490!Sky",
        })
        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertIn(SESSION_KEY, self.client.session)

    def test_login_uses_risk_preview_and_preserves_destination(self):
        url = reverse("account_login")
        response = self.client.get(url, {"next": "/equity/"})
        self.assertTemplateUsed(response, "account/auth.html")
        for text in ("Welcome back", "Simulated feed", reverse("account_reset_password"), reverse("google_login")):
            self.assertContains(response, text)
        self.assertContains(response, 'name="next" value="/equity/"')
        self.assertNotContains(response, 'name="password1"')

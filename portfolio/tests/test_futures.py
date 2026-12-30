from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class FuturesTests(TestCase):
    def test_research_page(self):
        url = reverse("futures")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user(username="research"))
        page = self.client.get(url)
        for text in ("Sample data", "Contract chain", "Futures curve", "futures.js", "futures.css"):
            self.assertContains(page, text)
        self.assertEqual(self.client.post(url).status_code, 405)

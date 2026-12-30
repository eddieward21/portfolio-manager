from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class NavigationTests(TestCase):
    def test_fx_access(self):
        url = reverse("fx")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user(username="fx"))
        self.assertContains(self.client.get(url), "<h1>FX</h1>")
        self.assertEqual(self.client.post(url).status_code, 405)

    def test_shared_navigation(self):
        self.client.force_login(get_user_model().objects.create_user(username="nav"))
        for page in ("fx", "options", "futures"):
            with self.subTest(page=page):
                response = self.client.get(reverse(page))
                self.assertContains(response, f'href="{reverse(page)}" aria-current="page"')
                self.assertContains(response, 'href="/bonds/">Fixed Income</a>')
                menu = response.content.decode().split('<details class="derivatives-menu">')[1].split('</details>')[0]
                for name in ("options", "futures"):
                    self.assertIn(f'href="{reverse(name)}"', menu)

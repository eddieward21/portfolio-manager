from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from portfolio.history import DAY, Review, read_events, reconstruct
from portfolio.management.commands.rebuild_history import claim, publish, run_one
from portfolio.models import AccountValuation, BrokerConnection, BrokerageAccount, HistoryJob

START = date(2026, 1, 2)
END = START + 40 * DAY
ACCOUNT = {"name": "Example", "balances": {"current": 120, "iso_currency_code": "USD"}}
DEPOSIT = {"type": "cash", "subtype": "deposit", "date": START.isoformat(),
           "amount": -100, "iso_currency_code": "USD", "investment_transaction_id": "1"}


class HistoryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="owner")
        self.client.force_login(self.user)
        self.link = BrokerConnection.objects.create(
            owner=self.user, provider="plaid", provider_connection_id="item", status="active",
        )
        self.url = reverse("rebuild_history", args=[self.link.pk])
        self.account = BrokerageAccount.objects.create(connection=self.link, provider_account_id="a")
        self.result = ({"a": ACCOUNT}, [], {}, {"a": {START: (100, 100, 100, {})}}, {START: START})

    def test_owner_only(self):
        self.client.force_login(get_user_model().objects.create_user(username="other"))
        self.assertEqual(self.client.post(self.url).status_code, 404)
        self.assertFalse(HistoryJob.objects.exists())

    def test_duplicate_request_preserves_lease(self):
        self.client.post(self.url)
        job = claim()
        self.client.post(self.url)
        self.assertIsNone(claim())
        self.assertEqual(HistoryJob.objects.get().lease, job.lease)

    def test_stale_worker(self):
        self.client.post(self.url)
        job = claim()
        HistoryJob.objects.update(due=timezone.now())
        claim()
        publish(job, self.link, self.result)
        self.assertFalse(AccountValuation.objects.exists())

    def test_repeat_rebuild(self):
        for _ in range(2):
            self.client.post(self.url)
            publish(claim(), self.link, self.result)
        self.assertEqual(AccountValuation.objects.get().status, "estimated")
        self.assertEqual(HistoryJob.objects.get().state, "estimated")

    def test_conflict_rolls_back_entire_batch(self):
        AccountValuation.objects.create(account=self.account, observed_at=timezone.now(),
            valuation_date=START, net_equity=900, status="confirmed")
        self.result[3]["a"] = {START + DAY: (50, 50, 0, {}), START: (100, 100, 100, {})}
        self.result[4][START + DAY] = START + DAY
        self.client.post(self.url)
        with self.assertRaises(Review):
            publish(claim(), self.link, self.result)
        self.assertEqual(AccountValuation.objects.get().net_equity, 900)

    @patch("portfolio.management.commands.rebuild_history.plaid.token_cipher")
    def test_failure_does_not_expose_credentials(self, cipher):
        cipher.side_effect = ValueError("secret")
        self.client.post(self.url)
        run_one()
        job = HistoryJob.objects.get()
        self.assertEqual(job.state, "waiting")
        self.assertNotIn("secret", job.message)

    def test_cancel(self):
        cancel = {"type": "cancel", "investment_transaction_id": "2", "cancel_transaction_id": "1"}
        self.assertFalse(read_events([cancel, DEPOSIT], {}))
        with self.assertRaises(Review):
            read_events([cancel], {})

    def test_split_and_cash(self):
        trade = dict(DEPOSIT, type="buy", subtype="buy", amount=100, quantity=1,
                     security_id="s", investment_transaction_id="2")
        holding = {"security_id": "s", "institution_value": 120, "quantity": 2,
                   "iso_currency_code": "USD"}
        days = {START + i * DAY: START + i * DAY for i in range(40)}
        close = {d: Decimal(100 if d == START else 60) for d in days}
        quotes = {"s": (close, {START + DAY: Decimal(2)}, False)}
        args = (ACCOUNT, [holding], [trade, DEPOSIT], {"s": {"type": "equity"}},
                START, END, quotes, days)
        history = reconstruct(*args)
        self.assertEqual(history[START][:3], (100, 0, 100))
        self.assertEqual(history[START + DAY][0], 120)
        self.assertNotIn(END, history)
        del close[START]
        with self.assertRaises(Review):
            reconstruct(*args)

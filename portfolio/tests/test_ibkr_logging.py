from unittest.mock import Mock, patch

from django.test import SimpleTestCase
from django.utils import timezone

from portfolio.integrations.ibkr_logging import FeedLog, coverage


class FeedLogTests(SimpleTestCase):
    def test_partial_coverage(self):
        quotes = dict.fromkeys(["SPX", "NDX", "RUT", "VIX", "TNX"], "delayed")
        line = coverage("Indices", {**quotes, "DX": "no quote"})
        self.assertIn("5/6 with quotes", line)
        self.assertIn("no quote: DX", line)
        self.assertIn("delayed: NDX, RUT, SPX, TNX, VIX", line)

    def test_saved_and_stale_marks_excluded(self):
        line = coverage("Bonds", {"a": "cached", "b": "stale", "c": "delayed frozen"})
        self.assertIn("1/3 with quotes", line)
        self.assertIn("delayed frozen: 1", line)

    @patch("portfolio.integrations.ibkr_logging.monotonic", side_effect=[0, 2, 60, 62])
    def test_changes_and_heartbeat(self, _clock):
        write = Mock()
        log = FeedLog(write)
        for state in ["pending", "pending", "pending", "live"]:
            log.report(timezone.now(), state)
        self.assertEqual(write.call_count, 3)
        self.assertIn("live", write.call_args.args[0])

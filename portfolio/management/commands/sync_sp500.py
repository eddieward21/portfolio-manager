from datetime import date, timedelta
from decimal import Decimal

import yfinance as yf
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from portfolio.market_calendar import NEW_YORK, market_close
from portfolio.models import BenchmarkClose


SYMBOL = "^SP500TR"


class Command(BaseCommand):
    help = "Save completed S&P 500 Total Return Index daily closes."

    def add_arguments(self, parser):
        parser.add_argument("--session-date", type=date.fromisoformat)

    def handle(self, *args, **options):
        now = timezone.now()
        today = now.astimezone(NEW_YORK).date()
        session_date = options["session_date"]
        if session_date is None:
            history_range = {"period": "max"}
        else:
            close = market_close(session_date)
            if close is None or now < close:
                raise CommandError(f"No completed NYSE session for {session_date}.")
            history_range = {
                "start": session_date.isoformat(),
                "end": (session_date + timedelta(days=1)).isoformat(),
            }

        try:
            history = yf.Ticker(SYMBOL).history(
                **history_range,
                interval="1d",
                auto_adjust=False,
                actions=False,
                raise_errors=True,
            )
        except Exception as exc:
            raise CommandError("Could not fetch S&P 500 benchmark history.") from exc

        if history.empty or "Close" not in history:
            raise CommandError("Yahoo Finance returned no benchmark closes.")

        rows = []
        for timestamp, value in history["Close"].dropna().items():
            session = timestamp.date()
            close = Decimal(str(value))
            # Today's close is accepted only in the explicit post-close mode.
            matches = session < today if session_date is None else session == session_date
            if matches and close.is_finite() and close > 0:
                rows.append(BenchmarkClose(
                    symbol=SYMBOL,
                    session_date=session,
                    close=close,
                ))

        if not rows:
            raise CommandError("No completed benchmark closes were returned.")

        BenchmarkClose.objects.bulk_create(
            rows,
            update_conflicts=True,
            unique_fields=["symbol", "session_date"],
            update_fields=["close"],
        )
        self.stdout.write(f"Saved or refreshed {len(rows)} benchmark closes.")
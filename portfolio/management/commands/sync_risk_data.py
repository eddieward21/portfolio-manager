from collections import defaultdict
from datetime import timedelta

from dateutil.relativedelta import relativedelta
from django.core.cache import caches
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from portfolio.telemetry import report

from portfolio.integrations.fama_french import fetch_factors
from portfolio.integrations.yahoo_finance import fetch_risk_prices
from portfolio.market_calendar import NEW_YORK
from portfolio.models import AccountValuation, FactorReturn, HoldingSnapshot, Security, SecurityPrice

LAST_SYNC = "risk:full-sync:v1"
FACTORS = ["market_excess", "size", "value", "profitability", "investment", "risk_free"]


def latest_holdings():
    latest = AccountValuation.objects.filter(
        account_id=OuterRef("valuation__account_id"),
    ).order_by("-valuation_date").values("pk")[:1]
    return HoldingSnapshot.objects.filter(
        valuation_id=Subquery(latest), valuation__account__is_active=True,
        valuation__account__connection__status="active",
        valuation__account__connection__owner__isnull=False,
    ).exclude(quantity=0)


def held_securities():
    held = latest_holdings()
    return Security.objects.filter(
        pk__in=held.values("security_id"), currency="USD", asset_type__in=["equity", "etf"],
    )


class Command(BaseCommand):
    help = "Refresh four years of FF5 factors and held USD equity/ETF prices"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Fetch and validate without database writes")

    def handle(self, *args, **options):
        end = timezone.localdate(timezone=NEW_YORK) - timedelta(days=1)
        start = end - relativedelta(years=4)
        try:
            factors = fetch_factors(start, end)
        except Exception as exc:
            raise CommandError(f"Factor download failed ({type(exc).__name__})") from exc
        groups = defaultdict(list)
        for security in held_securities():
            ticker = security.ticker.strip().upper()
            groups[{"BRK.A": "BRK-A", "BRK.B": "BRK-B"}.get(ticker, ticker)].append(security)
        self.stdout.write(f"FF5: {len(factors)} days through {max(factors)}")
        if not options["dry_run"]:
            FactorReturn.objects.bulk_create(
                [FactorReturn(session_date=d, **dict(zip(FACTORS, v))) for d, v in factors.items()],
                update_conflicts=True, unique_fields=["session_date"], update_fields=FACTORS, batch_size=500,
            )
        failures = 0
        for symbol, securities in groups.items():
            try:
                if not symbol:
                    raise ValueError("Missing ticker")
                prices = fetch_risk_prices(symbol, start, end)
            except Exception as exc:
                self.stderr.write(f"{symbol or '(missing ticker)'}: skipped ({type(exc).__name__})")
                failures += 1
                continue
            common = sorted(factors.keys() & prices.keys())
            self.stdout.write(f"{symbol}: prices through {max(prices)}, {len(common)} matching dates")
            if len(common) < 2:
                failures += 1
                self.stderr.write(f"{symbol}: insufficient overlap")
                continue
            if options["dry_run"]:
                continue
            with transaction.atomic():
                SecurityPrice.objects.bulk_create(
                    [SecurityPrice(security=s, session_date=d, source_symbol=symbol,
                                   close=v[0], adjusted_close=v[1])
                     for s in securities for d, v in prices.items()],
                    update_conflicts=True, unique_fields=["security", "session_date"],
                    update_fields=["source_symbol", "close", "adjusted_close"], batch_size=500,
                )
        if failures:
            raise CommandError(f"{failures} symbol(s) failed. Successful symbols processed independently.")
        if not options["dry_run"]:
            caches["market_data"].set(LAST_SYNC, timezone.now(), timeout=None)
            report("risk", success=True)

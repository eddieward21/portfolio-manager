from collections import defaultdict
from datetime import timedelta

from dateutil.relativedelta import relativedelta
from django.core.cache import caches
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from portfolio.telemetry import report
from portfolio.integrations.treasury import RATE_FIELDS, rate_changes

from portfolio.integrations.fama_french import INDUSTRIES, fetch_factors, fetch_industries, fetch_japan, fetch_momentum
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
        pk__in=held.values("security_id"), currency="USD", asset_type__in=["equity", "etf", "cryptocurrency"],
    )


class Command(BaseCommand):
    help = "Refresh four years of FF5 factors and held USD asset prices"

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
            if security.asset_type == "cryptocurrency" and ticker and not ticker.endswith("-USD"):
                ticker += "-USD"
            groups[{"BRK.A": "BRK-A", "BRK.B": "BRK-B"}.get(ticker, ticker)].append(security)
        self.stdout.write(f"FF5: {len(factors)} days through {max(factors)}")
        if not options["dry_run"]:
            FactorReturn.objects.bulk_create(
                [FactorReturn(session_date=d, **dict(zip(FACTORS, v))) for d, v in factors.items()],
                update_conflicts=True, unique_fields=["session_date"], update_fields=FACTORS, batch_size=500,
            )
        momentum_failed = False
        try:
            momentum = fetch_momentum(start, end)
            common_days = factors.keys() & momentum.keys()
            if not common_days:
                raise ValueError("No overlapping momentum dates")
            if not options["dry_run"]:
                FactorReturn.objects.bulk_update(
                    [FactorReturn(session_date=d, momentum=momentum[d][0]) for d in common_days],
                    ["momentum"], batch_size=500,
                )
            self.stdout.write(f"Momentum through {max(common_days)}")
        except Exception as exc:
            momentum_failed = True
            self.stderr.write(f"Momentum sync failed ({type(exc).__name__}). Continuing with FF5.")
        japan_failed = False
        try:
            japan = fetch_japan(start, end)
            dates = factors.keys() & japan.keys()
            if not dates:
                raise ValueError("No overlapping Japan dates")
            if not options["dry_run"]:
                rows = [FactorReturn(session_date=d, jp_market_excess=japan[d]) for d in dates]
                FactorReturn.objects.bulk_update(rows, ["jp_market_excess"], batch_size=500)
            self.stdout.write(f"Japan Mkt-RF through {max(dates)}")
        except Exception as exc:
            japan_failed = True
            self.stderr.write(f"Japan sync failed ({type(exc).__name__}). Continuing with US factors.")
        industry_failed = False
        try:
            industries = fetch_industries(start, end)
            dates = factors.keys() & industries.keys()
            if not dates:
                raise ValueError("No matching industry dates")
            if not options["dry_run"]:
                # Store raw returns so revised market data is reflected during calibration.
                rows = [FactorReturn(session_date=d, **dict(zip(INDUSTRIES, industries[d]))) for d in dates]
                FactorReturn.objects.bulk_update(rows, INDUSTRIES, batch_size=500)
            self.stdout.write(f"Industries through {max(dates)}")
        except Exception as exc:
            industry_failed = True
            self.stderr.write(f"Industry sync failed ({type(exc).__name__}). Continuing with prices.")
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
        try:
            changes = rate_changes(factors)
            if not changes:
                raise ValueError("No aligned Treasury observations")
            if not options["dry_run"]:
                rows = [FactorReturn(session_date=d, **dict(zip(RATE_FIELDS, v))) for d, v in changes.items()]
                FactorReturn.objects.bulk_update(rows, RATE_FIELDS, batch_size=500)
            self.stdout.write(f"Treasury changes through {max(changes)}")
        except Exception as exc:
            raise CommandError(f"Treasury sync failed ({type(exc).__name__})") from exc
        if japan_failed:
            raise CommandError("Japan market returns unavailable. Check risk sync output.")
        if industry_failed:
            raise CommandError("Industry returns unavailable. Check risk sync output.")
        if momentum_failed:
            raise CommandError("Momentum unavailable. FF5 and security prices processed.")
        if not options["dry_run"]:
            caches["market_data"].set(LAST_SYNC, timezone.now(), timeout=None)
            report("risk", success=True)

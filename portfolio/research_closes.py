"""Close-only storage for research charts, independent of portfolio risk prices."""
from datetime import datetime, time, timedelta
from logging import getLogger

from dateutil.relativedelta import relativedelta
from django.core.cache import caches
from django.db import connections
from django.utils import timezone
from exchange_calendars import get_calendar

from .integrations import ibkr_equities as feed, yahoo_finance
from .market_calendar import NEW_YORK
from .models import ResearchClose

logger = getLogger(__name__)


def session(now):
    day = now.astimezone(NEW_YORK).date()
    return get_calendar("XNYS").date_to_session(day.isoformat(), direction="previous").date()


def track(symbol, day, cache):
    key = f"research:tracked:{symbol}:{day}"
    if not cache.get(key):
        ResearchClose.objects.get_or_create(ticker=symbol, session_date=day)
        cache.set(key, True, 86400)


def previous_close(symbol, day, cache):
    key = f"research:baseline:{symbol}:{day}"
    baseline = cache.get(key)
    if baseline is None:
        prior = get_calendar("XNYS").previous_session(day.isoformat()).date()
        price = ResearchClose.objects.filter(ticker=symbol, session_date=prior).values_list("close", flat=True).first()
        baseline = {"baseline_date": prior.isoformat(), "previous_close": price} if price else {}
        cache.set(key, baseline, 86400 if price else 120)
    return baseline


def archive_key(symbol, day):
    return f"portfolio:equity:history:v2:{symbol}:{day}"


def reconcile(now):
    # A pending row survives closing the browser, worker restarts and provider failures.
    cache = caches["market_data"]
    for row in ResearchClose.objects.filter(close=None).order_by("session_date"):
        day, symbol = row.session_date, row.ticker
        close = feed.session_close(day)
        if not close or now < close + timedelta(minutes=15):
            continue
        try:
            prices = yahoo_finance.fetch_risk_prices(symbol, day - timedelta(days=10), day)
            if day not in prices:
                logger.warning("Daily close pending for %s on %s", symbol, day)
                continue
            save_prices(symbol, prices)
            ResearchClose.objects.filter(pk=row.pk).update(close=prices[day][0])
            first = datetime.combine(day, time(9, 30), NEW_YORK)
            hours = range(int(first.timestamp()) // 3600, int(close.timestamp()) // 3600 + 1)
            cache.delete_many([archive_key(symbol, day), *(feed.point_key(symbol, h) for h in hours)])
            if (cache.get(feed.stream_key(symbol)) or {}).get("session") == day.isoformat():
                cache.delete(feed.stream_key(symbol))
        except Exception:
            logger.exception("Could not finalize %s on %s", symbol, day)


def close_loop(stop):
    while not stop.is_set():
        try:
            reconcile(timezone.now())
        except Exception:
            logger.exception("Research close reconciliation failed")
        finally:
            connections.close_all()
        stop.wait(300)


def save_prices(symbol, prices):
    ResearchClose.objects.bulk_create(
        [ResearchClose(ticker=symbol, session_date=d, close=p[0]) for d, p in prices.items()],
        ignore_conflicts=True)


def daily_chart(symbol, period, day):
    calendar = get_calendar("XNYS")
    windows = {"1W": timedelta(days=7), "1M": timedelta(days=30),
               **{f"{n}Y": relativedelta(years=n) for n in (1, 3, 5)}}
    if period == "1D":
        start = calendar.previous_session(day.isoformat()).date()
    else:
        start = calendar.date_to_session((day - windows[period]).isoformat(), direction="previous").date()
    query = ResearchClose.objects.filter(ticker=symbol, session_date__range=(start, day),
                                         close__isnull=False).order_by("session_date")
    rows = list(query.values_list("session_date", "close"))
    if period != "1D" and len(rows) < len(calendar.sessions_in_range(start.isoformat(), day.isoformat())):
        try:
            save_prices(symbol, yahoo_finance.fetch_risk_prices(symbol, start, day))
            rows = list(query.values_list("session_date", "close"))
        except Exception:
            logger.warning("Daily backfill unavailable for %s", symbol)
            return None
    if not rows or rows[-1][0] != day:
        return None
    prior = rows[0][1] if len(rows) > 1 else None
    price = rows[-1][1]
    points = rows[-1:] if period == "1D" else rows
    return dict(symbol=symbol, currency="USD", range=period, last_date=day.isoformat(), finalized=True,
                latest=price, previous_close=prior, baseline_date=rows[0][0].isoformat() if prior else None,
                change=price-prior if prior else None, change_percent=price/prior-1 if prior else None,
                first_label=points[0][0].isoformat(), last_label=day.isoformat(),
                points=[dict(time=int(datetime.combine(d, time(12), NEW_YORK).timestamp()*1000), price=v) for d,v in points])

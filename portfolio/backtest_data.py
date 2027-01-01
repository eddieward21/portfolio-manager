"""Completed US equity months. A missing close is never a zero return."""
import logging
import re
from datetime import date, timedelta
from functools import lru_cache

from dateutil.relativedelta import relativedelta
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from exchange_calendars import get_calendar

from .backtest_sources import portfolio_sources
from .integrations.yahoo_finance import fetch_risk_prices
from .market_calendar import NEW_YORK
from .models import ResearchCompany

logger = logging.getLogger(__name__)
MODEL_AND_INDEX = {"VTI", "VXUS", "BND", "GLD", "SPY", "QQQ", "VT", "BIL"}


@lru_cache(maxsize=64)
def month_ends(end, months):
    first = end - relativedelta(months=months)
    last = end + relativedelta(months=1) - timedelta(days=1)
    calendar = get_calendar("XNYS", start=first.isoformat(), end=last.isoformat())
    sessions = calendar.sessions_in_range(calendar.first_session, calendar.last_session)
    closes = {(s.year, s.month): s.date() for s in sessions}
    if len(closes) != months + 1:
        raise ValueError("Incomplete exchange calendar")
    return tuple(closes.values())


def requested_window(request):
    today = timezone.localdate(timezone=NEW_YORK)
    try:
        end = date.fromisoformat(request.GET.get("end", "") + "-01")
        months = int(request.GET["months"])
        if not 1 <= months <= 84 or not date(1990, 1, 1) <= end < today.replace(day=1):
            raise ValueError
        return end, months
    except (ValueError, KeyError):
        return None


@lru_cache(maxsize=64)
def daily_sessions(dates, period, prior):
    """Overlap signal history and risk history instead of adding the two."""
    base = dates[-period - 1]
    first = min(dates[0], base - timedelta(days=400 if prior else 0))
    calendar = get_calendar("XNYS", start=first.isoformat(), end=dates[-1].isoformat())
    sessions = [d.date() for d in calendar.sessions]
    start = min(sessions.index(dates[0]), sessions.index(base) - prior)
    if start < 0:
        raise ValueError("Insufficient calendar history")
    return tuple(sessions[start:])


@login_required
@require_GET
@never_cache
def backtest_start(request):
    window = requested_window(request)
    if not window:
        return JsonResponse({"error": "Choose a completed month from 1990 onward."}, status=400)
    return JsonResponse({"start": month_ends(*window)[0]})


@login_required
@require_GET
@never_cache
def monthly_returns(request):
    ticker = request.GET.get("symbol", "")
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", ticker):
        return JsonResponse({"error": "Unsupported USD symbol."}, status=400)
    if ticker not in MODEL_AND_INDEX and not ResearchCompany.objects.filter(
        owner=request.user, ticker=ticker
    ).exists():
        sources = portfolio_sources(request.user)
        if not any(ticker in item["weights"] for group in sources for item in group):
            return JsonResponse({"error": "Symbol outside your universe."}, status=403)
    window = requested_window(request)
    if not window:
        return JsonResponse({"error": "Choose a completed month from 1990 onward."}, status=400)
    end, months = window

    symbol = {"BRK.A": "BRK-A", "BRK.B": "BRK-B"}.get(ticker, ticker)
    key = f"backtest:monthly:v1:{symbol}:{end}:{months}"
    daily = request.GET.get("daily")
    if daily is not None:
        if daily not in ("0", "252", "optional"):
            return JsonResponse({"error": "Invalid daily history."}, status=400)
        period = request.GET.get("period", str(months))
        if period not in {str(n) for n in range(1, months + 1)}:
            return JsonResponse({"error": "Invalid simulation length."}, status=400)
        key += f":daily:{daily}:{period}"
    data = cache.get(key)
    if data is None:
        try:
            dates = month_ends(end, months)
            required = dates if daily is None else daily_sessions(dates, int(period), 252 if daily == "optional" else int(daily))
            prices = fetch_risk_prices(symbol, required[0], dates[-1])
        except Exception:
            logger.exception("Backtest price load failed for %s", symbol)
            return JsonResponse({"error": f"Could not load {symbol}. Check coverage or retry."}, status=502)
        if daily == "optional":
            # Keep only contiguous prehistory. Never bridge gaps in the test or signal window.
            for i in range(required.index(dates[0]) - 1, -1, -1):
                if required[i] not in prices:
                    required = required[i + 1:]
                    break
        for day in required:
            if day not in prices:
                return JsonResponse({"error": f"{symbol} lacks a close on {day}, including lookback."}, status=422)
        adjusted = [prices[d][1] for d in dates]
        data = {"dates": [d.isoformat() for d in dates],
                "returns": [b / a - 1 for a, b in zip(adjusted, adjusted[1:])]}
        if daily is not None:
            closes = [prices[d][1] for d in required]
            data["sessions"] = [d.isoformat() for d in required]
            data["daily"] = [b / a - 1 for a, b in zip(closes, closes[1:])]
        cache.set(key, data, timeout=3600)
    return JsonResponse(data)

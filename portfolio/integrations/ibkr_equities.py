"""Shared IBKR demand and regular-session five-minute OHLCV snapshots."""

from datetime import time
from math import isfinite
from functools import lru_cache

from portfolio.market_calendar import NEW_YORK, market_close

session_close = lru_cache(maxsize=16)(market_close)
HOUR = 3_600_000
FRESH_SECONDS = 15
LEASE_SECONDS = 20


def demand_key(symbol):
    return f"portfolio:equity:requested:{symbol}"


def stream_key(symbol):
    return f"portfolio:equity:bars:v1:{symbol}"


def regular_hours(now):
    local = now.astimezone(NEW_YORK)
    close = session_close(local.date())
    return close is not None and time(9, 30) <= local.time() and now < close


def point_key(symbol, hour):
    return f"portfolio:equity:points:{symbol}:{hour}"


def append_point(cache, symbol, snapshot):
    # Only rewrite the current hour. Publish the candle cursor after its point.
    stamp = snapshot["as_of"]
    hour = stamp // HOUR
    key = point_key(symbol, hour)
    points = cache.get(key) or []
    points.append((stamp, snapshot["bars"][-1]["close"]))
    cache.set(key, points, 86400)
    snapshot.setdefault("first_hour", hour)
    cache.set(stream_key(symbol), snapshot, 86400)


def read_points(cache, symbol, snapshot, since):
    end = snapshot["as_of"]
    if since >= end:
        return []
    first = max(snapshot.get("first_hour", end // HOUR), since // HOUR)
    keys = [point_key(symbol, hour) for hour in range(first, end // HOUR + 1)]
    chunks = cache.get_many(keys)
    return [(t, price) for key in keys for t, price in chunks.get(key, []) if since < t <= end]


def fresh(snapshot, now):
    return bool(snapshot and regular_hours(now)
                and snapshot["session"] == now.astimezone(NEW_YORK).date().isoformat()
                and 0 <= now.timestamp() - snapshot["as_of"] / 1000 <= FRESH_SECONDS)


def aggregate(snapshot, bar, now):
    """Fold each five-second trade bar into a candle once, using exchange time."""
    stamp = bar.time
    if not regular_hours(stamp) or not 0 <= (now - stamp).total_seconds() <= FRESH_SECONDS:
        return None
    prices = (bar.open_, bar.high, bar.low, bar.close)
    if not all(isfinite(p) and p > 0 for p in prices):
        return None
    if not (bar.low <= min(bar.open_, bar.close) <= max(bar.open_, bar.close) <= bar.high):
        return None
    if not isfinite(bar.volume) or bar.volume < 0:
        return None
    session = stamp.astimezone(NEW_YORK).date().isoformat()
    timestamp = int(stamp.timestamp()) * 1000
    bucket = timestamp - timestamp % 300_000
    if not snapshot or snapshot["session"] != session:
        snapshot = {"session": session, "bars": [], "as_of": 0}
    if timestamp <= snapshot["as_of"]:
        return None
    bars = snapshot["bars"]
    if not bars or bars[-1]["time"] != bucket:
        bars.append({"time": bucket, "open": bar.open_, "high": bar.high, "low": bar.low,
                     "volume": 0})
    candle = bars[-1]
    candle["high"] = max(candle["high"], bar.high)
    candle["low"] = min(candle["low"], bar.low)
    candle["close"] = bar.close
    candle["volume"] += float(bar.volume)
    snapshot["as_of"] = timestamp
    return snapshot


def subscribe_equity(ib, symbol, cache):
    from django.utils import timezone
    from ib_async import Stock

    matches = ib.qualifyContracts(Stock(symbol.replace("-", " "), "SMART", "USD"))
    if len(matches) != 1:
        raise ValueError(f"Could not uniquely resolve {symbol}")
    key = stream_key(symbol)
    snapshot = cache.get(key)
    bars = ib.reqRealTimeBars(matches[0], 5, "TRADES", True)

    def update(current, new_bar):
        nonlocal snapshot
        if not new_bar or not current:
            return
        result = aggregate(snapshot, current[-1], timezone.now())
        del current[:-1]
        if result:
            snapshot = result
            append_point(cache, symbol, snapshot)

    bars.updateEvent.connect(update, keep_ref=True)
    return bars

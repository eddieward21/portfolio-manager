"""Shared FX snapshots. Only the streaming worker talks to IB Gateway."""
from math import isfinite

from .ibkr_equities import FRESH_SECONDS

PAIRS = {
    "EURUSD": "Euro / US dollar", "USDJPY": "US dollar / Japanese yen",
    "GBPUSD": "British pound / US dollar", "USDCHF": "US dollar / Swiss franc",
    "AUDUSD": "Australian dollar / US dollar", "USDCAD": "US dollar / Canadian dollar",
    "NZDUSD": "New Zealand dollar / US dollar",
}
QUOTES = "fx:quotes:v1"
HISTORY = "fx:history:v1:"


def snapshot(cache, now):
    raw = cache.get(QUOTES) or {}
    result = {}
    for pair in PAIRS:
        q = raw.get(pair, {})
        bid, ask = q.get("bid"), q.get("ask")
        result[pair] = {"status": "unavailable", "at": None}
        if not bid or not ask or not 0 < bid <= ask:
            continue
        at = min(q["bid_at"], q["ask_at"])
        mode = q.get("mode", "pending")
        if not 0 <= (now - at).total_seconds() <= FRESH_SECONDS:
            mode = "stale"
        mid = (bid + ask) / 2
        pip = .01 if pair.endswith("JPY") else .0001
        result[pair] = dict(bid=bid, ask=ask, spot=mid, spread=(ask - bid) / pip,
                            change=100 * (mid / q["close"] - 1) if q.get("close") else None,
                            status=mode, at=at.timestamp())
    return result


def histories(cache):
    values = cache.get_many([HISTORY + pair for pair in PAIRS])
    return {pair: values[HISTORY + pair] for pair in PAIRS if HISTORY + pair in values}


def save_bars(cache, pair, bars, now):
    points = [(bar.date.isoformat(), bar.close) for bar in bars if isfinite(bar.close) and bar.close > 0]
    if len(points) < 2:
        return False
    cache.set(HISTORY + pair, {"bars": points, "updated": now}, 7 * 86400)
    return True

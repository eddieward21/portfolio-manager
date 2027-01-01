"""Demand and market data for standard US stock and ETF options."""
from math import isfinite
from time import time

from .ibkr_equities import FRESH_SECONDS, LEASE_SECONDS
from .ibkr_market_overview import MODES

DEMAND = "options:requests:v1"
HEALTH = "options:coverage:v1"
DAY = 86400


def requests(cache, tab=None, selection=None):
    # Each visible tab renews its lease. A concurrent missed renewal heals on the next poll.
    now = time()
    active = {k: v for k, v in (cache.get(DEMAND) or {}).items() if v[0] > now}
    if tab is not None:
        if tab not in active and len(active) >= 64:
            return False
        active[tab] = (now + LEASE_SECONDS, selection)
        cache.set(DEMAND, active, LEASE_SECONDS)
    return list(dict.fromkeys(v[1] for v in active.values()))


def snapshot_key(selection):
    return "options:chain:" + ":".join(map(str, selection))


def discover(ib, symbol):
    from ib_async import Stock

    stocks = ib.qualifyContracts(Stock(symbol.replace("-", " "), "SMART", "USD"))
    if len(stocks) != 1 or not stocks[0]:
        raise ValueError("Underlying unavailable")
    stock = stocks[0]
    chains = ib.reqSecDefOptParams(stock.symbol, "", "STK", stock.conId)
    choices = [c for c in chains if c.exchange == "SMART" and c.multiplier == "100"
               and c.underlyingConId == stock.conId and c.expirations and c.strikes]
    primary = [c for c in choices if c.tradingClass == stock.symbol] or choices
    if len(primary) != 1:
        raise ValueError("No unique standard SMART chain")
    chain = primary[0]
    return stock, chain.tradingClass, sorted(chain.expirations), sorted(set(chain.strikes))


def number(v, minimum=None):
    if v is not None and isfinite(v) and abs(v) < 1e30 and (minimum is None or v >= minimum):
        return v


def subscribe(ib, contract):
    option = contract.secType == "OPT"
    ticker = ib.reqMktData(contract, genericTickList="100,101" if option else "")
    ticker.marketDataType = None
    quote = {}
    previous = ticker.modelGreeks

    def update(t):
        nonlocal previous
        mode = MODES.get(t.marketDataType)
        if not mode:
            return
        if quote.get("mode") != mode:
            quote.clear()
            quote["mode"] = mode
        now = time()
        ticks = {tick.tickType for tick in t.ticks}
        for field, types in (("bid", {1, 66}), ("ask", {2, 67}), ("last", {4, 68}), ("close", {9, 75})):
            if ticks & types:
                quote[field] = number(getattr(t, field), 0)
                quote[field + "_at"] = now
        if option:
            quote["volume"] = number(t.volume, 0)
            quote["oi"] = number(t.callOpenInterest if contract.right == "C" else t.putOpenInterest, 0)
            g = t.modelGreeks
            if g is not None and g is not previous:
                previous = g
                quote.update(iv=number(g.impliedVol, 0), delta=number(g.delta), gamma=number(g.gamma),
                             theta=number(g.theta), vega=number(g.vega, 0), model_at=now)

    ticker.updateEvent.connect(update, keep_ref=True)
    return ticker, quote, update


def reading(raw, now, cached=False):
    q = dict(raw)
    bid, ask = q.get("bid"), q.get("ask")
    valid = bid is not None and ask is not None and 0 < bid <= ask
    q["mid"] = (bid + ask) / 2 if valid else None
    at = min(q["bid_at"], q["ask_at"]) if valid else None
    q["received"] = at
    q["status"] = status(q, at, now, cached)
    q["model_status"] = status(q, q.get("model_at"), now, cached)
    return q


def status(raw, at, now, cached=False):
    if not at:
        return "unavailable"
    if cached:
        return "cached"
    mode = raw.get("mode", "unavailable")
    if mode == "live" and not 0 <= now - at <= FRESH_SECONDS:
        return "stale"
    return mode


def stock_price(raw, now, cached=False):
    q = reading(raw, now, cached)
    if q["mid"] is not None and not (q["status"] == "stale" and q.get("last") and q["last_at"] > q["received"]):
        return q["mid"], q["status"], q["received"]
    if q.get("last"):
        return q["last"], status(q, q["last_at"], now, cached), q["last_at"]
    return q.get("close"), "previous close" if q.get("close") else "unavailable", q.get("close_at")

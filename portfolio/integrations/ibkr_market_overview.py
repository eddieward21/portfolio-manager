"""Read-only IBKR cash indices. The database and web process do not need ib_async."""

from datetime import datetime
from math import isfinite

from django.utils import timezone

from .ibkr_equities import regular_hours

# Gateway-qualified USD index contracts, in display order.
INDICES = {
    "SPX": ("S&P 500", "CBOE", 416904),
    "NDX": ("Nasdaq 100", "NASDAQ", 416843),
    "RUT": ("Russell 2000", "RUSSELL", 416888),
    "VIX": ("CBOE VIX", "CBOE", 13455763),
    "TNX": ("US 10Y Yield", "CBOE", 416921),
    "DX": ("USD Index", "NYBOT", 49315275),
}
DEMAND = "portfolio:market-overview:requested"
LIVE = "portfolio:market-overview:live:v1"
SAVED = "portfolio:market-overview:saved:v1"
MODES = {1: "live", 2: "frozen", 3: "delayed", 4: "delayed frozen"}


def valid(value):
    return value is not None and isfinite(value) and value > 0


def reading(symbol, last, close):
    if not valid(last):
        return None
    # TNX is ten times the percentage yield. One index point equals ten bp.
    yield_index = symbol == "TNX"
    change = None
    if valid(close):
        change = (last - close) * 10 if yield_index else (last / close - 1) * 100
    return {"value": last / 10 if yield_index else last,
            "change": change, "unit": "bp" if yield_index else "%"}


def snapshot(cache):
    current = cache.get(LIVE)
    saved = cache.get(SAVED) or {}
    indices = {}
    for symbol in INDICES:
        if current and symbol in current:
            indices[symbol] = current[symbol]
        elif symbol in saved:
            indices[symbol] = {**saved[symbol], "status": "cached"}
        else:
            indices[symbol] = {"status": "unavailable" if current is not None else "connecting"}
    return {"indices": indices}


class MarketOverview:
    """One subscription per index, shared across viewers and independent of stock bars."""

    def __init__(self, ib, cache):
        self.ib = ib
        self.cache = cache
        self.feeds = {}
        self.quotes = {}
        self.saved = cache.get(SAVED) or {}
        self.session = None

    def subscribe(self, symbol, mode, tick):
        from ib_async import Index

        self.cancel(symbol)
        _, exchange, contract_id = INDICES[symbol]
        contract = Index(symbol, exchange, "USD", conId=contract_id)
        self.ib.reqMarketDataType(mode)
        ticker = self.ib.reqMktData(contract, snapshot=False)
        ticker.marketDataType = None  # Wait for IBKR's actual type, not the library default.

        def update(current):
            kind = current.marketDataType
            if kind not in MODES:
                return
            last_tick = any(item.tickType in (4, 68) for item in current.ticks)
            previous = self.quotes.get(symbol)
            if not last_tick and not previous:
                return
            if not last_tick and previous["status"] != MODES[kind]:
                return
            quote = reading(symbol, current.last, current.close)
            if not quote:
                return
            now = timezone.now()
            stamp = current.delayedLastTimestamp if kind in (3, 4) else current.lastTimestamp
            received = now.timestamp() if last_tick else previous["received"]
            self.quotes[symbol] = {
                **quote, "status": MODES[kind], "received": received,
                "as_of": stamp.isoformat() if stamp else None,
            }

        ticker.updateEvent.connect(update, keep_ref=True)
        self.feeds[symbol] = (ticker, tick, mode, update)

    def cancel(self, symbol):
        if symbol in self.feeds:
            ticker, _, _, callback = self.feeds.pop(symbol)
            ticker.updateEvent.disconnect(callback)
            self.ib.cancelMktData(ticker.contract)
            self.quotes.pop(symbol, None)

    def stop(self):
        for symbol in list(self.feeds):
            self.cancel(symbol)
        self.cache.delete(LIVE)

    def refresh(self, now, tick):
        session = regular_hours(now)
        # IBKR prioritizes entitled data. Request delayed frozen first outside US hours.
        modes = (3, 4, 2) if session else (4, 2, 3)
        if session != self.session:
            for symbol in list(self.feeds):
                self.cancel(symbol)
            self.session = session

        current = {}
        for symbol in INDICES:
            if symbol not in self.feeds:
                self.subscribe(symbol, modes[0], tick)
                continue
            _, started, mode, _ = self.feeds[symbol]
            quote = self.quotes.get(symbol)
            if quote:
                age = now.timestamp() - quote["received"]
                if quote["status"] == "live" and quote["as_of"]:
                    age = max(age, (now - datetime.fromisoformat(quote["as_of"])).total_seconds())
                if quote["status"] in ("frozen", "delayed frozen") or age <= 90:
                    current[symbol] = quote

            elapsed = tick - started
            if symbol not in current and elapsed >= (300 if mode == modes[-1] else 12):
                self.subscribe(symbol, modes[(modes.index(mode) + 1) % len(modes)], tick)
            elif elapsed >= 300 and quote and "frozen" in quote["status"]:
                self.subscribe(symbol, modes[0], tick)

        if any(self.saved.get(key) != value for key, value in current.items()):
            self.saved.update(current)
            self.cache.set(SAVED, self.saved, timeout=None)
        if current or any(tick - started >= 10 for _, started, _, _ in self.feeds.values()):
            self.cache.set(LIVE, current, timeout=15)
        return {symbol: current.get(symbol, {}).get("status", "no quote") for symbol in INDICES}

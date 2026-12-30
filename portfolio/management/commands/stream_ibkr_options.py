"""One read-only Gateway client shared by active options research tabs."""
import os
from itertools import zip_longest
from datetime import datetime
from time import sleep, time

from django.core.cache import caches
from django.core.management.base import BaseCommand, CommandError

from portfolio.integrations import ibkr_options as feed
from portfolio.market_calendar import NEW_YORK
from portfolio.paper_trading import session_open
from portfolio.telemetry import report


class Streams:
    def __init__(self, ib, cache, limit):
        self.ib, self.cache, self.limit = ib, cache, limit
        self.active = {}
        self.catalog = {}
        self.contracts = {}
        self.archived = {}
        self.opened = None

    def cancel(self, key):
        ticker, _, callback = self.active.pop(key)
        ticker.updateEvent.disconnect(callback)
        if self.ib.isConnected():
            self.ib.cancelMktData(ticker.contract)

    def resolve(self, symbol):
        if symbol not in self.catalog:
            key = "options:metadata:" + symbol
            item = self.cache.get(key)
            if item is None:
                try:
                    item = feed.discover(self.ib, symbol)
                except ValueError:
                    item = False
                self.cache.set(key, item, 21600 if item else 60)
            if item:
                self.catalog[symbol] = item
        return self.catalog.get(symbol)

    def qualify(self, keys):
        from ib_async import Option

        if not keys:
            return
        options = [Option(self.catalog[s][0].symbol, expiry, k, right, "SMART", "100", "USD",
                          tradingClass=self.catalog[s][1]) for s, expiry, k, right in keys]
        for key, contract in zip(keys, self.ib.qualifyContracts(*options)):
            self.contracts[key] = contract
            if contract:
                symbol, expiry, strike, right = key
                self.cache.set(f"options:contract:{contract.conId}", dict(
                    underlying=symbol, expiration=expiry, strike=strike, right=right,
                    multiplier=100, exchange="SMART", trading_class=contract.tradingClass,
                ), feed.DAY)

    def cycle(self, selections):
        now = datetime.now(NEW_YORK)
        today = now.strftime("%Y%m%d")
        opened = session_open(now)
        if opened != self.opened:
            for key in list(self.active):
                self.cancel(key)
            self.ib.reqMarketDataType(3 if opened else 2)
            self.opened = opened
        wanted, plans = {}, {}
        for selection in selections:
            symbol, requested, depth, center, term = selection
            meta = self.resolve(symbol)
            if not meta:
                self.cache.set(snapshot_error(selection), "No unique standard SMART chain for this symbol.", 15)
                continue
            stock, trading_class, dates, strikes = meta
            dates = [d for d in dates if d >= today]
            expiry = requested or next((d for d in dates if d > today), dates[0] if dates else "")
            if expiry not in dates:
                self.cache.set(snapshot_error(selection), "Expiration unavailable. Choose another date.", 15)
                continue
            wanted[symbol] = stock
            raw = self.active[symbol][1] if symbol in self.active else {}
            spot = feed.stock_price(raw, time())[0]
            target = center or spot
            window = sorted(sorted(strikes, key=lambda k: abs(k - target))[:depth]) if target else []
            # Subscribe nearest the requested strike first, even on a constrained line budget.
            legs = [(symbol, expiry, k, side) for k in sorted(window, key=lambda k: abs(k-target))
                    for side in "CP"]
            atm = min(strikes, key=lambda k: abs(k - spot)) if spot else None
            if term and spot:
                legs += [(symbol, d, atm, "C") for d in sorted(set(dates[:6] + [expiry]))]
            plans[selection] = (dict(expirations=dates, expiry=expiry, trading_class=trading_class,
                                     strikes=window, atm=atm), legs)
        # Interleave requests so another user cannot lose an entire chain to a deeper one.
        for batch in zip_longest(*(legs for _, legs in plans.values())):
            for leg in batch:
                if leg:
                    wanted[leg] = self.contracts.get(leg)
        # Limit both simultaneous lines and the rate of contract lookups.
        keys = [k for k in wanted if k not in self.contracts or self.contracts[k]][:self.limit]
        for key in self.active.keys() - set(keys):
            self.cancel(key)
        self.qualify([k for k in keys if isinstance(k, tuple) and k not in self.contracts][:6])
        for key in keys:
            contract = wanted[key] or self.contracts.get(key)
            if contract and key not in self.active:
                self.active[key] = feed.subscribe(self.ib, contract)
        limited = False
        for selection, (snapshot, legs) in plans.items():
            symbol = selection[0]
            snapshot["stock"] = dict(self.active[symbol][1]) if symbol in self.active else {}
            snapshot["options"] = [dict(self.active[k][1], strike=k[2], right=k[3], expiry=k[1],
                                        conid=self.contracts[k].conId, multiplier=100,
                                        occ=self.contracts[k].localSymbol.replace(" ", ""))
                                   for k in dict.fromkeys(legs) if k in self.active]
            snapshot["limited"] = symbol not in keys or any(k not in keys and self.contracts.get(k, True) for k in legs)
            snapshot["invalid"] = sum(self.contracts.get(k, True) is None for k in set(legs))
            snapshot["pending"] = sum(k in keys and k not in self.active for k in set(legs))
            self.cache.delete(snapshot_error(selection))
            limited |= snapshot["limited"]
            key = feed.snapshot_key(selection)
            self.cache.set(key, snapshot, 15)
            if not snapshot["pending"] and time() - self.archived.get(key, 0) > 30 and any(
                    q.get("ask") and q.get("bid") for q in snapshot["options"]):
                self.cache.set(key + ":saved", snapshot, 7 * feed.DAY)
                self.archived[key] = time()
        self.health(limited)

    def health(self, limited):
        quotes = [feed.reading(item[1], time()) for k, item in self.active.items() if isinstance(k, tuple)]
        self.cache.set(feed.HEALTH, dict(
            limited=limited, model_at=max((q.get("model_at") or 0 for q in quotes), default=0),
            active=len(self.active), limit=self.limit, total=len(quotes),
            prices=sum(q["status"] == "live" for q in quotes),
            models=sum(q["model_status"] == "live" and all(q.get(k) is not None for k in
                       ("iv", "delta", "gamma", "vega", "theta")) for q in quotes),
            stocks=sum(isinstance(k, str) for k in self.active),
            fresh_stocks=sum(feed.stock_price(v[1], time())[1] == "live"
                             for k, v in self.active.items() if isinstance(k, str)),
            stock_at=max((feed.stock_price(v[1], time())[2] or 0
                          for k, v in self.active.items() if isinstance(k, str)), default=0),
            latest=max((q.get("received") or 0 for q in quotes), default=0),
        ), 15)


def snapshot_error(selection):
    return feed.snapshot_key(selection) + ":error"


class Command(BaseCommand):
    help = "Stream requested standard US option contracts through read-only IB Gateway"

    def add_arguments(self, parser):
        parser.add_argument("--host", default=os.getenv("IBKR_HOST") or os.getenv("IBKR_GATEWAY_HOST", "127.0.0.1"))
        parser.add_argument("--port", type=int, default=os.getenv("IBKR_PORT") or os.getenv("IBKR_GATEWAY_PORT", "4001"))
        parser.add_argument("--client-id", type=int, default=os.getenv("IBKR_OPTIONS_CLIENT_ID", "75"))
        parser.add_argument("--limit", type=int, default=os.getenv("IBKR_OPTIONS_LINES", "48"))

    def handle(self, *args, **options):
        from portfolio.integrations.ibkr_bonds import connect_to_gateway

        if options["limit"] < 3:
            raise CommandError("Reserve at least three data lines.")
        cache, delay = caches["market_data"], 2
        while True:
            ib = None
            try:
                selections = feed.requests(cache)
                if not selections:
                    report("options", "Idle")
                    sleep(2)
                    continue
                ib = connect_to_gateway(options["host"], options["port"], options["client_id"])
                streams = Streams(ib, cache, options["limit"])
                while selections:
                    if not ib.isConnected():
                        raise ConnectionError("Disconnected from IBKR")
                    streams.cycle(selections)
                    report("options", success=True)
                    delay = 2
                    ib.sleep(2)
                    selections = feed.requests(cache)
                cache.delete(feed.HEALTH)
                continue
            except Exception as exc:
                report("options", "Retrying", error=exc)
                self.stderr.write(f"Option stream failed ({type(exc).__name__}). Retry in {delay}s.")
            finally:
                if ib is not None:
                    ib.disconnect()
            sleep(delay)
            delay = min(delay * 2, 60)

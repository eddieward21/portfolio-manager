"""Share one IBKR subscription per actively viewed equity across browser tabs."""

import os
from collections import deque
from threading import Event, Thread
from time import monotonic, sleep

from django.core.cache import caches
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from portfolio.telemetry import report
from portfolio.research_closes import close_loop

from portfolio.integrations.ibkr_equities import (
    demand_key, fresh, regular_hours, stream_key, subscribe_equity,
)
from portfolio.integrations.ibkr_logging import FeedLog, coverage
from portfolio.integrations.ibkr_market_overview import DEMAND, MarketOverview
from portfolio.models import ResearchCompany


def requested_symbols(cache, *, worker=True):
    if worker:
        close_old_connections()
    symbols = ResearchCompany.objects.order_by().values_list("ticker", flat=True).distinct()
    keys = {demand_key(symbol): symbol for symbol in symbols}
    return {keys[key] for key in cache.get_many(list(keys))} if keys else set()


class Command(BaseCommand):
    help = "Stream IBKR market indices and regular-session trades for equity charts."

    def add_arguments(self, parser):
        parser.add_argument("--host", default=os.getenv("IBKR_HOST") or os.getenv("IBKR_GATEWAY_HOST", "127.0.0.1"))
        parser.add_argument("--port", type=int, default=os.getenv("IBKR_PORT") or os.getenv("IBKR_GATEWAY_PORT", "4001"))
        parser.add_argument("--client-id", type=int, default=os.getenv("IBKR_EQUITIES_CLIENT_ID", "72"))

    def handle(self, *args, **options):
        from ib_async import IB

        cache = caches["market_data"]
        starts = deque()
        retry_after = {}
        delay = 2
        stop = Event()
        Thread(target=close_loop, args=(stop,), daemon=True, name="research-closes").start()
        self.stdout.write("Waiting for Equity page or chart requests.")
        try:
            while True:
                if not cache.get(DEMAND) and not (regular_hours(timezone.now()) and requested_symbols(cache)):
                    report("equities", "Idle")
                    sleep(2)
                    continue
                report("equities", "Connecting")
                ib = IB()
                try:
                    ib.connect(options["host"], options["port"], clientId=options["client_id"],
                               readonly=True, timeout=10)
                    ib.RequestTimeout = 8
                    self.stream(ib, cache, starts, retry_after)
                    delay = 2
                except OSError as exc:
                    report("equities", "Retrying", error=exc)
                    self.stderr.write(f"IBKR connection failed: {exc or type(exc).__name__}. Retry in {delay}s.")
                    sleep(delay)
                    delay = min(delay * 2, 60)
                finally:
                    ib.disconnect()
        except KeyboardInterrupt:
            return
        finally:
            stop.set()

    def stream(self, ib, cache, starts, retry_after):
        active = {}
        log = FeedLog(self.stdout.write)
        overview = None
        try:
            while ib.isConnected():
                now = timezone.now()
                wanted = requested_symbols(cache) if regular_hours(now) else set()
                tick = monotonic()
                sections = []
                if cache.get(DEMAND) is True:
                    if overview is None:
                        overview = MarketOverview(ib, cache)
                    sections.append(coverage("Indices", overview.refresh(now, tick)))
                elif overview is not None:
                    overview.stop()
                    overview = None
                if not wanted and overview is None:
                    self.stdout.write("No active requests. Disconnecting until the next Equity request.")
                    return
                if wanted:
                    sections.append(coverage("Stocks", {
                        symbol: "live" if symbol in active and fresh(cache.get(stream_key(symbol)), now)
                        else "waiting for fresh bars" for symbol in wanted
                    }))
                report("equities", success=True)
                log.report(now, *sections)
                for symbol, until in list(retry_after.items()):
                    if until <= tick:
                        del retry_after[symbol]
                for symbol, (bars, started) in list(active.items()):
                    stale = tick - started > 45 and not fresh(cache.get(stream_key(symbol)), now)
                    if symbol not in wanted or stale:
                        ib.cancelRealTimeBars(bars)
                        del active[symbol]
                        if stale:
                            retry_after[symbol] = tick + 30
                # Keep headroom below IBKR's rolling limit for new subscriptions.
                while starts and tick - starts[0] > 601:
                    starts.popleft()
                for symbol in sorted(wanted - active.keys()):
                    if len(starts) >= 55:
                        break
                    if tick < retry_after.get(symbol, 0):
                        continue
                    starts.append(monotonic())
                    retry_after[symbol] = monotonic() + 16
                    try:
                        bars = subscribe_equity(ib, symbol, cache)
                    except (TimeoutError, ValueError) as exc:
                        self.stderr.write(f"{symbol}: {exc}")
                        retry_after[symbol] = monotonic() + 60
                    else:
                        active[symbol] = (bars, monotonic())
                    break  # Recheck demand after contract qualification.
                ib.sleep(2)
            raise ConnectionError("Disconnected from IBKR")
        finally:
            if ib.isConnected():
                if overview is not None:
                    overview.stop()
                for bars, _ in active.values():
                    ib.cancelRealTimeBars(bars)

"""Read-only IBKR quotes for open positions and the active simulated ticket."""
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from math import isfinite
from time import monotonic, sleep

from django.core.cache import caches
from django.core.management.base import BaseCommand
from django.db import close_old_connections, reset_queries
from django.utils import timezone

from portfolio.telemetry import report

from portfolio.management.commands.sync_risk_data import latest_holdings
from portfolio.market_calendar import NEW_YORK
from portfolio.paper_actions import fetch_actions
from portfolio.paper_trading import demand_key, mark_account, quote_key, session_open
from portfolio.portfolio_scope import paper_accounts

log = logging.getLogger(__name__)


def subscribe(ib, cache, symbol):
    from ib_async import Stock

    matches = ib.reqContractDetails(Stock(symbol.replace("-", " "), "SMART", "USD"))
    if len(matches) != 1 or matches[0].stockType not in {"COMMON", "ETF", "ADR", "REIT"}:
        cache.set(quote_key(symbol), {"status": "Unsupported or ambiguous USD stock/ETF"}, 60)
        return None
    details = matches[0]
    contract = details.contract
    ticker = ib.reqMktData(contract)
    ticker.marketDataType = None  # Wait for the actual feed type.
    times = {}

    def update(t):
        key = quote_key(symbol)
        if t.marketDataType != 1:
            times.clear()
            cache.set(key, {"status": "Live IBKR data required"}, 15)
            return
        for tick in t.ticks:
            if tick.tickType in (0, 1, 2, 3):  # Bid/ask price or size, never a last-trade tick.
                times[1 if tick.tickType < 2 else 2] = tick.time.timestamp()
        if (len(times) != 2 or not all(isfinite(v) and v > 0 for v in (t.bid, t.ask, t.bidSize, t.askSize))
                or t.bid > t.ask or t.halted in (1, 2)):
            cache.delete(key)
            return
        cache.set(key, dict(
            status="live", received=min(times.values()), conid=contract.conId,
            name=details.longName or symbol, sector=details.industry or "",
            asset="etf" if details.stockType == "ETF" else "equity",
            bid=Decimal(str(t.bid)), ask=Decimal(str(t.ask)),
        ), 16)

    ticker.updateEvent.connect(update, keep_ref=True)
    return contract


class Command(BaseCommand):
    help = "Mark virtual cash accounts using read-only IB Gateway quotes"

    def add_arguments(self, parser):
        parser.add_argument("--host", default=os.getenv("IBKR_HOST") or os.getenv("IBKR_GATEWAY_HOST", "127.0.0.1"))
        parser.add_argument("--port", type=int, default=os.getenv("IBKR_PORT") or os.getenv("IBKR_GATEWAY_PORT", "4001"))
        parser.add_argument("--client-id", type=int, default=os.getenv("IBKR_PAPER_QUOTES_CLIENT_ID", "73"))

    def handle(self, *args, **options):
        from ib_async import IB

        ib = IB()
        cache = caches["market_data"]
        active, retry = {}, {}
        pool = ThreadPoolExecutor(max_workers=2)
        checks, actions = {}, {}

        def disconnect():
            for symbol in active:
                cache.delete(quote_key(symbol))
            active.clear()
            ib.disconnect()

        try:
            while True:
                try:
                    reset_queries()
                    close_old_connections()
                    ids = list(paper_accounts().values_list("pk", flat=True))
                    now = timezone.now()
                    wanted = set()
                    for key in list(actions):
                        if key[2] != now.astimezone(NEW_YORK).date():
                            del actions[key]
                    for key in list(retry):
                        if retry[key] <= monotonic():
                            del retry[key]
                    if ids and session_open(now):
                        day = now.astimezone(NEW_YORK).date()
                        wanted.update(cache.get_many([demand_key(pk) for pk in ids]).values())
                        held = latest_holdings().filter(security__provider="paper")
                        for symbol, since in held.values_list("security__ticker", "price_as_of"):
                            wanted.add(symbol)
                            key = symbol, since, day
                            if since < day and key not in actions and key not in checks and key not in retry:
                                checks[key] = pool.submit(fetch_actions, *key)
                        for key, check in list(checks.items()):
                            if check.done():
                                del checks[key]
                                if check.exception():
                                    log.warning("Waiting for corporate actions for %s", key[0])
                                    retry[key] = monotonic() + 60
                                else:
                                    actions[key] = check.result()
                    failure = None
                    for pk in ids:
                        try:
                            mark_account(pk, actions)
                        except Exception as exc:
                            failure = exc
                            log.exception("Could not value paper account %s", pk)
                    if not wanted:
                        report("paper", "Idle", success=bool(ids), error=failure)
                        if active or ib.isConnected():
                            disconnect()
                        sleep(5)
                        continue
                    if not ib.isConnected():
                        disconnect()
                        ib.connect(options["host"], options["port"], clientId=options["client_id"],
                                   readonly=True, timeout=10)
                        ib.RequestTimeout = 8
                        ib.reqMarketDataType(1)
                    for symbol in active.keys() - wanted:
                        ib.cancelMktData(active.pop(symbol))
                        cache.delete(quote_key(symbol))
                    for symbol in sorted(wanted - active.keys()):
                        if symbol in retry:
                            continue
                        retry[symbol] = monotonic() + 60
                        contract = subscribe(ib, cache, symbol)
                        if contract:
                            active[symbol] = contract
                            retry.pop(symbol)
                        break
                    report("paper", success=True, error=failure)
                    ib.sleep(5)
                except Exception as exc:
                    report("paper", "Retrying", error=exc)
                    log.exception("Paper pricing unavailable, retrying")
                    disconnect()
                    sleep(5)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
            disconnect()

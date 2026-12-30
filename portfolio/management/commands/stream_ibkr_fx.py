"""Stream cash FX and refresh one daily midpoint series at a time."""
import asyncio
import os
from time import sleep, time

from django.core.cache import caches
from django.core.management.base import BaseCommand

from portfolio.integrations import ibkr_fx as feed
from portfolio.telemetry import report


def stream(ib, cache, warn):
    from ib_async import Forex
    from portfolio.integrations.ibkr_bonds import stream_contract

    # ib_async indexes streaming tickers by contract ID.
    qualified = ib.qualifyContracts(*(Forex(pair) for pair in feed.PAIRS))
    contracts = {}
    for pair, contract in zip(feed.PAIRS, qualified):
        if contract and contract.conId:
            contracts[pair] = contract
        else:
            warn(f"IBKR could not qualify {pair}.")
    if not contracts:
        raise ConnectionError("No FX contracts qualified")

    # Gateway can reconnect upstream while the local socket remains open.
    reset = False

    def on_error(request_id, code, *args):
        nonlocal reset
        if code == 1101:  # Restored connectivity, subscriptions lost.
            reset = True

    ib.errorEvent.connect(on_error, keep_ref=True)
    quotes = {pair: {} for pair in contracts}
    for pair, contract in contracts.items():
        stream_contract(ib, contract, quotes[pair])
    due = {pair: 0 for pair in contracts}
    for pair, history in feed.histories(cache).items():
        if pair in contracts:
            due[pair] = history["updated"] + 3600
    task = None
    try:
        while ib.isConnected():
            ib.sleep(2)
            if reset or not ib.isConnected():
                break
            cache.set(feed.QUOTES, quotes, 120)
            now = time()
            if task and task.done():
                try:
                    saved = feed.save_bars(cache, pending, task.result(), now)
                except Exception as exc:
                    warn(f"{pending} history failed ({type(exc).__name__}).")
                    saved = False
                due[pending] = now + (3600 if saved else 300)
                task = None
            if task is None:
                pending = min(due, key=due.get)
                if due[pending] <= now:
                    task = asyncio.ensure_future(ib.reqHistoricalDataAsync(
                        contracts[pending], endDateTime="", durationStr="1 Y", barSizeSetting="1 day",
                        whatToShow="MIDPOINT", useRTH=False, timeout=30))
            report("fx", success=True)
    finally:
        ib.errorEvent.disconnect(on_error)
        if task and not task.done():
            task.cancel()


class Command(BaseCommand):
    help = "Publish read-only FX quotes and daily midpoint histories"

    def add_arguments(self, parser):
        parser.add_argument("--host", default=os.getenv("IBKR_HOST") or os.getenv("IBKR_GATEWAY_HOST", "127.0.0.1"))
        parser.add_argument("--port", type=int, default=os.getenv("IBKR_PORT") or os.getenv("IBKR_GATEWAY_PORT", "4001"))
        parser.add_argument("--client-id", type=int, default=os.getenv("IBKR_FX_CLIENT_ID", "76"))

    def handle(self, *args, **options):
        from portfolio.integrations.ibkr_bonds import connect_to_gateway

        cache = caches["market_data"]
        delay = 2
        while True:
            ib = None
            try:
                ib = connect_to_gateway(options["host"], options["port"], options["client_id"])
                stream(ib, cache, self.stderr.write)
                delay = 2
                raise ConnectionError("IB Gateway disconnected")
            except Exception as exc:
                report("fx", "Retrying", error=exc)
                self.stderr.write(f"FX stream failed ({type(exc).__name__}). Retry in {delay}s.")
            finally:
                if ib is not None:
                    ib.disconnect()
            sleep(delay)
            delay = min(delay * 2, 60)

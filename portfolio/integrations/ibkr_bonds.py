"""Connect to the IBKR socket API for read-only bond market data."""

from math import isfinite

from django.utils import timezone
from ib_async import IB, Contract, Index


def connect_to_gateway(host, port, client_id):
    ib = IB()
    ib.connect(host, port, clientId=client_id, readonly=True, timeout=10)
    ib.RequestTimeout = 8
    # IBKR sends live quotes when entitled and delayed quotes otherwise.
    ib.reqMarketDataType(3)
    return ib


def update_quote_mode(ticker, quote):
    mode = {
        1: "live", 2: "frozen", 3: "delayed", 4: "delayed frozen",
    }.get(ticker.marketDataType, "pending")
    if mode != quote.get("mode"):
        for key in ("bid", "ask", "bid_at", "ask_at"):
            quote.pop(key, None)
    quote["mode"] = mode


def subscribe_move(ib):
    ticker = ib.reqMktData(Index("MOVE", "NYBOT", "USD", conId=865721549))
    ticker.marketDataType = None
    return ticker


def move_quote(ticker):
    if not isfinite(ticker.last) or ticker.last <= 0:
        return None
    stamp = ticker.delayedLastTimestamp or ticker.lastTimestamp
    mode = {1: "live", 2: "frozen", 3: "delayed", 4: "delayed frozen"}.get(ticker.marketDataType, "unknown")
    if not stamp or (timezone.now() - stamp).total_seconds() > 1800:
        mode = "stale"
    change = ticker.last - ticker.close if isfinite(ticker.close) and ticker.close > 0 else None
    return {"value": ticker.last, "change": change, "status": mode}


def subscribe_bond(ib, cusip, quote):
    lookup = Contract(symbol=cusip, secType="BOND", exchange="SMART", currency="USD")
    matches = ib.qualifyContracts(lookup)
    if len(matches) != 1:
        raise ValueError(f"IBKR could not resolve {cusip}")
    return stream_contract(ib, matches[0], quote)


def stream_contract(ib, contract, quote):
    ticker = ib.reqMktData(contract, snapshot=False)
    ticker.marketDataType = None

    def update(current):
        update_quote_mode(current, quote)
        if isfinite(current.close) and current.close > 0:
            quote["close"] = current.close
        else:
            quote.pop("close", None)
        for side, kinds in (("bid", {1, 66}), ("ask", {2, 67})):
            received = any(tick.tickType in kinds for tick in current.ticks)
            price = getattr(current, side)
            if received and price is not None and isfinite(price) and price > 0:
                quote[side] = price
                quote[f"{side}_at"] = timezone.now()
            elif received:
                quote.pop(side, None)
                quote.pop(f"{side}_at", None)

    ticker.updateEvent.connect(update, keep_ref=True)
    return ticker


def retry_missing(ib, subscriptions, quotes, data_type, indicative=()):
    """Retry missing feeds in batches, keeping working streaming subscriptions."""
    retry = {}
    for cusip, ticker in subscriptions.items():
        quote = quotes[cusip]
        complete = quote.get("bid") and quote.get("ask") and quote["bid"] <= quote["ask"]
        frozen = quote.get("mode") in ("frozen", "delayed frozen")
        if (complete or cusip in indicative) and (not frozen or data_type != 3):
            continue
        ib.cancelMktData(ticker.contract)
        quote.clear()
        retry[cusip] = ticker.contract
    if retry:
        ib.reqMarketDataType(data_type)
        for cusip, contract in retry.items():
            subscriptions[cusip] = stream_contract(ib, contract, quotes[cusip])

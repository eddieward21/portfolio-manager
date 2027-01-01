"""Reconstruct end-of-day balances. Never infer coverage before first evidence."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import yfinance
from dateutil.relativedelta import relativedelta
from exchange_calendars import get_calendar

from .integrations import plaid
from .market_calendar import market_close
from .management.commands.sync_plaid_trades import (
    EXTERNAL_CASH, optional_decimal, transaction_kind,
)
from .models import InvestmentTransaction
from .telemetry import report

DAY = timedelta(days=1)
ZERO = Decimal(0)
K = InvestmentTransaction.Kind


class Review(Exception):
    """Only fixed, user-safe messages belong here."""


def number(value):
    result = optional_decimal(value)
    if result is None:
        raise Review("Missing amount or quantity")
    return result


def usd(item):
    if item.get("iso_currency_code") != "USD" or item.get("unofficial_currency_code"):
        raise Review("Missing or unsupported currency")


def read_events(rows, securities):
    events = defaultdict(list)
    canceled = set()
    originals = {r["investment_transaction_id"] for r in rows if r["type"] != "cancel"}
    for row in rows:
        if row["type"] == "cancel":
            target = row.get("cancel_transaction_id")
            if target not in originals or target in canceled:
                raise Review("Unmatched cancellation")
            canceled.add(target)
    for row in rows:
        if row["type"] == "cancel" or row["investment_transaction_id"] in canceled:
            continue
        usd(row)
        kind = transaction_kind(row)
        sid = row.get("security_id")
        amount = -number(row.get("amount"))
        quantity = ZERO
        if kind in (K.BUY, K.SELL):
            quantity = abs(number(row.get("quantity"))) * (1 if kind == K.BUY else -1)
            if not quantity or not sid or amount * quantity >= 0:
                raise Review("Ambiguous trade")
        elif kind == K.TRANSFER:
            subtype = row["subtype"]
            if (sid and securities.get(sid, {}).get("type") != "cash"
                    or not amount or subtype not in EXTERNAL_CASH
                    or subtype in ("deposit", "contribution") and amount < 0
                    or subtype in ("withdrawal", "distribution") and amount > 0):
                raise Review("Unresolved transfer")
        elif kind not in (K.DIVIDEND, K.INTEREST, K.FEE) or row.get("quantity"):
            raise Review("Unresolved activity or corporate action")
        events[date.fromisoformat(row["date"])].append((kind, sid, quantity, amount))
    return events


def prices(details, start, end):
    report("history", "Processing")
    usd(details)
    symbol = details.get("ticker_symbol")
    crypto = details.get("type") == "cryptocurrency"
    if not symbol or details.get("type") not in ("equity", "etf", "mutual fund", "cryptocurrency"):
        raise Review("Missing symbol or unsupported instrument")
    symbol = symbol.replace(".", "-")
    if crypto and not symbol.endswith("-USD"):
        symbol += "-USD"
    ticker = yfinance.Ticker(symbol)
    data = ticker.history(start=start - 10 * DAY, end=end + DAY, interval="1d",
                          auto_adjust=False, actions=True, raise_errors=True)
    if data.empty or ticker.history_metadata.get("currency") != "USD":
        raise Review("Missing USD price history")
    close, splits = {}, {}
    scale = Decimal(1)
    # Yahoo Close is split-adjusted. Restore prices in each day's share units.
    for stamp, row in data.sort_index(ascending=False).iterrows():
        day = stamp.date()
        if day > end:
            continue
        price = number(row["Close"])
        if price <= 0:
            raise Review("Invalid closing price")
        close[day] = price * scale
        ratio = number(row["Stock Splits"])
        if ratio:
            if ratio <= 0:
                raise Review("Invalid split")
            splits[day] = ratio
            scale *= ratio
    return close, splits, crypto


class CurrentOnly(Review):
    """The snapshot worker can track this account without backfilling history."""


class Estimates(dict):
    def __init__(self):
        super().__init__()
        self.hourly = {}


def hourly_estimate(symbol, day):
    """Use a traded bar near the end of the same regular session."""
    cutoff = market_close(day)
    if cutoff:
        try:
            ticker = yfinance.Ticker(symbol.replace(".", "-"))
            bars = ticker.history(start=day, end=day + DAY, interval="1h", prepost=False,
                                  auto_adjust=False, actions=True, raise_errors=True)
            if ticker.history_metadata.get("currency") == "USD" and not bars["Stock Splits"].any():
                for stamp, row in bars.sort_index(ascending=False).iterrows():
                    if cutoff - timedelta(minutes=90) <= stamp < cutoff and row["Volume"] > 0:
                        value = number(row["Close"])
                        if value > 0:
                            return value
        except Exception as exc:
            report("history", "Hourly data unavailable", error=exc)
    raise Review(f"Missing required closing price for {symbol} on {day}")


class ReplayMismatch(Review):
    pass


def validate_forward(cash, positions, events, quotes, history, end, current):
    """Replay from before the first event through the live holdings date."""
    quantities = positions.copy()
    day = min(history)
    while day <= end:
        for sid in quantities:
            quantities[sid] *= quotes[sid][1].get(day, Decimal(1))
        for _, sid, change, amount in events[day]:
            cash += amount
            if change:
                quantities[sid] += change
        if day == end:
            expected_cash, expected = current
        else:
            _, expected_cash, _, lines = history[day]
            expected = {sid: line[0] for sid, line in lines.items()}
        if abs(cash - expected_cash) > Decimal("0.01"):
            raise ReplayMismatch(f"Cash mismatch on {day}")
        for sid in quantities.keys() | expected.keys():
            if abs(quantities.get(sid, ZERO) - expected.get(sid, ZERO)) > Decimal("0.00000001"):
                raise ReplayMismatch(f"Quantity mismatch on {day}")
        day += DAY


def reconstruct(account, holdings, rows, securities, start, end, quotes, sessions):
    usd(account["balances"])
    events = read_events(rows, securities)
    if not events:
        raise CurrentOnly("No usable transactions in the requested period")
    if min(events) < start or max(events) > end:
        raise Review("No usable activity window")
    first = min(events)
    if first == end:
        raise CurrentOnly("Activity starts today. No completed days to reconstruct")
    cash = number(account["balances"]["current"])
    positions = defaultdict(Decimal)
    reported_cash = None
    for holding in holdings:
        usd(holding)
        sid = holding["security_id"]
        value = number(holding["institution_value"])
        if securities[sid]["type"] == "cash":
            reported_cash = (reported_cash or ZERO) + value
        else:
            positions[sid] += number(holding["quantity"])
            cash -= value
    if reported_cash is not None and abs(reported_cash - cash) > Decimal("0.01"):
        raise Review("Cash does not match account total")
    symbols = set(positions) | {s for group in events.values() for _, s, q, _ in group if q}
    for sid in symbols:
        if sid not in quotes:
            quotes[sid] = prices(securities[sid], start, end)
    current = cash, positions.copy()
    history = Estimates()
    day = end
    while day >= first:
        if cash < Decimal("-0.01") or any(q < 0 for q in positions.values()):
            raise Review("Negative reconstructed cash or quantity")
        flow = sum((v for k, _, _, v in events[day] if k == K.TRANSFER), ZERO)
        if day < end:
            lines = {}
            for sid, qty in positions.items():
                if qty:
                    close, _, crypto = quotes[sid]
                    asof = day if crypto else sessions[day]
                    price = close.get(asof)
                    if price is None:
                        symbol = securities[sid].get("ticker_symbol") or "unknown symbol"
                        if (crypto or symbol == "unknown symbol" or not close
                                or not min(close) < asof < max(close) or quotes[sid][1]
                                or securities[sid]["type"] not in ("equity", "etf")):
                            raise Review(f"Missing required closing price for {symbol} on {asof}")
                        key = f"{symbol} on {asof}"
                        if key not in history.hourly:
                            history.hourly[key] = hourly_estimate(symbol, asof)
                        price = history.hourly[key]
                    lines[sid] = (qty, price, asof)
            total = cash + sum(q * p for q, p, _ in lines.values())
            history[day] = (total, cash, flow, lines)
        for _, sid, change, amount in events[day]:
            cash -= amount
            if change:
                positions[sid] -= change
        for sid in symbols:
            ratio = quotes[sid][1].get(day)
            if ratio:
                positions[sid] /= ratio
        day -= DAY
    if any(q < 0 for q in positions.values()):
        raise Review("Invalid inferred opening quantity")
    if cash < Decimal("-0.01"):
        if all(kind == K.SELL and securities[sid]["type"] == "cryptocurrency"
               for group in events.values() for kind, sid, _, _ in group):
            raise CurrentOnly(f"Crypto sales imply a USD {-cash:.2f} opening cash shortfall. Check transfers")
        raise Review("Invalid inferred opening balance")
    validate_forward(cash, positions, events, quotes, history, end, current)
    return history


def collect(token, end, excluded=()):
    start = end - relativedelta(years=2)
    stamp = plaid.investments_last_updated_at(token)
    payload = plaid.fetch_holdings(token)
    accounts = {a["account_id"]: a for a in payload["accounts"] if a["type"] == "investment"}
    for key in excluded:
        accounts.pop(key, None)
    if not accounts:
        raise Review("Waiting for investment accounts")
    rows, securities, covered = plaid.fetch_investment_transactions(token, start, end, list(accounts))
    if any(r["account_id"] not in accounts for r in rows):
        raise Review("Incomplete account coverage")
    if not stamp or stamp != plaid.investments_last_updated_at(token):
        raise Review("Waiting for a stable Plaid refresh")
    securities.update({s["security_id"]: s for s in payload["securities"]})
    calendar = get_calendar("XNYS")
    sessions = {}
    day = start
    while day < end:
        sessions[day] = calendar.date_to_session(day.isoformat(), direction="previous").date()
        day += DAY
    quotes, results = {}, {}
    for key, account in accounts.items():
        holdings = [h for h in payload["holdings"] if h["account_id"] == key]
        activity = [r for r in rows if r["account_id"] == key]
        try:
            if key not in covered:
                raise Review("Incomplete account coverage")
            results[key] = reconstruct(account, holdings, activity, securities, start, end, quotes, sessions)
        except Review as exc:
            results[key] = exc
        except Exception as exc:
            report("history", "Account unavailable", error=exc)
            results[key] = Review("Account data unavailable")
    return accounts, rows, securities, results, sessions

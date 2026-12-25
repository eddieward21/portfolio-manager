"""Reconstruct end-of-day balances. Never infer coverage before first evidence."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import yfinance
from dateutil.relativedelta import relativedelta
from exchange_calendars import get_calendar

from .integrations import plaid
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


def reconstruct(account, holdings, rows, securities, start, end, quotes, sessions):
    usd(account["balances"])
    events = read_events(rows, securities)
    if not events or min(events) < start or max(events) > end:
        raise Review("No usable activity window")
    first = min(events)
    if first > end - timedelta(days=30):
        raise Review("Only recent activity available")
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
    history = {}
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
                    if asof not in close:
                        raise Review("Missing required closing price")
                    lines[sid] = (qty, close[asof], asof)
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
    if cash < Decimal("-0.01") or any(q < 0 for q in positions.values()):
        raise Review("Invalid inferred opening balance")
    return history


def collect(token, end):
    start = end - relativedelta(years=2)
    stamp = plaid.investments_last_updated_at(token)
    payload = plaid.fetch_holdings(token)
    accounts = {a["account_id"]: a for a in payload["accounts"] if a["type"] == "investment"}
    if not accounts:
        raise Review("Waiting for investment accounts")
    rows, securities, covered = plaid.fetch_investment_transactions(token, start, end, list(accounts))
    if not accounts.keys() <= covered or any(r["account_id"] not in accounts for r in rows):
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
        results[key] = reconstruct(account, holdings, activity, securities, start, end, quotes, sessions)
    return accounts, rows, securities, results, sessions

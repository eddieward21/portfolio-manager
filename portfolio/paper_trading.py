"""Local USD cash simulator. Never sends an order to a broker."""
from datetime import time
from decimal import Decimal
from uuid import uuid4

from django.core.cache import caches
from django.db import transaction
from django.utils import timezone

from .integrations.ibkr_equities import FRESH_SECONDS
from .market_calendar import NEW_YORK, market_close
from .models import BrokerConnection, HoldingSnapshot, Security
from .paper_actions import apply_actions
from .portfolio_scope import paper_accounts

CAPITAL = Decimal("1000000.00")
PAPER = BrokerConnection.Provider.PAPER
ZERO = Decimal(0)


def session_open(now):
    local = now.astimezone(NEW_YORK)
    close = market_close(local.date())
    return bool(close and local.time() >= time(9, 30) and now < close)


def demand_key(account_id):
    return f"paper:ticket:{account_id}"


def quote_key(symbol):
    return f"paper:quote:{symbol}"


def live_quote(symbol, now):
    quote = caches["market_data"].get(quote_key(symbol))
    if not quote or quote["status"] != "live" or not session_open(now):
        return None
    if not 0 <= now.timestamp() - quote["received"] <= FRESH_SECONDS:
        return None
    if not ZERO < quote["bid"] <= quote["ask"] < Decimal("1e14"):
        return None
    return quote


@transaction.atomic
def open_account(user, reset_id=None):
    link, _ = BrokerConnection.objects.select_for_update().get_or_create(
        owner=user, provider=PAPER, provider_connection_id=f"paper-{user.pk}",
        defaults={"institution_name": "Paper trading"},
    )
    if link.status != BrokerConnection.Status.ACTIVE:
        raise ValueError("Paper trading is disabled.")
    current = link.accounts.select_for_update().filter(is_active=True).first()
    if reset_id is not None:
        if not current or current.pk != reset_id:
            raise ValueError("Paper account changed. Reload before resetting.")
        # Archive rather than erase fills. A stale ticket cannot trade the new account.
        current.is_active = False
        current.save(update_fields=["is_active"])
    elif current:
        return current
    account = link.accounts.create(provider_account_id=str(uuid4()), name="Simulated USD cash")
    now = timezone.now()
    account.valuations.create(
        valuation_date=now.astimezone(NEW_YORK).date(), observed_at=now,
        net_equity=CAPITAL, cash_value=CAPITAL, net_external_flow=ZERO,
    )
    return account


def _mark(account, now, fill=None, actions=None):
    """Called with the account locked. Carry the last mark when a quote is unavailable."""
    day = now.astimezone(NEW_YORK).date()
    last = account.valuations.latest("valuation_date")
    if last.valuation_date > day:
        raise ValueError("Valuation date is ahead of the trading session.")
    close = market_close(day)
    closed = bool(close and now >= close)
    if not fill and last.valuation_date == day and (last.is_close_snapshot or not (session_open(now) or closed)):
        return
    cash = last.cash_value
    positions = {h.security_id: h for h in last.holdings.select_related("security")}
    if fill:
        existing = positions.get(fill.security_id)
        if existing and existing.price_as_of != day:
            raise ValueError("Waiting for the first split-checked mark of the day.")
        cash += fill.cash_amount
        if cash < 0:
            raise ValueError("Insufficient paper cash.")
        h = positions.setdefault(fill.security_id, HoldingSnapshot(security=fill.security, quantity=0))
        h.quantity += fill.quantity if fill.kind == "buy" else -fill.quantity
        if h.quantity < 0:
            raise ValueError("Cannot sell more shares than held.")
        if not h.quantity:
            del positions[fill.security_id]

    updated = False
    for h in positions.values():
        q = live_quote(h.security.ticker, now)
        if q and str(q["conid"]) == h.security.provider_security_id:
            if h.price_as_of and h.price_as_of < day:
                key = (h.security.ticker, h.price_as_of, day)
                if actions is None or key not in actions:
                    continue
                cash += apply_actions(account, h, actions[key])
            updated = True
            h.unit_price = (q["bid"] + q["ask"]) / 2
            h.price_as_of = day
        elif fill and h.security_id == fill.security_id:
            raise ValueError("Quote changed. Refresh the ticket.")
        h.market_value = h.quantity * h.unit_price

    if not fill and not updated and last.valuation_date == day and not closed:
        return
    nav = cash + sum(h.market_value for h in positions.values())
    # Only write today's row. Historical snapshots remain immutable.
    valuation, _ = account.valuations.update_or_create(
        valuation_date=day, defaults=dict(
            observed_at=now, net_equity=nav, cash_value=cash, net_external_flow=ZERO,
            is_close_snapshot=closed, market_session=day if closed else None,
        ),
    )
    valuation.holdings.all().delete()
    HoldingSnapshot.objects.bulk_create([
        HoldingSnapshot(valuation=valuation, security_id=h.security_id, quantity=h.quantity,
                        unit_price=h.unit_price, market_value=h.market_value, price_as_of=h.price_as_of)
        for h in positions.values()
    ])


@transaction.atomic
def mark_account(pk, actions=None):
    account = paper_accounts().select_for_update(of=("self",)).filter(pk=pk).first()
    if account:
        _mark(account, timezone.now(), actions=actions)


@transaction.atomic
def execute(user, account_id, symbol, side, quantity, request_id):
    account = paper_accounts().select_for_update(of=("self",)).filter(
        connection__owner=user, pk=account_id,
    ).first()
    if not account:
        raise ValueError("Paper account changed. Reload the dashboard.")
    if side not in ("buy", "sell") or not isinstance(quantity, int) or quantity <= 0:
        raise ValueError("Choose buy or sell and a positive whole share quantity.")
    if account.transactions.filter(provider_transaction_id=str(request_id)).exists():
        raise ValueError("This order has already been filled.")
    now = timezone.now()
    q = live_quote(symbol, now)
    if not q:
        raise ValueError("A fresh live IBKR quote during the regular session is required.")
    security, _ = Security.objects.get_or_create(
        provider=PAPER, provider_security_id=str(q["conid"]),
        defaults=dict(ticker=symbol, name=q["name"], asset_type=q["asset"], sector=q["sector"]),
    )
    if security.ticker != symbol or security.asset_type not in ("equity", "etf") or security.currency != "USD":
        raise ValueError("Instrument unavailable.")
    price = q["ask"] if side == "buy" else q["bid"]
    amount = price * quantity
    if amount >= Decimal("1e14"):
        raise ValueError("Order value is too large.")
    fill = account.transactions.create(
        provider_transaction_id=str(request_id), trade_date=now.astimezone(NEW_YORK).date(),
        security=security, kind=side, quantity=quantity, unit_price=price,
        cash_amount=-amount if side == "buy" else amount, fees=0, currency="USD",
        raw_payload={"source": "IBKR simulated", "at": now.isoformat(), "quote": q["received"]},
    )
    _mark(account, now, fill)
    return fill


def stale_symbols(valuation):
    now = timezone.now()
    return [h.security.ticker for h in valuation.holdings.select_related("security")
            if h.price_as_of != now.astimezone(NEW_YORK).date() or not live_quote(h.security.ticker, now)]


def summary(valuation):
    """Average-cost P&L, in USD, since the current paper account was funded."""
    positions = {}
    for trade in valuation.account.transactions.order_by("pk"):
        qty, cost = positions.get(trade.security_id, (ZERO, ZERO))
        if trade.kind == "buy":
            qty, cost = qty + trade.quantity, cost - trade.cash_amount
        elif trade.kind == "split":
            qty += trade.quantity
        elif trade.kind == "sell":
            cost = cost * (qty - trade.quantity) / qty
            qty -= trade.quantity
        positions[trade.security_id] = qty, cost
    invested = valuation.net_equity - valuation.cash_value
    unrealized = invested - sum(cost for qty, cost in positions.values())
    return dict(stale=stale_symbols(valuation), total=valuation.net_equity - CAPITAL, cash=valuation.cash_value, invested=invested, unrealized=unrealized,
                realized=valuation.net_equity - CAPITAL - unrealized)

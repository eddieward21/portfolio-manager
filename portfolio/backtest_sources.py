from collections import Counter
from decimal import Decimal

from django.db.models import Prefetch
from django.utils import timezone

from .market_calendar import NEW_YORK
from .models import AccountValuation, HoldingSnapshot


def portfolio_sources(user):
    """Only complete, long-only USD snapshots. Include net equity and normalized weights."""
    today = timezone.localdate(timezone=NEW_YORK)
    combined_value = Decimal(0)
    rows = AccountValuation.objects.filter(
        account__connection__owner=user, account__connection__status="active",
        account__connection__provider__in=("plaid", "paper"), account__is_active=True,
        account__currency="USD", net_equity__gt=0,
    ).select_related("account__connection").prefetch_related(Prefetch(
        "holdings", queryset=HoldingSnapshot.objects.select_related("security")
    )).order_by("-valuation_date", "-pk")
    current, paper, history = [], [], []
    seen, combined = set(), Counter()
    for row in rows.iterator(chunk_size=100):
        amounts = Counter()
        sectors = {}
        for h in row.holdings.all():
            if not h.market_value:
                continue
            ticker = "Cash" if h.security.asset_type == "cash" else h.security.ticker.strip().upper()
            if ticker and h.security.asset_type == "cryptocurrency" and not ticker.endswith("-USD"):
                ticker += "-USD"
            if not ticker or h.market_value < 0 or h.security.currency != "USD":
                break
            if h.security.sector:
                sectors[ticker] = h.security.sector
            amounts[ticker] += h.market_value
        else:
            if "Cash" not in amounts and row.cash_value:
                amounts["Cash"] = row.cash_value
            total = sum(amounts.values())
            if total <= 0 or min(amounts.values()) < 0 or abs(total - row.net_equity) > Decimal("0.01"):
                continue
            live = row.account.connection.provider == "plaid"
            item = dict(name=f"{row.account} · {row.valuation_date}", weights=normalize(amounts),
                        sectors=sectors, capital=row.net_equity, key=row.pk if live else row.account_id)
            if live:
                history.append(dict(item, account_id=row.account_id, account_name=str(row.account),
                                    session=row.market_session, status=row.status))
                if row.valuation_date != today:
                    continue
                item = dict(item, key=row.account_id)
            if row.account_id not in seen:
                seen.add(row.account_id)
                (current if live else paper).append(item)
                if live:
                    combined_value += row.net_equity
                    combined.update(amounts)
    if len(current) > 1:
        current.insert(0, dict(name=f"Combined · {today}", weights=normalize(combined),
                               sectors={s: v for item in current for s, v in item["sectors"].items()},
                               capital=combined_value, key="combined"))
    return [current, paper, history]


def normalize(amounts):
    total = sum(amounts.values())
    return {symbol: float(value / total * 100) for symbol, value in amounts.items()}

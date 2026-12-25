"""Apply cash dividends on ex-date and adjust overnight share counts for splits."""
from datetime import timedelta
from decimal import Decimal

import yfinance as yf


def fetch_actions(symbol, since, day):
    ticker = yf.Ticker(symbol)
    rows = ticker.history(start=since + timedelta(days=1), end=day + timedelta(days=1),
                          auto_adjust=False, actions=True, timeout=10, raise_errors=True)
    if rows.empty or ticker.history_metadata.get("currency") != "USD" or rows.index[-1].date() != day:
        raise ValueError("Current corporate actions unavailable")
    actions = []
    for stamp, row in rows.iterrows():
        split = Decimal(str(row["Stock Splits"]))
        dividend = Decimal(str(row["Dividends"]))
        if not all(x.is_finite() and x >= 0 for x in (split, dividend)):
            raise ValueError("Invalid corporate action")
        if split or dividend:
            actions.append((stamp.date(), split, dividend))
    return actions


def apply_actions(account, holding, actions):
    cash = Decimal(0)
    for date, split, dividend in actions:
        key = f"{holding.security_id}:{date}"
        if split:
            new_quantity = (holding.quantity * split).quantize(Decimal("0.0000000001"))
            account.transactions.create(
                provider_transaction_id=f"split:{key}", security=holding.security, trade_date=date,
                kind="split", quantity=new_quantity - holding.quantity, currency="USD", cash_amount=0,
            )
            holding.quantity = new_quantity
            holding.unit_price /= split
        if dividend:
            amount = (holding.quantity * dividend).quantize(Decimal("0.000001"))
            account.transactions.create(
                provider_transaction_id=f"div:{key}", security=holding.security, trade_date=date,
                kind="dividend", unit_price=dividend, currency="USD", cash_amount=amount,
            )
            cash += amount
    return cash

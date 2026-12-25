"""Normalize Yahoo Finance data for the Research table."""

import logging
import re
from datetime import timedelta, timezone as datetime_timezone
from math import isfinite, sqrt
from statistics import mean, stdev
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import yfinance as yf
from django.utils import timezone
from django.utils.dateparse import parse_datetime

logger = logging.getLogger(__name__)
NEW_YORK = ZoneInfo("America/New_York")


def _read(symbol, operation, loader):
    try:
        return loader()
    except Exception as exc:
        logger.warning("Yahoo %s failed for %s (%s)", operation, symbol, type(exc).__name__)
        return None


def fetch_company_news(symbol):
    items = _read(symbol, "news", lambda: yf.Ticker(symbol).get_news(count=30))
    if items is None:
        return None

    now = timezone.now()
    cutoff = now - timedelta(days=7)
    articles = []
    seen_urls = set()

    for item in items:
        content = item.get("content") or {}
        title = content.get("title")
        url = (content.get("canonicalUrl") or {}).get("url") or (
            content.get("clickThroughUrl") or {}
        ).get("url")
        if not title or not url or url in seen_urls:
            continue

        try:
            published_at = parse_datetime(content.get("pubDate") or "")
            link = urlsplit(url)
        except (TypeError, ValueError):
            continue
        if not published_at or timezone.is_naive(published_at) or not cutoff <= published_at <= now:
            continue
        if link.scheme not in {"http", "https"} or not link.hostname:
            continue

        seen_urls.add(url)
        articles.append({
            "title": title,
            "url": url,
            "publisher": (content.get("provider") or {}).get("displayName") or "",
            "published_at": published_at.astimezone(datetime_timezone.utc).isoformat(),
        })

    return sorted(articles, key=lambda article: article["published_at"], reverse=True)


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None


def _positive(value):
    number = _number(value)
    return number if number is not None and number > 0 else None


def _year_before(day):
    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return day.replace(year=day.year - 1, day=28)


def _statement_columns(frame):
    if frame is None or frame.empty:
        return []
    return [(period.date(), column) for period, column in
            frame.sort_index(axis=1, ascending=False).items()]


def _price_metrics(history, quote):
    result = {"price": _positive(quote), "price_source": "Latest Yahoo price"}
    if history is None or history.empty:
        return result

    exchange_zone = history.index.tz or NEW_YORK
    today = timezone.localdate(timezone=exchange_zone)
    completed = [
        (stamp.date(), row)
        for stamp, row in history.sort_index().iterrows()
        if stamp.date() < today
    ]
    if not completed:
        return result

    last_date, last_row = completed[-1]
    close = _positive(last_row.get("Close"))
    result["last_close_date"] = last_date
    if result["price"] is None:
        result["price"] = close
        result["price_source"] = "Latest daily close"

    adjusted = [_positive(row.get("Adj Close")) for _, row in completed[-31:]]
    if len(adjusted) == 31 and all(value is not None for value in adjusted):
        daily_returns = [end / start - 1 for start, end in zip(adjusted, adjusted[1:])]
        result["volatility"] = stdev(daily_returns) * sqrt(252)

    closes = [_positive(row.get("Close")) for _, row in completed[-200:]]
    if len(closes) == 200 and all(value is not None for value in closes) and result["price"] is not None:
        result["moving_average_delta"] = result["price"] / mean(closes) - 1

    cutoff = _year_before(last_date)
    if result["price"] is not None and completed[0][0] <= cutoff:
        dividends = [_number(row.get("Dividends")) for day, row in completed if day > cutoff]
        if all(amount is not None for amount in dividends):
            result["dividend_yield"] = sum(dividends) / result["price"]
    return result


def _financial_metrics(quarterly, trailing, balance):
    result = {}
    quarters = _statement_columns(quarterly)
    if quarters:
        day, current = quarters[0]
        result["revenue_date"] = day
        year_ago = _year_before(day)
        prior = next((column for prior_day, column in quarters[1:]
                      if abs((prior_day - year_ago).days) <= 14), None)
        revenue = _number(current.get("TotalRevenue"))
        previous_revenue = _positive(prior.get("TotalRevenue")) if prior is not None else None
        if revenue is not None and previous_revenue is not None:
            result["revenue_growth"] = revenue / previous_revenue - 1

    income = _statement_columns(trailing)
    if income:
        result["income_date"], statement = income[0]
        result["net_income"] = _number(statement.get("NetIncome"))
        result["eps"] = _number(statement.get("DilutedEPS"))
        revenue = _positive(statement.get("TotalRevenue"))
        operating_income = _number(statement.get("OperatingIncome"))
        if revenue is not None and operating_income is not None:
            result["operating_margin"] = operating_income / revenue

    balances = _statement_columns(balance)
    if balances:
        result["balance_date"], statement = balances[0]
        result["assets"] = _number(statement.get("TotalAssets"))
        result["liabilities"] = _number(statement.get("TotalLiabilitiesNetMinorityInterest"))

    return result


def search_companies(query):
    quotes = _read(query, "company search", lambda: yf.Search(
        query, max_results=10, news_count=0, raise_errors=True,
    ).quotes)
    if quotes is None:
        return None

    matches = {}
    for quote in quotes:
        symbol = quote.get("symbol", "")
        if quote.get("quoteType") != "EQUITY" or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9.-]{0,19}", symbol
        ):
            continue
        matches.setdefault(symbol, {
            "ticker": symbol,
            "name": quote.get("longname") or quote.get("shortname") or symbol,
            "exchange": quote.get("exchDisp") or quote.get("exchange") or "",
        })
    return list(matches.values())[:10]


def fetch_stock_research(symbol):
    ticker = yf.Ticker(symbol)
    history = _read(symbol, "history", lambda: ticker.history(
        period="2y", interval="1d", auto_adjust=False, actions=True,
        timeout=8, raise_errors=True,
    ))
    quote = _read(symbol, "quote", lambda: ticker.fast_info["last_price"])
    info = _read(symbol, "currency metadata", ticker.get_info) or {}
    quarterly = _read(symbol, "quarterly income", lambda: ticker.get_income_stmt(freq="quarterly"))
    trailing = _read(symbol, "trailing income", lambda: ticker.get_income_stmt(freq="trailing"))
    balance = _read(symbol, "quarterly balance sheet", lambda: ticker.get_balance_sheet(freq="quarterly"))

    financials = _financial_metrics(quarterly, trailing, balance)
    # Yahoo can omit lines from its statements but publish equivalent statistics.
    for target, summary_key in (
        ("revenue_growth", "revenueGrowth"),
        ("eps", "trailingEps"),
        ("operating_margin", "operatingMargins"),
    ):
        if financials.get(target) is None:
            financials[target] = _number(info.get(summary_key))

    return {
        **_price_metrics(history, quote),
        **financials,
        "company_name": info.get("longName") or info.get("shortName"),
        "sector": (info.get("sector") or "").strip() or "Unclassified",
        "industry": info.get("industry"),
        "trading_currency": info.get("currency"),
        "reporting_currency": info.get("financialCurrency"),
    }

CHART_RANGES = ("1D", "1W", "1M", "1Y", "3Y", "5Y")


def _closing_prices(frame):
    if frame is None or frame.empty or "Close" not in frame:
        return []
    prices = []
    for stamp, raw in frame["Close"].sort_index().items():
        price = _positive(raw)
        if price is not None:
            prices.append((stamp, price))
    return prices


def _intraday_bars(frame, points):
    """Keep close-only history usable when the feed omits OHLC or volume."""
    bars = []
    for stamp, price in points:
        row = frame.loc[stamp]
        opening, high, low = (_positive(row.get(field)) for field in ("Open", "High", "Low"))
        volume = _number(row.get("Volume"))
        if not (opening and high and low and low <= min(opening, price) <= max(opening, price) <= high):
            return []
        bars.append({"time": round(stamp.timestamp() * 1000), "open": opening, "high": high,
                     "low": low, "close": price, "volume": volume if volume is not None and volume >= 0 else None})
    return bars


def fetch_price_chart(symbol, chart_range):
    ticker = yf.Ticker(symbol)

    def frame(**options):
        return _read(symbol, "price chart", lambda: ticker.history(
            auto_adjust=False, prepost=False, actions=False, timeout=8,
            raise_errors=True, **options,
        ))

    def history(**options):
        return _closing_prices(frame(**options))

    intraday = {}
    if chart_range == "1D":
        candles = frame(period="5d", interval="5m")
        if candles is not None and not candles.empty:
            candles = candles[~candles.index.duplicated(keep="last")]
        recent = _closing_prices(candles)
        if not recent:
            return None
        session = recent[-1][0].date()
        points = [(stamp, price) for stamp, price in recent if stamp.date() == session]
        daily = history(period="1mo", interval="1d")
        previous = [point for point in daily if point[0].date() < session]
        baseline = previous[-1] if previous else None
        intraday = {
            "bars": _intraday_bars(candles, points),
            "warmup": [price for stamp, price in recent if stamp.date() < session][-199:],
            "previous_close": baseline[1] if baseline else None,
        }
    else:
        today = timezone.localdate(timezone=NEW_YORK)
        years = {"1Y": 1, "3Y": 3, "5Y": 5}
        calendar_days = {"1W": 7, "1M": 30}

        def start_for(end):
            if chart_range in calendar_days:
                return end - timedelta(days=calendar_days[chart_range])
            years_ago = end.year - years[chart_range]
            try:
                return end.replace(year=years_ago)
            except ValueError:
                return end.replace(year=years_ago, day=28)

        daily = history(
            start=(start_for(today) - timedelta(days=14)).isoformat(),
            end=(today + timedelta(days=1)).isoformat(),
            interval="1d",
        )
        if not daily:
            return None
        cutoff = start_for(daily[-1][0].date())
        previous = [i for i, (stamp, _) in enumerate(daily) if stamp.date() <= cutoff]
        points = daily[previous[-1] if previous else 0:]
        baseline = points[0] if len(points) >= 2 else None

    metadata = _read(symbol, "chart currency", ticker.get_history_metadata) or {}
    currency = metadata.get("currency")
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha():
        currency = None
    else:
        currency = currency.upper()

    latest = points[-1][1]
    change = latest - baseline[1] if baseline else None
    label_format = "%H:%M %Z" if chart_range == "1D" else "%b %d, %Y"
    return {
        **intraday, "symbol": symbol, "range": chart_range, "currency": currency,
        "latest": latest, "change": change,
        "change_percent": change / baseline[1] if baseline else None,
        "baseline_date": baseline[0].date().isoformat() if baseline else None,
        "last_date": points[-1][0].date().isoformat(),
        "first_label": points[0][0].strftime(label_format),
        "last_label": points[-1][0].strftime(label_format),
        "points": [{"time": round(stamp.timestamp() * 1000), "price": price}
                   for stamp, price in points],
    }


def fetch_risk_prices(symbol, start, end):
    ticker = yf.Ticker(symbol)
    frame = ticker.history(
        start=start.isoformat(), end=(end + timedelta(days=1)).isoformat(),
        interval="1d", auto_adjust=False, actions=False, timeout=12, raise_errors=True,
    )
    if frame.empty or ticker.history_metadata.get("currency") != "USD":
        raise ValueError("No USD price history")
    result = {}
    for stamp, row in frame.iterrows():
        day = stamp.date()
        close, adjusted = float(row["Close"]), float(row["Adj Close"])
        if (day in result or not start <= day <= end
                or not all(isfinite(v) and v > 0 for v in (close, adjusted))):
            raise ValueError(f"Invalid or duplicate price on {day}")
        result[day] = (close, adjusted)
    return result

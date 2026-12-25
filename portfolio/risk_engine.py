"""Read-only, current-weight US FF5 calibration. Returns and covariances are daily decimals."""
from collections import defaultdict

import numpy as np
from django.db.models import Count, Sum
from exchange_calendars import get_calendar

from .models import AccountValuation, BrokerageAccount, FactorReturn, HoldingSnapshot, SecurityPrice

FACTORS = ("market_excess", "size", "value", "profitability", "investment")
# Plaid's ETF label alone does not distinguish equities from bonds or managed futures.
US_EQUITY_ETFS = {"CWS", "SPYM"}
PAPER_EQUITY_ETFS = US_EQUITY_ETFS | {"SPY", "VOO", "IVV", "VTI", "QQQ", "IWM"}


def fit_factors(factors, returns, weights):
    """Rows are common sessions. Columns are FF5 plus RF, or securities in weight order."""
    data, assets, w = (np.asarray(x, dtype=float) for x in (factors, returns, weights))
    if (data.ndim != 2 or data.shape[1] != 6 or len(data) <= 6
            or w.ndim != 1 or assets.shape != (len(data), len(w))
            or not all(np.isfinite(x).all() for x in (data, assets, w))
            or (w < 0).any() or not np.isclose(w.sum(), 1)):
        raise ValueError("Expected aligned finite observations and normalized long-only weights")

    f = data[:, :5]
    excess = assets - data[:, 5:]
    design = np.column_stack((np.ones(len(f)), f))
    coefficients, _, rank, _ = np.linalg.lstsq(design, excess, rcond=None)
    if rank != design.shape[1]:
        raise ValueError("Factor history is rank deficient")
    alpha, beta = coefficients[0], coefficients[1:].T
    residuals = excess - design @ coefficients
    covariance = np.cov(f, rowvar=False)
    # Same sample denominator throughout so explained + residual = realized variance.
    residual_cov = np.atleast_2d(np.cov(residuals, rowvar=False))
    systematic = beta @ covariance @ beta.T
    exposure = w @ beta
    explained = float(exposure @ covariance @ exposure)
    specific = float(w @ residual_cov @ w)

    def summary(intercept, loading, variance, residual):
        total = max(0., float(variance + residual))
        return {
            "alpha": float(intercept), "loadings": dict(zip(FACTORS, loading.tolist())),
            "r_squared": float(np.clip(variance / total, 0, 1)) if total > 1e-24 else None,
            "factor_variance": float(variance), "residual_variance": float(residual),
            "annualized_volatility": (252 * total) ** 0.5,
            "annualized_residual_volatility": (252 * max(0., float(residual))) ** 0.5,
        }

    return {
        "fitted_daily": (data[:, 5] + w @ alpha + f @ exposure).tolist(),
        "residual_daily": (residuals @ w).tolist(),
        "factor_order": list(FACTORS),
        "factor_covariance": covariance.tolist(),
        "factor_correlation": np.corrcoef(f, rowvar=False).tolist(),
        "residual_covariance": residual_cov.tolist(),
        "asset_covariance": (systematic + residual_cov).tolist(),
        "portfolio": summary(w @ alpha, exposure, explained, specific),
        "positions": [
            dict(summary(alpha[i], beta[i], systematic[i, i], residual_cov[i, i]), weight=float(weight))
            for i, weight in enumerate(w)
        ],
    }


def calibrate_portfolio(user, days=252, account_id=None, *, provider="plaid"):
    """Model the covered equity allocation only. Matrix axes follow positions and factor_order."""
    if not user.is_authenticated or days not in (126, 252, 756):
        raise ValueError("Sign in and select 126, 252 or 756 trading days")
    accounts = BrokerageAccount.objects.filter(
        connection__owner=user, connection__provider=provider, connection__status="active", is_active=True,
    )
    if account_id is not None:
        accounts = accounts.filter(pk=account_id)
    ids = list(accounts.values_list("pk", flat=True))
    if not ids or accounts.exclude(currency="USD").exists():
        raise ValueError("Select active USD accounts")
    valuations = AccountValuation.objects.filter(account_id__in=ids)
    day = (valuations.values("valuation_date").annotate(n=Count("account_id", distinct=True))
           .filter(n=len(ids)).order_by("-valuation_date").values_list("valuation_date", flat=True).first())
    if not day:
        raise ValueError("No complete portfolio snapshot")
    valuations = valuations.filter(valuation_date=day)
    nav = float(valuations.aggregate(total=Sum("net_equity"))["total"])
    if nav <= 0:
        raise ValueError("Positive portfolio value required")

    factors = list(FactorReturn.objects.filter(session_date__lte=day).order_by("-session_date")
                   .values_list("session_date", *FACTORS, "risk_free")[:days])
    if len(factors) < days:
        raise ValueError("Insufficient factor history")
    factors.reverse()
    calendar = get_calendar("XNYS")
    sessions = calendar.sessions_in_range(factors[0][0].isoformat(), factors[-1][0].isoformat())
    if list(sessions.date) != [r[0] for r in factors]:
        raise ValueError("Missing or unexpected trading dates in factor history")
    dates = [calendar.previous_session(sessions[0]).date(), *sessions.date]

    holdings = (HoldingSnapshot.objects.filter(valuation__in=valuations)
                .select_related("security").order_by("security_id"))
    eligible_etfs = PAPER_EQUITY_ETFS if provider == "paper" else US_EQUITY_ETFS
    groups, excluded = {}, []
    for h in holdings:
        s = h.security
        if not h.market_value:
            continue
        if s.currency != "USD" or h.market_value < 0:
            raise ValueError("Only long USD positions supported")
        ticker = s.ticker.strip().upper()
        if not ticker or not (s.asset_type == "equity" or
                              (s.asset_type == "etf" and ticker in eligible_etfs)):
            excluded.append(dict(ticker=ticker, value=float(h.market_value), reason=s.asset_type or "unknown"))
            continue
        item = groups.setdefault(ticker, dict(ticker=ticker, value=0., ids=set()))
        item["value"] += float(h.market_value)
        item["ids"].add(s.pk)

    prices = defaultdict(dict)
    security_ids = [pk for item in groups.values() for pk in item["ids"]]
    rows = SecurityPrice.objects.filter(security_id__in=security_ids, session_date__range=(dates[0], day))
    for pk, stamp, price in rows.values_list("security_id", "session_date", "adjusted_close"):
        prices[pk][stamp] = price
    positions, returns = [], []
    for ticker, item in sorted(groups.items()):
        series = next((prices[pk] for pk in sorted(item.pop("ids"))
                       if all(d in prices[pk] for d in dates)), None)
        if series is None:
            excluded.append(dict(item, reason="Incomplete adjusted prices"))
            continue
        close = np.array([series[d] for d in dates])
        if not np.isfinite(close).all() or (close <= 0).any():
            raise ValueError(f"Invalid adjusted prices for {ticker}")
        returns.append(close[1:] / close[:-1] - 1)
        positions.append(item)
    if not positions:
        raise ValueError("No eligible holdings with complete price history")
    values = np.array([p["value"] for p in positions])
    result = fit_factors([row[1:] for row in factors], np.column_stack(returns), values / values.sum())
    for estimates, position in zip(result["positions"], positions):
        estimates.update(position)
    result.update(snapshot_date=day.isoformat(), start=dates[1].isoformat(), end=dates[-1].isoformat(),
                  observations=days, portfolio_value=nav, modeled_value=float(values.sum()),
                  coverage=float(values.sum() / nav), excluded=excluded)
    return result


def simulate_var(data, confidence, seed):
    """Bootstrap one-day USD P&L for the covered equity allocation."""
    if confidence not in (95, 99):
        raise ValueError("Unsupported confidence")
    rng = np.random.default_rng(seed)
    value = data["modeled_value"]
    pnl = value * (rng.choice(data["fitted_daily"], 10000)
                   + rng.choice(data["residual_daily"], 10000))
    pnl.sort()
    n = (100 - confidence) * 100
    cutoff = pnl[n - 1]
    extent = max(1., float(np.abs(pnl).max()))
    counts, edges = np.histogram(pnl, bins=50, range=(-extent, extent))
    tail, _ = np.histogram(pnl[:n], bins=edges)
    scale = 160 / counts.max()
    bars = [
        (10 * i, round(count * scale), round(red * scale))
        for i, (count, red) in enumerate(zip(counts, tail))
    ]
    return dict(loss=max(0., -cutoff), percent=100 * max(0., -cutoff) / value,
                shortfall=max(0., -pnl[:n].mean()), tail=100-confidence,
                bars=bars, marker=round(250 + 250 * cutoff / extent),
                extent=extent)


def var_budget(data, limit):
    """Stable 95% reference for this lookback, independent of interactive trials."""
    if limit is None:
        return None
    loss = simulate_var(data, 95, 1)["loss"]
    budget = data["portfolio_value"] * float(limit) / 100
    partial = abs(data["modeled_value"] - data["portfolio_value"]) > .005 or bool(data["excluded"])
    if loss >= budget:
        status = "Critical"
    elif loss >= .9 * budget:
        status = "Warning"
    else:
        status = "Partial" if partial else "Within"
    return dict(status=status, loss=loss, budget=budget, limit=limit, partial=partial)

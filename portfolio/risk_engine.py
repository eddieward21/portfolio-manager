"""Read-only, current-weight equity factor calibration. Returns and covariances are daily decimals."""
from collections import defaultdict

import numpy as np
from django.db.models import Count, Sum
from exchange_calendars import get_calendar

from .integrations.fama_french import INDUSTRIES
from .integrations.treasury import RATE_FIELDS
from .models import AccountValuation, BrokerageAccount, FactorReturn, HoldingSnapshot, SecurityPrice

FACTORS = ("market_excess", "size", "value", "profitability", "investment")
# Plaid's ETF label alone does not distinguish equities from bonds or managed futures.
US_EQUITY_ETFS = {"CWS", "SPYM"}
PAPER_EQUITY_ETFS = US_EQUITY_ETFS | {"SPY", "VOO", "IVV", "VTI", "QQQ", "IWM"}


def fit_factors(factors, returns, weights, names=FACTORS, *, cash_last=False):
    """Rows are common sessions. Columns are selected factors plus RF, or securities in weight order."""
    data, assets, w = (np.asarray(x, dtype=float) for x in (factors, returns, weights))
    width = len(names) + 1
    if (data.ndim != 2 or data.shape[1] != width or len(data) <= width
            or w.ndim != 1 or assets.shape != (len(data), len(w))
            or not all(np.isfinite(x).all() for x in (data, assets, w))
            or (w < 0).any() or not np.isclose(w.sum(), 1)):
        raise ValueError("Expected aligned finite observations and normalized long-only weights")

    f = data[:, :-1]
    # Fixed USD cash has zero P&L. Only equities use the risk-free return.
    rf = data[:, -1:]
    equity = np.ones(len(w))
    if cash_last:
        equity[-1] = 0
    excess = assets - rf * equity
    design = np.column_stack((np.ones(len(f)), f))
    coefficients, _, rank, _ = np.linalg.lstsq(design, excess, rcond=None)
    if rank != design.shape[1]:
        raise ValueError("Factor history is rank deficient")
    alpha, beta = coefficients[0], coefficients[1:].T
    residuals = excess - design @ coefficients
    covariance = np.atleast_2d(np.cov(f, rowvar=False))
    # Same sample denominator throughout so explained + residual = realized variance.
    residual_cov = np.atleast_2d(np.cov(residuals, rowvar=False))
    systematic = beta @ covariance @ beta.T
    exposure = w @ beta
    explained = float(exposure @ covariance @ exposure)
    specific = float(w @ residual_cov @ w)

    def summary(intercept, loading, variance, residual):
        total = max(0., float(variance + residual))
        return {
            "alpha": float(intercept), "loadings": dict(zip(names, loading.tolist())),
            "r_squared": float(np.clip(variance / total, 0, 1)) if total > 1e-24 else None,
            "factor_variance": float(variance), "residual_variance": float(residual),
            "annualized_volatility": (252 * total) ** 0.5,
            "annualized_residual_volatility": (252 * max(0., float(residual))) ** 0.5,
        }

    return {
        "fitted_daily": (rf[:, 0] * (w @ equity) + w @ alpha + f @ exposure).tolist(),
        "residual_daily": (residuals @ w).tolist(),
        "factor_order": list(names),
        "factor_covariance": covariance.tolist(),
        "factor_correlation": np.atleast_2d(np.corrcoef(f, rowvar=False)).tolist(),
        "residual_covariance": residual_cov.tolist(),
        "asset_covariance": (systematic + residual_cov).tolist(),
        "portfolio": summary(w @ alpha, exposure, explained, specific),
        "positions": [
            dict(summary(alpha[i], beta[i], systematic[i, i], residual_cov[i, i]), weight=float(weight))
            for i, weight in enumerate(w)
        ],
    }


def fit_pca(returns, weights, target=0.90):
    r = np.asarray(returns, dtype=float)
    if (r.ndim != 2 or len(r) < 3 or not r.shape[1]
            or not np.isfinite(r).all() or not 0 < target <= 1):
        raise ValueError("Invalid PCA inputs")
    x = r - r.mean(axis=0)
    _, s, vt = np.linalg.svd(x, full_matrices=False)
    rank = np.count_nonzero(s > max(x.shape) * np.finfo(float).eps * s[0])
    if not rank or s[0] < 1e-12:
        raise ValueError("No return variation")
    share = s[:rank] ** 2 / (s[:rank] ** 2).sum()
    k = min(rank, int(np.searchsorted(share.cumsum(), target)) + 1)
    if k + 1 >= len(r):
        raise ValueError("Use a longer window or lower variance target")
    axes = vt[:k].copy()
    # Orient each component so its largest absolute coefficient is positive.
    axes *= np.sign(axes[np.arange(k), abs(axes).argmax(axis=1)])[:, None]
    scores = (x @ axes.T) / (s[:k] / np.sqrt(len(r) - 1))
    names = tuple(f"PC{i + 1}" for i in range(k))
    # Zero offset keeps the regression in total-return units.
    result = fit_factors(np.column_stack((scores, np.zeros(len(r)))), r, weights, names)
    result.update(variance_shares=share.tolist(), retained_share=float(share[:k].sum()))
    return result


def factor_history(day, days, ff6, include_cash, industries, rates, capm, japan):
    ff6 = ff6 or rates or japan
    names = FACTORS + ("momentum",) if ff6 or industries else FACTORS
    if capm:
        if ff6 or industries or include_cash:
            raise ValueError("CAPM requires market-only calibration")
        names = ("market_excess",)
    if industries:
        names += INDUSTRIES
    if rates:
        names += RATE_FIELDS
    history = FactorReturn.objects.filter(session_date__lte=day)
    if japan:
        names += ("jp_market_excess",)
        latest = history.filter(jp_market_excess__isnull=False).order_by("-session_date").first()
        if not latest:
            raise ValueError("Japan market history unavailable. Run the risk data sync.")
        history = history.filter(session_date__lte=latest.session_date)
    factors = list(history.order_by("-session_date")
                   .values_list("session_date", *names, "risk_free")[:days])
    if len(factors) < days:
        raise ValueError("Insufficient factor history")
    if japan and any(row[-2] is None for row in factors):
        raise ValueError("Missing Japan market returns. Check the risk sync or choose FF6.")
    if (ff6 or industries) and any(row[1 + len(FACTORS)] is None for row in factors):
        raise ValueError("FF6 requires daily momentum for every session. Try FF5 or a shorter history.")
    if industries:
        if any(None in row[-4:-1] for row in factors):
            raise ValueError("Missing daily industry returns. Try FF6 or a shorter history.")
        # Each spread is industry return minus the total market return (Mkt-RF + RF).
        factors = [(*row[:-4], *(v - (row[1] + row[-1]) for v in row[-4:-1]), row[-1]) for row in factors]
    factors.reverse()
    calendar = get_calendar("XNYS")
    sessions = calendar.sessions_in_range(factors[0][0].isoformat(), factors[-1][0].isoformat())
    if list(sessions.date) != [r[0] for r in factors]:
        raise ValueError("Missing or unexpected trading dates in factor history")
    dates = [calendar.previous_session(sessions[0]).date(), *sessions.date]
    return names, factors, dates


def calibrate_portfolio(user, days=252, account_id=None, *, provider="plaid", ff6=False, include_cash=False,
                        industries=False, rates=False, capm=False, japan=False, pca_target=None):
    """Model holdings and optional fixed USD cash. Matrix axes follow positions and factor_order."""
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

    pca = pca_target is not None
    if pca:
        if ff6 or rates or japan or capm or industries:
            raise ValueError("PCA uses asset returns alone")
        include_cash = True
    else:
        names, factors, dates = factor_history(day, days, ff6, include_cash, industries, rates, capm, japan)

    holdings = (HoldingSnapshot.objects.filter(valuation__in=valuations)
                .select_related("security").order_by("security_id"))
    eligible_etfs = PAPER_EQUITY_ETFS if provider == "paper" else US_EQUITY_ETFS
    treasury_etfs = {"BIL", "TLT", "GOVT"} if rates else set()
    eligible_etfs = eligible_etfs | treasury_etfs
    if japan:
        eligible_etfs = eligible_etfs | {"JPY"}
    groups, excluded = {}, []
    cash = {}
    if include_cash:
        cash = dict(valuations.exclude(cash_value=None).values_list("pk", "cash_value"))
        if any(v < 0 for v in cash.values()):
            raise ValueError("Negative cash balances are unsupported")
    balances = defaultdict(float)
    for h in holdings:
        s = h.security
        if not h.market_value:
            continue
        if s.currency != "USD" or h.market_value < 0:
            raise ValueError("Only long USD positions supported")
        if include_cash and s.asset_type == "cash":
            balances[h.valuation_id] += float(h.market_value)
            continue
        ticker = s.ticker.strip().upper()
        if not ticker or not (s.asset_type == "equity" or
                              (pca and s.asset_type in ("etf", "cryptocurrency")) or
                              (s.asset_type == "etf" and ticker in eligible_etfs)):
            excluded.append(dict(ticker=ticker, value=float(h.market_value), reason=s.asset_type or "unknown"))
            continue
        item = groups.setdefault(ticker, dict(ticker=ticker, value=0., ids=set()))
        item["value"] += float(h.market_value)
        item["ids"].add(s.pk)

    prices = defaultdict(dict)
    security_ids = [pk for item in groups.values() for pk in item["ids"]]
    rows = SecurityPrice.objects.filter(security_id__in=security_ids, session_date__lte=day)
    if pca:
        latest = rows.order_by("-session_date").values_list("session_date", flat=True).first()
        if not latest:
            raise ValueError("No historical asset prices available")
        # Sample crypto on equity sessions so Monday includes the weekend move.
        calendar = get_calendar("XNYS")
        end = calendar.date_to_session(latest.isoformat(), direction="previous")
        dates = calendar.sessions_window(end, -(days + 1)).date
    rows = rows.filter(session_date__gte=dates[0])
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
    # Use explicit cash positions when present, otherwise the snapshot's cash balance.
    for pk, amount in cash.items():
        balances.setdefault(pk, float(amount))
    cash_total = sum(balances.values())
    equity_value = sum(p["value"] for p in positions if p["ticker"] not in treasury_etfs)
    if cash_total:
        positions.append(dict(ticker="CUR:USD", value=cash_total))
        returns.append(np.zeros(days))
    if not positions:
        raise ValueError("No eligible holdings with complete price history")
    values = np.array([p["value"] for p in positions])
    assets = np.column_stack(returns)
    if rates:
        # Filter after computing one-session returns to avoid bridging missing dates.
        keep = [None not in row for row in factors]
        if sum(keep) < .95 * days or not keep[-1]:
            raise ValueError("Insufficient aligned Treasury data. Check the risk sync or choose FF6.")
        assets = assets[keep]
        factors = [row for row, valid in zip(factors, keep) if valid]
    if pca:
        result = fit_pca(assets, values / values.sum(), pca_target)
    else:
        result = fit_factors([row[1:] for row in factors], assets, values / values.sum(), names,
                             cash_last=bool(cash_total))
    for estimates, position in zip(result["positions"], positions):
        estimates.update(position)
    result.update(snapshot_date=day.isoformat(), start=(dates[1] if pca else factors[0][0]).isoformat(), end=dates[-1].isoformat(),
                  observations=len(assets), portfolio_value=nav, modeled_value=float(values.sum()),
                  cash_value=cash_total, equity_coverage=equity_value / nav,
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

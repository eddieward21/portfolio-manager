import numpy as np

from django.contrib.auth.decorators import login_required
from django.core.cache import caches
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .management.commands.sync_risk_data import LAST_SYNC
from .models import RiskSettings
from .portfolio_scope import is_paper, provider
from .risk_engine import calibrate_portfolio, simulate_var, var_budget

HEADERS = [('Market', 'Mkt−RF'), ('Size', 'SMB'), ('Value', 'HML'),
           ('Profitability', 'RMW'), ('Investment', 'CMA')]
TABS = [
    ('overview', 'Model Selection', 'Portfolio overview'),
    ('loadings', 'Risk Exposures', 'Sources of risk'),
    ('covariance', 'Risk Structure', 'Relationships and variance'),
    ('var', 'Risk Estimation', 'Potential losses'),
    ('stress', 'Stress Testing', 'What-if scenarios'),
]
HORIZONS = [('126', '6 months'), ('252', '1 year'), ('756', '3 years')]


def percent(value):
    return 'Unavailable' if value is None else f'{value:.1%}'


def cells(values, scale=1):
    for v in values:
        if not np.isfinite(v):
            yield '—', 'transparent'
            continue
        hue = '194,108,62' if v < 0 else '29,142,100'
        yield f'{v:.2f}', f'rgba({hue},{min(.48, abs(v) / scale * .45):.3f})'


def position(item, weighted):
    weight, b = item['weight'], item['loadings']
    if 'PC1' in b:
        b = {key: 100 * value for key, value in b.items()}
    primary = next(iter(b.values()))
    return dict(ticker=item['ticker'], weight=percent(weight), value=f"${item['value']:,.0f}",
                market=primary, contribution=weight * primary,
                fit=percent(item['r_squared']), cells=cells(b[k] * (weight if weighted else 1) for k in b))


@login_required
@never_cache
@require_GET
def equity_risk(request):
    days = request.GET.get('days', '252')
    tab = request.GET.get('view', 'overview')
    confidence = request.GET.get('confidence')
    run = request.GET.get('run', '1')
    if confidence not in (None, '95', '99') or not run.isascii() or not run.isdigit() or len(run) > 9:
        raise Http404
    selected = request.GET.get("model", "")
    if selected not in ("", "ff5", "ff6", "ff6_cash", "ff6_industries", "ff6_rates", "capm", "ff6_japan", "pca"):
        raise Http404
    pca = selected == "pca"
    targets = ("80", "90", "95", "99")
    target = request.GET.get("target", "90")
    if pca and target not in targets:
        raise Http404
    capm = selected == "capm"
    ff6 = selected.startswith("ff6")
    include_cash = selected == "ff6_cash"
    headers = HEADERS + [('Momentum', 'MOM')] if ff6 else HEADERS
    japan = selected == "ff6_japan"
    if japan:
        headers += [('Japan market', 'JP Mkt−RF')]
    if capm:
        headers = HEADERS[:1]
    industries = selected == "ff6_industries"
    if industries:
        headers += [("Manufacturing", "Manuf"), ("Business equipment", "BusEq"), ("Energy", "Enrgy")]
    rates = selected == "ff6_rates"
    if rates:
        headers += [("Short rate", "3M"), ("Level", "Lvl"), ("Slope", "Slp"), ("Curvature", "Crv")]
    steps = [key for key, _, _ in TABS]
    if days not in dict(HORIZONS) or tab not in steps:
        raise Http404
    index = steps.index(tab)
    key = [provider(request), selected, days, target if pca else None]
    state = request.session.get("risk_steps", {})
    if not index:
        request.session.pop("risk_steps", None)
        state = {}
    elif state.get("key") != key or index > state.get("next", 0):
        return redirect("equity_risk")
    mode = request.GET.get("mode") or state.get(tab)
    if tab == "loadings":
        mode = mode or "raw"
    elif tab == "covariance":
        mode = mode or ("scree" if pca else "covariance")
    if index < 3:
        confidence = None
    elif tab == "stress":
        confidence = state["confidence"]
    ctx = dict(risk_page=True, days=days, horizons=HORIZONS, tabs=TABS, view_name=tab, headers=headers,
               selected=selected, rates=rates, pca=pca, targets=targets, target=target,
               scope="modeled assets" if include_cash or rates or pca else "modeled equities",
               confidence=confidence or '95', run=run, next_run=(int(run) + 1) % 1000000000,
               index=index, previous=steps[index - 1] if index else None, following=TABS[(index + 1) % len(TABS)])
    try:
        ctx['last_sync'] = caches['market_data'].get(LAST_SYNC)
    except Exception:
        ctx['last_sync'] = None
    def display(**extra):
        return render(request, 'portfolio/equity.html', dict(ctx, **extra))

    if not selected:
        return display(incomplete=True)
    try:
        data = calibrate_portfolio(request.user, int(days), provider=provider(request),
                                   ff6=ff6, include_cash=include_cash, industries=industries,
                                   rates=rates, capm=capm, japan=japan, pca_target=int(target)/100 if pca else None)
    except ValueError as exc:
        request.session.pop("risk_steps", None)
        return display(problem=str(exc))
    model, value = data['portfolio'], data['modeled_value']
    if pca:
        shares = data['variance_shares']
        headers = [(name, percent(v)) for name, v in zip(data['factor_order'], shares)]
        ctx.update(headers=headers, retained=percent(data['retained_share']), rank=len(shares),
                   cash=f"${data['cash_value']:,.2f}")
    if include_cash:
        ctx.update(cash=f"${data['cash_value']:,.2f}", equity_coverage=percent(data['equity_coverage']),
                   cash_weight=percent(data['cash_value'] / data['portfolio_value']))
    ctx["observations"] = data["observations"]
    if confidence:
        ctx["simulation"] = simulate_var(data, int(confidence), int(run))
        limit = RiskSettings.objects.filter(owner=request.user, paper=is_paper(request)).values_list("var_limit", flat=True).first()
        ctx["budget"] = var_budget(data, limit)
    positions = [position(p, mode == 'weighted') for p in sorted(
        data['positions'], key=lambda p: -p['weight'])]
    ctx.update(model=model, fit=percent(model['r_squared']), capital=f"${data['portfolio_value']:,.0f}",
               modeled=f'${value:,.0f}', coverage=percent(data['coverage']), positions=positions,
               snapshot=data['snapshot_date'], start=data['start'], end=data['end'], excluded=data['excluded'],
               volatility=percent(model['annualized_volatility']), residual=percent(model['annualized_residual_volatility']))
    if rates:
        ctx['rate_note'] = 'Rate factors use yield changes. A 1 percentage point move equals 100 bp.'
    if tab == 'overview':
        impacts = [model['loadings'][k] * value / (1 if pca else 100) for k in data['factor_order']]
        peak = max(map(abs, impacts)) or 1
        bars = [(name, ('−' if x < 0 else '+') + f'${abs(x):,.0f}', round(abs(x) / peak * 100), x < 0)
                for (name, _), x in zip(headers, impacts)]
        ctx.update(largest=positions[0], bars=bars)
    elif tab == 'loadings':
        weighted = mode == 'weighted'
        total = position(dict(model, weight=1, value=value, ticker=ctx['scope'].capitalize()), False)
        ctx.update(loading=True, matrix_title='Asset factor matrix', rows=positions + [total],
                   contributor=max(positions, key=lambda p: p['contribution']),
                   modes=[('raw', 'Loadings'), ('weighted', 'Weighted contributions')],
                   mode='weighted' if weighted else 'raw',
                   description='Each loading is multiplied by its modeled weight. Columns sum to the modeled exposures.'
                   if weighted else 'Estimated percentage move for a 1% factor increase with other factors held flat.')
        if pca:
            ctx.update(matrix_title='Principal component exposures',
                       description=('Weighted contributions in percentage points per +1σ shock. Columns sum to portfolio exposure.'
                                    if weighted else 'Estimated return in percent for a +1σ component shock.'),
                       contributor=max(positions, key=lambda p: abs(p['contribution'])))
    elif tab == 'stress':
        ctx['stress_positions'] = [
            dict(ticker=p['ticker'], value=p['value'], beta=[p['loadings'][k] for k in data['factor_order']])
            for p in sorted(data['positions'], key=lambda p: -p['value'])
        ]
    elif tab == 'covariance' and pca:
        ctx.update(modes=[('scree', 'Explained variance'), ('cumulative', 'Cumulative variance'),
                          ('correlation', 'Asset correlation')], mode=mode or 'scree')
        if mode == 'correlation':
            cov = np.asarray(data['asset_covariance'])
            sd = np.sqrt(np.maximum(0, cov.diagonal()))
            denom = np.outer(sd, sd)
            corr = np.divide(cov, denom, out=np.full_like(cov, np.nan), where=denom > 0)
            tickers = [p['ticker'] for p in data['positions']]
            ctx.update(matrix_title='Asset correlations', headers=[(t, '') for t in tickers],
                       description='Daily returns. A dash indicates zero volatility.',
                       rows=[dict(ticker=t, cells=cells(row)) for t, row in zip(tickers, corr)])
        else:
            cumulative = mode == 'cumulative'
            series = np.cumsum(shares) if cumulative else shares
            ctx.update(matrix_title='Cumulative asset variance' if cumulative else 'Asset variance by component',
                       description=f"First {len(headers)} components retained for the {target}% target.",
                       scree=[(i, percent(v), float(v * 100), i > len(headers))
                              for i, v in enumerate(series, 1)])
    elif tab == 'covariance':
        correlation = mode == 'correlation'
        matrix = data['factor_correlation' if correlation else 'factor_covariance']
        scale = 1 if correlation else 10000
        rows = [dict(ticker=name, cells=cells(v * scale for v in row)) for (name, _), row in zip(headers, matrix)]
        ctx.update(matrix_title='How factors move together', rows=rows,
                   modes=[('covariance', 'Covariance'), ('correlation', 'Correlation')],
                   mode='correlation' if correlation else 'covariance',
                   description='Correlations range from −1 to +1. Near zero means little linear relationship.'
                   if correlation else 'Daily covariance in squared percentage points. Diagonal values are variances.')
        if capm:
            ctx.update(matrix_title="Market excess return", description=(
                "The market’s correlation with itself is 1." if correlation else
                "Daily market excess return variance in squared percentage points."))
    complete = True
    if tab in ("loadings", "covariance"):
        if mode not in dict(ctx["modes"]):
            raise Http404
        state[tab] = mode
    elif tab == "var":
        complete = bool(confidence)
        if complete:
            state["confidence"] = confidence
    request.session["risk_steps"] = dict(state, key=key, next=index + int(complete))
    return display(complete=complete)

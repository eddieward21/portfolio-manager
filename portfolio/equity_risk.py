from django.contrib.auth.decorators import login_required
from django.core.cache import caches
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .management.commands.sync_risk_data import LAST_SYNC
from .models import RiskSettings
from .portfolio_scope import is_paper, provider
from .risk_engine import FACTORS, calibrate_portfolio, simulate_var, var_budget

HEADERS = [('Market', 'Mkt−RF'), ('Size', 'SMB'), ('Value', 'HML'),
           ('Profitability', 'RMW'), ('Investment', 'CMA')]
TABS = [('overview', 'Overview'), ('loadings', 'Factor Loadings'), ('covariance', 'Covariance'), ('var', 'VaR'),
        ('stress', 'Stress Tests')]
HORIZONS = [('126', '6 months'), ('252', '1 year'), ('756', '3 years')]


def percent(value):
    return 'Unavailable' if value is None else f'{value:.1%}'


def cells(values, scale=1):
    for v in values:
        hue = '194,108,62' if v < 0 else '29,142,100'
        yield f'{v:.2f}', f'rgba({hue},{min(.48, abs(v) / scale * .45):.3f})'


def position(item, weighted):
    weight, b = item['weight'], item['loadings']
    return dict(ticker=item['ticker'], weight=percent(weight), value=f"${item['value']:,.0f}",
                market=b['market_excess'], contribution=weight * b['market_excess'],
                fit=percent(item['r_squared']), cells=cells(b[k] * (weight if weighted else 1) for k in FACTORS))


@login_required
@never_cache
@require_GET
def equity_risk(request):
    days = request.GET.get('days', '252')
    tab = request.GET.get('view', 'overview')
    confidence = request.GET.get('confidence', '95')
    run = request.GET.get('run', '1')
    if confidence not in ('95', '99') or not run.isascii() or not run.isdigit() or len(run) > 9:
        raise Http404
    if days not in dict(HORIZONS) or tab not in dict(TABS):
        raise Http404
    ctx = dict(risk_page=True, days=days, horizons=HORIZONS, tabs=TABS, view_name=tab, headers=HEADERS)
    try:
        ctx['last_sync'] = caches['market_data'].get(LAST_SYNC)
    except Exception:
        ctx['last_sync'] = None
    try:
        data = calibrate_portfolio(request.user, int(days), provider=provider(request))
    except ValueError as exc:
        return render(request, 'portfolio/equity.html', dict(ctx, problem=str(exc)))
    model, value = data['portfolio'], data['modeled_value']
    ctx.update(confidence=confidence, run=run, next_run=(int(run) + 1) % 1000000000,
               simulation=simulate_var(data, int(confidence), int(run)))
    limit = RiskSettings.objects.filter(owner=request.user, paper=is_paper(request)).values_list("var_limit", flat=True).first()
    ctx["budget"] = var_budget(data, limit)
    mode = request.GET.get('mode')
    positions = [position(p, mode == 'weighted') for p in sorted(
        data['positions'], key=lambda p: -p['weight'])]
    ctx.update(model=model, fit=percent(model['r_squared']), capital=f"${data['portfolio_value']:,.0f}",
               modeled=f'${value:,.0f}', coverage=percent(data['coverage']), positions=positions,
               snapshot=data['snapshot_date'], start=data['start'], end=data['end'], excluded=data['excluded'],
               volatility=percent(model['annualized_volatility']), residual=percent(model['annualized_residual_volatility']))
    if tab == 'overview':
        impacts = [model['loadings'][k] * value / 100 for k in FACTORS]
        peak = max(map(abs, impacts)) or 1
        bars = [(name, ('−' if x < 0 else '+') + f'${abs(x):,.0f}', round(abs(x) / peak * 100), x < 0)
                for (name, _), x in zip(HEADERS, impacts)]
        ctx.update(largest=positions[0], bars=bars)
    elif tab == 'loadings':
        weighted = mode == 'weighted'
        total = position(dict(model, weight=1, value=value, ticker='Modeled equities'), False)
        ctx.update(loading=True, matrix_title='Asset factor matrix', rows=positions + [total],
                   contributor=max(positions, key=lambda p: p['contribution']),
                   modes=[('raw', 'Loadings'), ('weighted', 'Weighted contributions')],
                   mode='weighted' if weighted else 'raw',
                   description='Each loading is multiplied by its modeled weight. Columns sum to the equity exposures.'
                   if weighted else 'Estimated percentage move for a 1% factor increase with other factors held flat.')
    elif tab == 'stress':
        ctx['stress_positions'] = [
            dict(ticker=p['ticker'], value=p['value'], beta=[p['loadings'][k] for k in FACTORS])
            for p in sorted(data['positions'], key=lambda p: -p['value'])
        ]
    elif tab == 'covariance':
        correlation = mode == 'correlation'
        matrix = data['factor_correlation' if correlation else 'factor_covariance']
        scale = 1 if correlation else 10000
        rows = [dict(ticker=name, cells=cells(v * scale for v in row)) for (name, _), row in zip(HEADERS, matrix)]
        ctx.update(matrix_title='How factors move together', rows=rows,
                   modes=[('covariance', 'Covariance'), ('correlation', 'Correlation')],
                   mode='correlation' if correlation else 'covariance',
                   description='Correlations range from −1 to +1. Near zero means little linear relationship.'
                   if correlation else 'Daily covariance in squared percentage points. Diagonal values are variances.')
    return render(request, 'portfolio/equity.html', ctx)

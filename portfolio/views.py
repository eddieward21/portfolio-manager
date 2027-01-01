from django.shortcuts import render

# Create your views here.

"""Serve the signed-in user's portfolio dashboard."""

from django.db.models import Count, Max, Min, Q

from portfolio.models import (
    AccountValuation,
    BenchmarkClose,
    BrokerageAccount,
    BrokerConnection,
    HoldingSnapshot,
    InvestmentTransaction,
    ResearchCompany,
    RiskSettings,
    SofrObservation,
)
import json
import requests
from bisect import bisect_right
from datetime import time, timedelta, timezone as datetime_timezone
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from itertools import groupby
from math import expm1, log1p
from uuid import uuid4
from zoneinfo import ZoneInfo

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache, caches
from django.db import transaction
from django.http import Http404, HttpResponseNotModified, JsonResponse
from django.urls import reverse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from portfolio import research_closes
from portfolio.integrations.bond_snapshots import gateway_status, read_snapshot
from portfolio.integrations import ibkr_equities, ibkr_fx, ibkr_market_overview, plaid, treasury, treasury_models, yahoo_finance
from portfolio.models import BrokerageAccount, BrokerConnection, HistoryJob
from portfolio.paper_trading import stale_symbols, summary as paper_summary
from portfolio.portfolio_scope import is_paper, provider



def _snapshot_equity(valuations, expected_account_count):
    """Build daily portfolio equity and performance from saved valuations."""
    rows = valuations.order_by("valuation_date").values(
        "valuation_date", "account_id", "account__currency", "net_equity",
        "net_external_flow", "observed_at", "status",
    )
    points = []
    previous_date = None
    previous_equity = {}
    covered = set()

    for valuation_date, group in groupby(rows.iterator(), key=lambda row: row["valuation_date"]):
        entries = list(group)
        present = {row["account_id"] for row in entries}
        joining = present - covered
        covered.update(present)
        if present != covered:  # An already covered account is missing today.
            continue

        equity, flows = {}, {}
        for row in entries:
            currency = row["account__currency"]
            balance = row["net_equity"]
            equity[currency] = equity.get(currency, 0) + balance
            # First mark enters at day end. Never count both it and an opening deposit.
            flow = balance if row["account_id"] in joining else row["net_external_flow"]
            subtotal = flows.get(currency, 0)
            flows[currency] = None if subtotal is None or flow is None else subtotal + flow

        daily_pnl = {}
        daily_return = {}
        pending_cash_flow = {}
        if previous_date == valuation_date - timedelta(days=1):
            for currency, ending_equity in equity.items():
                starting_equity = previous_equity.get(currency)
                flow = flows[currency]
                if starting_equity is None:
                    continue
                if flow is None:
                    pending_cash_flow[currency] = True
                    continue

                pnl = ending_equity - starting_equity - flow
                daily_pnl[currency] = pnl

                if starting_equity > 0:
                    # Treat external flows as occurring at the end of the day.
                    daily_return[currency] = pnl / starting_equity

        points.append({
            "date": valuation_date.isoformat(),
            "estimated": any(r["status"] == AccountValuation.Status.ESTIMATED for r in entries),
            "partial_coverage": len(covered) < expected_account_count,
            "equity": equity,
            "observed_at": max(r["observed_at"] for r in entries),
            "first_observed_at": min(r["observed_at"] for r in entries),
            "daily_pnl": daily_pnl,
            "daily_return": daily_return,
            "pending_cash_flow": pending_cash_flow,
        })
        previous_date = valuation_date
        previous_equity = equity

    return points


def _add_sofr_returns(equity_points):
    """Attach the start-of-interval SOFR equivalent to each ending point."""
    if len(equity_points) < 2:
        return

    new_york = ZoneInfo("America/New_York")
    latest_start = equity_points[-2]["first_observed_at"].astimezone(new_york)
    observations = list(
        SofrObservation.objects.filter(observation_date__lte=latest_start.date())
        .order_by("observation_date")
        .values_list("observation_date", "annual_percent")
    )
    observation_dates = [day for day, _ in observations]

    for previous, current in zip(equity_points, equity_points[1:]):
        if "USD" not in current["daily_return"]:
            continue

        start = previous["first_observed_at"].astimezone(new_york)
        cutoff = start.date()
        # The historical series has dates only. Allow for same-day revisions.
        if start.time() < time(15):
            cutoff -= timedelta(days=1)

        index = bisect_right(observation_dates, cutoff) - 1
        if index < 0:
            continue

        rate_date, annual_percent = observations[index]
        annual_rate = float(annual_percent) / 100
        trailing_30_day_return = annual_rate * 30 / 360
        current["sofr_daily_return"] = expm1(log1p(trailing_30_day_return) / 30)
        current["sofr_observation_date"] = rate_date.isoformat()


def _holding_groups(valuations):
    """Keep positions separate by account and calculate weights within each currency."""
    holdings = (
        HoldingSnapshot.objects.filter(valuation__in=valuations)
        .select_related("security", "valuation__account")
        .order_by("security__currency", "-market_value", "pk")
    )
    groups = {}
    for position in holdings:
        security = position.security
        group = groups.setdefault(security.currency, {
            "currency": security.currency, "rows": [], "total": Decimal(0), "sectors": {},
        })
        asset = security.asset_type or "unknown"
        sector = security.sector.strip() or ("Unclassified" if asset == "equity" else "—")
        group["rows"].append({"position": position, "asset": asset, "sector": sector})
        group["total"] += position.market_value
        if asset == "equity":
            sectors = group["sectors"]
            sectors[sector] = sectors.get(sector, Decimal(0)) + position.market_value

    for group in groups.values():
        total = group["total"]
        for row in group["rows"]:
            row["weight"] = row["position"].market_value * 100 / total if total else None
        sectors = group.pop("sectors")
        equity = group["equity"] = sum(sectors.values(), Decimal(0))
        group["chartable"] = equity > 0 and all(value >= 0 for value in sectors.values())
        group["sectors"] = []
        offset = Decimal(0)
        for name, value in sorted(sectors.items(), key=lambda item: -item[1]):
            weight = value * 100 / equity if equity else None
            group["sectors"].append({
                "name": name, "value": value, "weight": weight, "offset": -offset,
            })
            offset += weight or 0
    return list(groups.values())


class RiskSettingsForm(forms.ModelForm):
    class Meta:
        model = RiskSettings
        fields = ("var_limit", "volatility_limit", "drawdown_limit", "sharpe_minimum", "beta_maximum")
        help_texts = {
            "var_limit": "Estimated one-day loss as a share of portfolio value at 95% confidence.",
            "volatility_limit": "How much annualized variation in returns you are willing to accept.",
            "drawdown_limit": "Largest acceptable decline from a previous peak. Enter a positive percentage.",
            "sharpe_minimum": "Lowest acceptable return per unit of risk. Enter a ratio, such as 1.00.",
            "beta_maximum": "Upper limit on sensitivity to the S&P 500. A beta of 1.00 matches market sensitivity.",
        }


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def account_settings(request):
    links = request.user.broker_connections.filter(
        provider=BrokerConnection.Provider.PLAID
    )
    if request.method == "GET":
        return render(request, "portfolio/settings.html", {"links": links.prefetch_related("accounts")})
    action = request.POST.get("confirm")
    target = request.POST.get("account", "all" if action == "disconnect" else "")
    if action not in ("disconnect", "delete") or (target != "all" and not target.isdecimal()):
        return JsonResponse({"error": "Confirm an account action first."}, status=400)
    if target != "all":
        links = links.filter(pk=get_object_or_404(BrokerageAccount, pk=target, connection__in=links).connection_id)

    failed = False
    for pk in links.values_list("pk", flat=True):
        with transaction.atomic():
            link = links.select_for_update().filter(pk=pk).first()
            if not link:
                continue
            accounts = link.accounts.all() if target == "all" else link.accounts.filter(pk=target)
            remaining = link.accounts.filter(is_active=True).exclude(pk__in=accounts)
            if not remaining.exists() and link.status != "disabled":
                try:
                    plaid.remove_item(link.encrypted_access_token)
                except plaid.PlaidError:
                    failed = True
                    continue
                link.status = "disabled"
                link.encrypted_access_token = link.credential_ref = ""
                link.save()
                HistoryJob.objects.filter(connection=link).update(due=None, lease=None, state="disabled")
            accounts.update(is_active=False)
            if action == "delete":
                trades = InvestmentTransaction.objects.filter(account__in=accounts)
                trades.update(cancels_transaction=None)
                trades.delete()
                AccountValuation.objects.filter(account__in=accounts).delete()
                # Keep the provider ID while siblings sync so discovery skips this account.
                accounts.update(name="", mask="", data_deleted=True)
            job = HistoryJob.objects.select_for_update().filter(connection=link).first()
            if job and target != "all":
                job.report.pop(str(int(target)), None)
                if job.due:
                    job.lease = None
                    job.due = timezone.now()
                    job.state = "queued"
                    job.message = "Waiting for history worker"
                job.save()
            if link.status == "disabled":
                link.accounts.filter(data_deleted=True).delete()
                if not link.accounts.exists():
                    link.delete()
    if failed:
        messages.error(request, "Some connections could not be disconnected. Please retry.")
    elif action == "delete":
        messages.success(request, "Selected portfolio data deleted.")
    else:
        messages.success(request, "Selected accounts are disconnected.")
    return redirect("account_settings")


@login_required
def risk_control(request):
    if request.method == "POST" and (request.POST.get("mode", "live") == "paper") != is_paper(request):
        return redirect("risk_control")
    limits = RiskSettings.objects.filter(owner=request.user, paper=is_paper(request)).first()
    form = RiskSettingsForm(request.POST if request.method == "POST" else None, instance=limits)
    if request.method == "POST" and form.is_valid():
        RiskSettings.objects.update_or_create(owner=request.user, paper=is_paper(request), defaults=form.cleaned_data)
        messages.success(request, "Risk limits saved.")
        return redirect("risk_control")
    return render(request, "portfolio/risk_control.html", {"form": form})


@login_required
@never_cache
def dashboard(request):
    connections = list(
        BrokerConnection.objects.filter(
            owner=request.user,
            provider=provider(request),
        )
        .exclude(status=BrokerConnection.Status.DISABLED)
        .prefetch_related("accounts")
        .order_by("institution_name")
    )
    account_options = {
        str(account.pk): account
        for connection in connections
        if connection.status == BrokerConnection.Status.ACTIVE
        for account in connection.accounts.all()
        if account.is_active
    }
    selected_account = request.GET.get("account", "")
    if (request.GET.get("refresh") == "metrics" and "mode" in request.GET
            and request.GET["mode"] != request.session.get("portfolio_mode", "live")):
        return JsonResponse({"changed": True}, status=409)
    if selected_account and selected_account not in account_options:
        raise Http404("Account not found")
    accounts = [account_options[selected_account]] if selected_account else list(account_options.values())
    valuations = AccountValuation.objects.filter(account__in=accounts)
    equity_points = _snapshot_equity(valuations, len(accounts))
    _add_sofr_returns(equity_points)
    sessions = (
        valuations.values("valuation_date")
        .annotate(
            account_count=Count("pk"),
            known_session_count=Count("market_session"),
            estimated_close_count=Count("pk", filter=Q(is_close_snapshot=True)),
            first_session=Min("market_session"),
            last_session=Max("market_session"),
        )
    )
    verified_sessions = {
        row["valuation_date"].isoformat(): row["first_session"].isoformat()
        for row in sessions
        if row["known_session_count"] == row["account_count"]
        and row["first_session"] == row["last_session"]
    }

    estimated_close_dates = {
        row["valuation_date"].isoformat()
        for row in sessions if row["estimated_close_count"]
    }
    for point in equity_points:
        session = verified_sessions.get(point["date"])
        point["market_session"] = session or point["date"]
        point["estimated_market_session"] = (
            session is None or point["date"] in estimated_close_dates
        )

    benchmark_levels = {
        session.isoformat(): close
        for session, close in BenchmarkClose.objects.filter(
            symbol="^SP500TR",
        ).values_list("session_date", "close")
    } if equity_points else {}
    latest_equity = equity_points[-1] if equity_points else None
    risk_limits = RiskSettings.objects.filter(owner=request.user, paper=is_paper(request)).values(
        "sharpe_minimum", "beta_maximum", "drawdown_limit", "volatility_limit"
    ).first()
    paper = is_paper(request)
    paper_id = accounts[0].pk if paper and accounts else None
    if request.GET.get("refresh") == "metrics":
        response = JsonResponse({
            "user": str(request.user.pk),
            "paper_id": paper_id,
            "gateway": gateway_status(caches["market_data"], timezone.now()),
            "stale": stale_symbols(valuations.latest("valuation_date")) if paper_id and latest_equity else [],
            "points": equity_points,
            "benchmark": benchmark_levels,
            "limits": risk_limits or {},
        })
        tag = '"' + sha256(response.content).hexdigest() + '"'
        if request.headers.get("If-None-Match") == tag:
            response = HttpResponseNotModified()
        response["ETag"] = tag
        return response

    latest_snapshot_date = valuations.aggregate(
        latest_date=Max("valuation_date")
    )["latest_date"]

    latest_valuations = valuations.filter(valuation_date=latest_snapshot_date)

    groups = _holding_groups(latest_valuations)
    positions = [row for group in groups for row in group["rows"]]
    recent_trades = (
        InvestmentTransaction.objects.filter(
            account__in=accounts,
            kind__in=[
                InvestmentTransaction.Kind.BUY,
                InvestmentTransaction.Kind.SELL,
            ],
            is_canceled=False,
        )
        .select_related("account", "security")
        .order_by("-trade_date", "-pk")[:10]
    )
    return render(
        request,
        "portfolio/dashboard.html",
        {
            "paper_id": paper_id,
            "paper": paper_summary(latest_valuations.get()) if paper_id and latest_equity else None,
            "request_id": uuid4() if paper_id else None,
            "risk_limits": risk_limits,
            "account_options": account_options,
            "selected_account": selected_account,
            "equity_points": equity_points,
            "equity_by_currency": latest_equity["equity"] if latest_equity else {},
            "last_snapshot_at": latest_equity["observed_at"] if latest_equity else None,
            "latest_snapshot_date": latest_snapshot_date,
            "holding_groups": groups,
            "equity_groups": [group for group in groups if group["sectors"]],
            "holding_count": len(positions),
            "holding_assets": sorted({row["asset"] for row in positions}),
            "holding_sectors": sorted({row["sector"] for row in positions}),
            "recent_trades": recent_trades,
            "benchmark_levels": benchmark_levels,
        },
    )

RESEARCH_COLUMNS = (
    ("price", "Current value", "trading_currency"),
    ("volatility", "Volatility (30D Ann.)", "%"),
    ("dividend_yield", "Div. yield", "%"),
    ("moving_average_delta", "Above/below 200-day MA", "direction"),
    ("revenue_growth", "Quarterly rev. growth (YoY)", "%"),
    ("assets", "Total assets", "reporting_currency"),
    ("liabilities", "Total liabilities", "reporting_currency"),
    ("net_income", "TTM net income", "reporting_currency"),
    ("eps", "TTM diluted EPS", "reporting_currency"),
    ("operating_margin", "TTM operating margin", "%"),
)


class ResearchForm(forms.Form):
    symbol = forms.RegexField(
        r"^[A-Za-z0-9][A-Za-z0-9.-]*$", max_length=20, label="Ticker",
        error_messages={"invalid": "Enter a ticker such as AAPL or BRK-B."},
    )


def _research_cell(data, key, unit):
    value = data.get(key)
    if value is None:
        return "—"
    if unit == "%":
        return f"{value:.2%}"
    if unit == "direction":
        if value == 0:
            return "At average"
        return f"{'Above' if value > 0 else 'Below'} by {abs(value):.2%}"
    if key in {"assets", "liabilities", "net_income"}:
        for scale, suffix in ((1_000_000_000, "B"), (1_000_000, "M")):
            if abs(value) >= scale:
                currency = data.get(unit) or ""
                amount = (Decimal(str(value)) / scale).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP,
                )
                return f"{amount:,.2f}{suffix} {currency}".strip()
    return f"{value:,.2f} {data.get(unit) or ''}".strip()


def _research_cache_key(symbol):
    return f"portfolio:research:yahoo:v3:{symbol}"


def _research_data(symbol):
    key = _research_cache_key(symbol)
    data = cache.get(key)
    if data is not None:
        return data

    data = yahoo_finance.fetch_stock_research(symbol)
    if not any(data.get(metric) is not None for metric, _, _ in RESEARCH_COLUMNS):
        return None

    cache.set(key, data, timeout=300)
    return data


@login_required
def research(request):
    if request.method == "POST":
        return equity(request)
    return redirect(reverse("equity", query=request.GET, fragment="research"))


@login_required
def equity(request):
    adding = request.method == "POST"
    params = request.POST if adding else request.GET
    form = ResearchForm(params if adding or "symbol" in params else None)

    companies = ResearchCompany.objects.filter(owner=request.user).order_by("pk")
    if not adding and params.get("view") == "backtest":
        stocks = [{"s": c.ticker, "name": c.company_name or c.ticker,
                   "sector": c.sector or "Unclassified"} for c in companies]
        from .backtest_sources import portfolio_sources
        from .market_calendar import NEW_YORK
        first = timezone.localdate(timezone=NEW_YORK).replace(day=1)
        return render(request, "portfolio/equity.html", {
            "last_month": (first - timedelta(days=1)).strftime("%Y-%m"),
            "backtest_page": True, "stocks": stocks, "sources": portfolio_sources(request.user),
        })
    saved = {c.ticker: c for c in companies}
    saved_symbols = list(saved)
    symbols = saved_symbols.copy()
    symbols_on_file = set(symbols)
    loaded = {}

    if form.is_valid():
        symbol = form.cleaned_data["symbol"].upper()
        if adding and symbol in symbols_on_file:
            return redirect("equity")

        loaded[symbol] = _research_data(symbol)
        if loaded[symbol] is None:
            form.add_error("symbol", "Yahoo Finance returned no data for this ticker.")
        elif adding:
            ResearchCompany.objects.get_or_create(
                owner=request.user, ticker=symbol, defaults=ResearchCompany.metadata(loaded[symbol]),
            )
            return redirect("equity")
        elif symbol not in symbols_on_file:
            symbols.append(symbol)

    rows = []
    for symbol in symbols:
        data = loaded[symbol] if symbol in loaded else cache.get(_research_cache_key(symbol))
        if data and symbol in saved and data.get("sector") in (None, "", "Unclassified"):
            data = {**data, "sector": saved[symbol].sector or "Unclassified"}
        rows.append({
            "symbol": symbol,
            "saved": symbol in symbols_on_file,
            "needs_data": symbol not in loaded and data is None,
            "company_name": data.get("company_name") if data else None,
            "sector": (data.get("sector") or "Unclassified") if data else "",
            "cells": [
                _research_cell(data or {}, metric, unit)
                for metric, _, unit in RESEARCH_COLUMNS
            ],
        })

    return render(request, "portfolio/equity.html", {
        "market_indices": [(symbol, spec[0]) for symbol, spec in ibkr_market_overview.INDICES.items()],
        "symbols": saved_symbols,
        "form": form,
        "rows": rows,
        "columns": [label for _, label, _ in RESEARCH_COLUMNS],
        "chart_ranges": yahoo_finance.CHART_RANGES,
    })


@login_required
@require_POST
def remove_research_company(request, ticker):
    company = get_object_or_404(
        ResearchCompany, owner=request.user, ticker=ticker,
    )
    company.delete()
    return redirect("equity")


def _overnight_sofr():
    key = "portfolio:sofr:overnight"
    saved = cache.get(key)
    if saved is not None:
        return saved
    try:
        response = requests.get("https://markets.newyorkfed.org/api/rates/secured/sofr/last/2.json", timeout=3)
        response.raise_for_status()
        latest, previous = sorted(response.json()["refRates"], key=lambda r: r["effectiveDate"], reverse=True)
        rate = latest["percentRate"]
        result = {"value": rate, "change": (rate - previous["percentRate"]) * 100,
                  "status": latest["effectiveDate"]}
    except (requests.RequestException, ValueError, TypeError, KeyError):
        result = {}
    cache.set(key, result, timeout=3600 if result else 60)
    return result


@login_required
@require_GET
def fx(request):
    return render(request, "portfolio/fx.html", {"pairs": ibkr_fx.PAIRS})


@login_required
@never_cache
@require_GET
def fx_live_data(request):
    cache = caches["market_data"]
    now = timezone.now()
    return JsonResponse({"quotes": ibkr_fx.snapshot(cache, now),
                         "gateway": gateway_status(cache, now)["state"]})


@login_required
@never_cache
@require_GET
def fx_history(request):
    return JsonResponse(ibkr_fx.histories(caches["market_data"]))


@login_required
@require_GET
def futures(request):
    return render(request, "portfolio/futures.html")


@login_required
@require_GET
def bonds(request):
    return render(request, "portfolio/bonds.html", {
        "yield_curve": treasury.latest_yield_curve(),
        "bond_tiles": ("US 2Y", "US 5Y", "US 10Y", "US 30Y", "2s10s Sprd", "SOFR O/N", "ICE MOVE"),
    })


@login_required
@require_GET
@never_cache
def bonds_live_data(request):
    snapshot = read_snapshot(caches["market_data"])
    if snapshot is None:
        snapshot = {"status": "disconnected", "securities": [], "curve": [], "historical": None}
    return JsonResponse({**snapshot, "sofr": _overnight_sofr()})


@login_required
@require_GET
def treasury_curve_model(request):
    model = request.GET.get("model")
    horizon = request.GET.get("horizon", "12")
    if model not in treasury_models.MODELS or horizon not in {"3", "6", "12", "24"}:
        return JsonResponse({"error": "Invalid model or horizon."}, status=400)

    curve = treasury.latest_yield_curve()
    if curve is None:
        return JsonResponse({"error": "Treasury yields are unavailable."}, status=503)
    if request.GET.get("as_of") != curve["date"].isoformat():
        return JsonResponse({"error": "A new Treasury curve is available. Reload the page."}, status=409)

    try:
        result = treasury_models.model_curve(curve["points"], model, int(horizon))
    except treasury_models.CurveModelError as exc:
        return JsonResponse({"error": str(exc)}, status=422)
    return JsonResponse(result)


@login_required
@require_GET
def news(request):
    return redirect(reverse("equity", fragment="company-news"))


@login_required
@require_GET
def news_company_data(request):
    form = ResearchForm(request.GET)
    if not form.is_valid():
        return JsonResponse({"error": "Invalid ticker."}, status=400)

    symbol = form.cleaned_data["symbol"].upper()
    if not ResearchCompany.objects.filter(owner=request.user, ticker=symbol).exists():
        return JsonResponse({"error": "Company not found."}, status=404)

    key = f"portfolio:news:{symbol}"
    articles = cache.get(key)
    if articles is None:
        articles = yahoo_finance.fetch_company_news(symbol)
        if articles is None:
            return JsonResponse({"error": "News is temporarily unavailable."}, status=503)
        cache.set(key, articles, timeout=900)

    cutoff = (timezone.now() - timedelta(days=7)).astimezone(datetime_timezone.utc).isoformat()
    return JsonResponse({"articles": [
        article for article in articles
        if article["published_at"] >= cutoff
    ]})


@login_required
@require_GET
def research_company_data(request):
    form = ResearchForm(request.GET)
    if not form.is_valid():
        return JsonResponse({"error": "Invalid ticker."}, status=400)

    symbol = form.cleaned_data["symbol"].upper()
    company = ResearchCompany.objects.filter(owner=request.user, ticker=symbol).first()
    if not company:
        return JsonResponse({"error": "Company not found."}, status=404)

    data = _research_data(symbol)
    if data is None:
        return JsonResponse({"error": "Research data unavailable."}, status=503)

    changed = {k: v for k, v in ResearchCompany.metadata(data).items() if getattr(company, k) != v}
    if changed:
        ResearchCompany.objects.filter(pk=company.pk).update(**changed)
    return JsonResponse({
        "company_name": changed.get("company_name", company.company_name),
        "sector": changed.get("sector", company.sector) or "Unclassified",
        "cells": [
            _research_cell(data, metric, unit)
            for metric, _, unit in RESEARCH_COLUMNS
        ],
    })


@login_required
@require_GET
def research_search(request):
    query = " ".join(request.GET.get("q", "").split())
    if not 2 <= len(query) <= 80:
        return JsonResponse({"error": "Enter 2–80 search characters."}, status=400)

    digest = sha256(query.casefold().encode()).hexdigest()
    key = f"portfolio:research:search:{digest}"
    matches = cache.get(key)
    if matches is None:
        matches = yahoo_finance.search_companies(query)
        if matches is None:
            return JsonResponse({"error": "Company search is temporarily unavailable."}, status=503)
        cache.set(key, matches, timeout=300)
    return JsonResponse({"matches": matches})


@login_required
@require_GET
@never_cache
def equity_market_overview(request):
    market = caches["market_data"]
    market.set(ibkr_market_overview.DEMAND, True, timeout=ibkr_equities.LEASE_SECONDS)
    return JsonResponse(ibkr_market_overview.snapshot(market))


@login_required
@require_GET
@never_cache
def equity_live_data(request):
    form = ResearchForm(request.GET)
    if not form.is_valid():
        return JsonResponse({"error": "Invalid ticker."}, status=400)
    symbol = form.cleaned_data["symbol"].upper()
    if not ResearchCompany.objects.filter(owner=request.user, ticker=symbol).exists():
        return JsonResponse({"error": "Company not found."}, status=404)

    try:
        since = max(0, int(request.GET.get("since", 0)))
    except ValueError:
        return JsonResponse({"error": "Invalid price cursor."}, status=400)
    market = caches["market_data"]
    now = timezone.now()
    day = now.astimezone(ibkr_equities.NEW_YORK).date()
    if ibkr_equities.regular_hours(now):
        research_closes.track(symbol, day, market)
        market.set(ibkr_equities.demand_key(symbol), True, timeout=ibkr_equities.LEASE_SECONDS)
    snapshot = market.get(ibkr_equities.stream_key(symbol))
    if ibkr_equities.fresh(snapshot, now):
        remaining = snapshot["as_of"] + ibkr_equities.FRESH_SECONDS * 1000 - int(now.timestamp() * 1000)
        points = ibkr_equities.read_points(market, symbol, snapshot, since)
        return JsonResponse({"symbol": symbol, "status": "live", "remaining_ms": remaining,
                             "points": points, **research_closes.previous_close(symbol, day, market), **snapshot})
    return JsonResponse({"symbol": symbol, "status": "historical"})


@login_required
@require_GET
def research_price_history(request):
    form = ResearchForm(request.GET)
    chart_range = request.GET.get("range", "1D")
    if not form.is_valid() or chart_range not in yahoo_finance.CHART_RANGES:
        return JsonResponse({"error": "Choose a valid ticker and chart range."}, status=400)

    symbol = form.cleaned_data["symbol"].upper()
    key = f"portfolio:research:price-chart:{symbol}:{chart_range}"
    now = timezone.now()
    day = research_closes.session(now)
    archive = research_closes.archive_key(symbol, day)
    if ResearchCompany.objects.filter(owner=request.user, ticker=symbol).exists():
        close = ibkr_equities.session_close(day)
        key += f":{day}:{now >= close}"
        if chart_range == "1D" and now >= close:
            research_closes.track(symbol, day, caches["market_data"])
            result = research_closes.daily_chart(symbol, chart_range, day)
            if result:
                return JsonResponse(result)
        elif chart_range != "1D" and cache.get(key) is None:
            end = day if now >= close + timedelta(minutes=15) else research_closes.session(close - timedelta(days=1))
            result = research_closes.daily_chart(symbol, chart_range, end)
            if result:
                cache.set(key, result, timeout=900)
    data = cache.get(key)
    if data is None:
        data = yahoo_finance.fetch_price_chart(symbol, chart_range)
        if data is None and chart_range == "1D":
            saved = caches["market_data"].get(archive)
            if saved:
                return JsonResponse({**saved, "cached": True})
        if data is None:
            return JsonResponse({"error": "Price history is unavailable for this range."}, status=503)
        if chart_range == "1D" and data.get("points"):
            caches["market_data"].set(archive, data, timeout=86400)
        cache.set(key, data, timeout=120 if chart_range == "1D" else 900)
    return JsonResponse(data)


@login_required
@require_POST
def plaid_link_token(request):
    if is_paper(request):
        raise Http404
    try:
        # Validate storage configuration before the user starts Link.
        plaid.token_cipher()
        link_token = plaid.create_link_token(request.user.pk)
    except plaid.PlaidError as exc:
        return JsonResponse({"error": str(exc)}, status=502)

    return JsonResponse({"link_token": link_token})


@login_required
@require_POST
def plaid_exchange(request):
    if is_paper(request):
        raise Http404
    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeError):
        return JsonResponse({"error": "Expected a JSON request."}, status=400)

    public_token = payload.get("public_token") if isinstance(payload, dict) else None
    if not isinstance(public_token, str) or not public_token.strip():
        return JsonResponse({"error": "Missing Plaid public token."}, status=400)

    try:
        cipher = plaid.token_cipher()
        item = plaid.exchange_public_token(public_token)
        access_token = item["access_token"]
    except plaid.PlaidError as exc:
        return JsonResponse({"error": str(exc)}, status=502)

    with transaction.atomic():
        connection, _ = BrokerConnection.objects.get_or_create(
            provider=BrokerConnection.Provider.PLAID,
            provider_connection_id=item["item_id"],
            defaults={
                "owner": request.user,
                "institution_name": "Linked brokerage",
                "credential_ref": "",
                "encrypted_access_token": cipher.encrypt(access_token.encode()).decode(),
                "status": BrokerConnection.Status.ACTIVE,
            },
        )
        if connection.owner_id != request.user.pk:
            return JsonResponse({"error": "This Plaid Item is already linked."}, status=409)

        HistoryJob.objects.get_or_create(connection=connection, defaults={"due": timezone.now()})

    import_url = reverse("brokerage_import", args=[connection.pk])
    # Save the Item before fetching accounts so a follow-up sync can retry
    # if Plaid is temporarily unavailable after the token exchange.
    try:
        result = plaid.fetch_accounts(access_token)
        institution_id = result["item"].get("institution_id")
        institution_name = (
            plaid.fetch_institution_name(institution_id)
            if institution_id
            else connection.institution_name
        )
    except plaid.PlaidError:
        return JsonResponse(
            {"status": "linked", "accounts_pending": True, "import_url": import_url},
            status=202,
        )

    with transaction.atomic():
        connection.institution_name = institution_name
        connection.save(update_fields=["institution_name"])

        for account in result["accounts"]:
            if account["type"] != "investment":
                continue

            balances = account.get("balances") or {}
            BrokerageAccount.objects.get_or_create(
                connection=connection,
                provider_account_id=account["account_id"],
                defaults={
                    "name": account["name"],
                    "mask": account.get("mask") or "",
                    "currency": balances.get("iso_currency_code") or "USD",
                    "is_active": True,
                },
            )

    return JsonResponse({"status": "linked", "import_url": import_url})


@login_required
@require_POST
@transaction.atomic
def rebuild_history(request, pk):
    connection = get_object_or_404(
        BrokerConnection.objects.select_for_update(), pk=pk, owner=request.user,
        provider=BrokerConnection.Provider.PLAID, status=BrokerConnection.Status.ACTIVE,
    )
    job, _ = HistoryJob.objects.get_or_create(connection=connection)
    if job.due is None:
        job.report = {}
        job.state = "queued"
        job.message = "Waiting for history worker"
        job.due = timezone.now()
        job.attempts = 0
        job.save()
    return redirect("brokerage_import", pk=connection.pk)


@login_required
@require_GET
@never_cache
def brokerage_import(request, pk):
    connection = get_object_or_404(
        request.user.broker_connections.select_related("historyjob"),
        pk=pk, provider=BrokerConnection.Provider.PLAID, status=BrokerConnection.Status.ACTIVE,
    )
    job = getattr(connection, "historyjob", None)
    results = job.report if job else {}
    accounts = []
    for account in connection.accounts.filter(is_active=True):
        result = results.get(str(account.pk))
        if isinstance(result, str):
            result = {"legacy": result}
        accounts.append((account, result))
    return render(request, "portfolio/brokerage_import.html", {
        "connection": connection, "job": job, "accounts": accounts,
        "published": sum(bool(r and (r.get("legacy") or r.get("state") == "estimated"))
                         for _, r in accounts),
    })


@login_required
@require_GET
@never_cache
def history_status(request, pk):
    job = get_object_or_404(HistoryJob, connection_id=pk, connection__owner=request.user)
    return JsonResponse({
        "message": job.message, "pending": job.due is not None,
        "state": job.state, "attempts": job.attempts,
        "retry_at": job.due if job.state == "waiting" else None,
        "accounts": job.report,
    })

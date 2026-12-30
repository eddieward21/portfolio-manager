from datetime import datetime
from time import time

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.cache import caches
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .integrations import ibkr_options as feed
from .market_calendar import NEW_YORK
from .models import OptionWatchlist, ResearchCompany
from .options_analytics import analyze, expected_move
from .views import ResearchForm


ASSETS = {
    "Equity": ["SPY", "QQQ", "AAPL", "NVDA", "MSFT"],
    "Fixed Income": ["TLT", "IEF", "HYG", "LQD", "SHY", "BND", "AGG", "TIP"],
    "Commodities": ["GLD", "SLV", "USO", "UNG", "IAU", "GDX", "DBC"],
    "FX": ["FXE", "FXY", "FXB", "UUP", "FXA", "FXC", "FXF"],
    "Volatility": ["VXX", "UVXY", "SVXY", "VIXY", "VIXM"],
}


class Selection(ResearchForm):
    expiry = forms.DateField(required=False, input_formats=["%Y%m%d"])
    depth = forms.TypedChoiceField(choices=[(str(n), n) for n in (9, 13, 21)], coerce=int)
    center = forms.DecimalField(min_value=0, max_digits=18, decimal_places=6, required=False)
    term = forms.ChoiceField(choices=[("0", "Off"), ("1", "On")], required=False)
    tab = forms.RegexField(r"^[a-zA-Z0-9-]{1,40}$", required=False)


@login_required
@never_cache
@require_GET
def options(request):
    symbols = ResearchCompany.objects.filter(owner=request.user).values_list("ticker", flat=True)
    watches = OptionWatchlist.objects.filter(owner=request.user).order_by("underlying", "expiration", "strike")
    known = {ticker for group in ASSETS.values() for ticker in group}
    assets = {**ASSETS, "Equity": ASSETS["Equity"] + sorted(set(symbols) - known)}
    return render(request, "portfolio/options.html", {
        "assets": assets,
        "watchlist": watches, "today": timezone.localdate(timezone=NEW_YORK),
    })


def chain_data(snapshot, now, cached):
    today = datetime.fromtimestamp(now, NEW_YORK).date()
    expiry = snapshot["expiry"]
    dte = (datetime.strptime(expiry, "%Y%m%d").date() - today).days
    stock = snapshot["stock"]
    spot, mode, at = feed.stock_price(stock, now, cached)
    close = stock.get("close")
    change = spot / close - 1 if spot and close and mode != "previous close" else None
    rows = [feed.reading(raw, now, cached) for raw in snapshot["options"]]
    chain = sorted((q for q in rows if q["expiry"] == expiry and q["strike"] in snapshot["strikes"]),
                   key=lambda q: q["strike"])
    term, iv = [], None
    if spot and snapshot["strikes"]:
        atm = snapshot.get("atm") or min(snapshot["strikes"], key=lambda k: abs(k - spot))
        for date in sorted({q["expiry"] for q in rows}):
            calls = [q for q in rows if q["expiry"] == date and q["right"] == "C" and q["strike"] == atm]
            if not calls:
                continue
            q = min(calls, key=lambda r: abs(r["strike"] - spot))
            if q.get("iv") is not None:
                term.append(dict(expiry=date, strike=q["strike"], iv=q["iv"], status=q["model_status"]))
                if date == expiry and q["strike"] == atm:
                    iv = q["iv"]
    move = expected_move(spot, iv, dte)
    for q in chain:
        q.update(analyze(q, spot, move))
    return {**snapshot, "options": chain, "spot": spot, "spot_status": mode, "spot_at": at,
            "change": change, "days": dte, "atm_iv": iv, "move": move, "term": term,
            "status": "cached" if cached else "ready"}


@login_required
@never_cache
@require_GET
def option_chain(request):
    form = Selection(request.GET)
    if not form.is_valid():
        return JsonResponse({"error": "Check the ticker, date and number of strikes."}, status=400)
    data = form.cleaned_data
    symbol = data["symbol"].upper()
    expiry = data["expiry"]
    if expiry and expiry < timezone.localdate(timezone=NEW_YORK):
        return JsonResponse({"error": "This contract has expired."}, status=400)
    selection = (symbol, expiry.strftime("%Y%m%d") if expiry else "", data["depth"],
                 float(data["center"] or 0), data["term"] == "1")
    cache = caches["market_data"]
    key = feed.snapshot_key(selection)
    if not feed.requests(cache, (request.user.pk, data["tab"]), selection):
        return JsonResponse({"error": "Subscription queue full. Retry shortly."}, status=429)
    error = cache.get(key + ":error")
    if error:
        return JsonResponse({"error": error}, status=422)
    live = cache.get(key)
    snapshot = live or cache.get(key + ":saved")
    if not snapshot or snapshot["expiry"] < timezone.localdate(timezone=NEW_YORK).strftime("%Y%m%d"):
        return JsonResponse({"status": "waiting"})
    return JsonResponse(chain_data(snapshot, time(), not live), json_dumps_params={"allow_nan": False})


@login_required
@require_POST
def option_watchlist(request):
    conid = request.POST.get("conid", "")
    if not conid.isascii() or not conid.isdigit() or len(conid) > 15:
        return JsonResponse({"error": "Invalid contract."}, status=400)
    action = request.POST.get("action")
    if action == "remove":
        OptionWatchlist.objects.filter(owner=request.user, conid=int(conid)).delete()
    elif action == "add":
        contract = caches["market_data"].get(f"options:contract:{int(conid)}")
        today = timezone.localdate(timezone=NEW_YORK)
        if not contract or contract["expiration"] < today.strftime("%Y%m%d"):
            return JsonResponse({"error": "Refresh the chain to confirm this contract."}, status=400)
        values = {**contract, "expiration": datetime.strptime(contract["expiration"], "%Y%m%d").date()}
        OptionWatchlist.objects.get_or_create(owner=request.user, conid=int(conid), defaults=values)
    else:
        return JsonResponse({"error": "Invalid action."}, status=400)
    return JsonResponse({"ok": True})

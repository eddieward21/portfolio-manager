from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import caches
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import paper_trading as simulator
from .portfolio_scope import is_paper, paper_accounts
from .views import ResearchForm


class OrderForm(ResearchForm):
    account_id = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    side = forms.ChoiceField(choices=[("buy", "Buy"), ("sell", "Sell")])
    quantity = forms.IntegerField(min_value=1, max_value=10**9)
    request_id = forms.UUIDField()


@login_required
@require_POST
def portfolio_mode(request):
    mode = request.POST.get("mode")
    if mode not in ("live", "paper"):
        raise Http404
    if mode == "paper":
        try:
            simulator.open_account(request.user)
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("dashboard")
    request.session["portfolio_mode"] = mode
    return redirect("dashboard")


@login_required
@never_cache
@require_GET
def paper_quote(request):
    if not is_paper(request):
        raise Http404
    account = paper_accounts().filter(connection__owner=request.user).first()
    if not account or request.GET.get("account_id") != str(account.pk):
        raise Http404
    form = ResearchForm(request.GET)
    if not form.is_valid():
        return JsonResponse({"status": "Enter a valid US ticker."}, status=400)
    symbol = form.cleaned_data["symbol"].upper().replace(".", "-")
    now = timezone.now()
    if not simulator.session_open(now):
        return JsonResponse({"status": "Market closed. Orders require a live regular-session quote."})
    cache = caches["market_data"]
    cache.set(simulator.demand_key(account.pk), symbol, timeout=20)
    quote = simulator.live_quote(symbol, now)
    if not quote:
        cached = cache.get(simulator.quote_key(symbol))
        status = cached["status"] if cached and cached["status"] != "live" else "Waiting for live IBKR bid and ask…"
        return JsonResponse({"status": status})
    return JsonResponse(quote)


@login_required
@require_POST
def paper_order(request):
    if not is_paper(request):
        raise Http404
    form = OrderForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Check the symbol, side and whole share quantity.")
    else:
        data = form.cleaned_data
        data["symbol"] = data["symbol"].upper().replace(".", "-")
        try:
            fill = simulator.execute(request.user, **data)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Simulated {fill.kind} · {fill.quantity} {data['symbol']} at ${fill.unit_price}")
    return redirect("dashboard")


@login_required
@require_POST
def paper_reset(request):
    if not is_paper(request) or request.POST.get("confirm") != "reset":
        raise Http404
    try:
        simulator.open_account(request.user, reset_id=int(request.POST.get("account_id", "")))
    except ValueError:
        messages.error(request, "Paper account changed. Reload before resetting.")
    else:
        messages.success(request, "Previous account archived. Paper balance reset to $1,000,000.")
    return redirect("dashboard")

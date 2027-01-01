"""Staff-only operational snapshot. Read existing observations without requesting feeds."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from time import perf_counter
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.core.cache import caches
from django.core.cache import cache as local_cache
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Max
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .integrations import bond_snapshots, ibkr_equities, ibkr_fx, ibkr_market_overview, ibkr_options
from .management.commands.stream_ibkr_equities import requested_symbols
from .management.commands.sync_risk_data import LAST_SYNC, held_securities, latest_holdings
from .market_calendar import NEW_YORK, market_close
from .models import BenchmarkClose, BrokerConnection, FactorReturn, HistoryJob, SofrObservation
from .paper_trading import demand_key, live_quote, session_open
from .portfolio_scope import paper_accounts

WORKERS = {"portfolio": ("Portfolio", 120), "equities": ("Equity", 90), "bonds": ("Bonds", 90),
           "fx": ("FX", 90), "options": ("Options", 90), "paper": ("Paper trading", 60), "history": ("History reconstruction", 120)}
JOBS = {"SPX": "SPX sampling", "Plaid": "Plaid sync", "sync_sp500": "S&P 500 history",
        "sync_sp500_close": "S&P 500 closing price",
        "sync_sofr": "SOFR sync", "risk": "Risk sync"}


def stamp(value):
    if not value:
        return "—"
    if isinstance(value, (float, int)):
        value = datetime.fromtimestamp(value, NEW_YORK)
    return value.astimezone(NEW_YORK).strftime("%b %d · %H:%M:%S")


def workers(cache, now, add, events):
    reports = cache.get_many(["monitor:" + name for name in (*WORKERS, *JOBS)])
    for key in (*WORKERS, *JOBS):
        data = reports.get("monitor:" + key, {})
        label, limit = WORKERS.get(key, (JOBS.get(key), None))
        failed = data.get("failures", 0)
        if data.get("failed"):
            events.append((data["failed"], label, data["error"]))
        if data.get("success") and (not limit or data.get("failed")):
            events.append((data["success"], label, "Successful cycle"))
        if not limit:
            if key == "risk" and not failed:
                continue  # Full refresh timestamp also survives worker restarts.
            if failed:
                add("Scheduled jobs", label, "Retry pending", stamp(data["failed"]),
                    f"{data['error']} · Last success {stamp(data.get('success'))}", "error")
            else:
                add("Scheduled jobs", label, "Success" if data else "No report", stamp(data.get("success")),
                    "Last successful run", "ok" if data else "idle")
            continue
        state = data.get("state", "Unknown")
        late = data and now.timestamp() - data["beat"] > limit
        status = "Unresponsive" if late else "Retrying" if failed and state != "Idle" else state
        detail = f"Last successful cycle {stamp(data.get('success'))}"
        if failed:
            detail += f" · {failed} failures · {data['error']}"
        level = "idle" if state == "Idle" else "ok"
        if not data or failed:
            level = "warning"
        if late:
            level = "error"
        add("Background processes", label, status, stamp(data.get("beat")), detail, level)


def feeds(cache, now, add):
    opened = session_open(now)
    section = "Market data"
    gateway = bond_snapshots.gateway_status(cache, now)
    state = gateway["state"]
    status = {"attention": "Check sign-in", "reconnecting": "Reconnecting", "unknown": "Unknown"}
    add(section, "IB Gateway", status.get(state, "Connected"), stamp(gateway.get("since")),
        "Offline 5+ min · Check authentication on the Windows VM" if state == "attention" else "Via bond worker",
        "error" if state == "attention" else "warning" if state in status else "ok")

    def coverage(label, count, total, latest, rule, requested=False):
        if not opened and not count:
            status, level = "Outside session", "idle"
        elif requested and not total:
            status, level = "No requests", "idle"
        elif not count:
            status, level = "Stale" if latest else "Unavailable", "warning"
        else:
            status, level = ("Live", "ok") if count == total else ("Partial", "warning")
        add(section, label, status, stamp(latest), f"{count}/{total} fresh · {rule}", level)

    bonds = (bond_snapshots.read_snapshot(cache) or {}).get("securities", [])
    last = max((datetime.fromisoformat(r["quote_at"]) for r in bonds if r.get("quote_at")), default=None)
    coverage("Bond prices", gateway.get("fresh", 0), len(bonds), last, "60s")
    symbols = requested_symbols(cache, worker=False)
    bars = cache.get_many([ibkr_equities.stream_key(s) for s in symbols]).values() if symbols else []
    coverage("Equity bars", sum(ibkr_equities.fresh(b, now) for b in bars), len(symbols),
             max((b["as_of"] / 1000 for b in bars), default=None), "15s", True)
    tickets = [demand_key(pk) for pk in paper_accounts().values_list("pk", flat=True)]
    wanted = set(cache.get_many(tickets).values()) if tickets else set()
    wanted.update(latest_holdings().filter(security__provider="paper").values_list("security__ticker", flat=True))
    quotes = [q for symbol in wanted if (q := live_quote(symbol, now))]
    coverage("Paper quotes", len(quotes), len(wanted), max((q["received"] for q in quotes), default=None),
             "15s · two-sided", True)
    fx = ibkr_fx.snapshot(cache, now)
    fresh = sum(q["status"] == "live" for q in fx.values())
    latest = max((q["at"] for q in fx.values() if q["at"]), default=None)
    histories = ibkr_fx.histories(cache)
    recent = sum(0 <= now.timestamp() - h["updated"] < 7200 for h in histories.values())
    complete = fresh == recent == len(fx)
    add(section, "FX quotes and history", "Live" if complete else "Partial" if latest else "Unavailable",
        stamp(latest), f"{fresh}/{len(fx)} live · {recent}/{len(fx)} histories refreshed within 2h",
        "ok" if complete else "warning")
    stats = cache.get(ibkr_options.HEALTH)
    if stats and stats["active"]:
        coverage("Option underlyings", stats["fresh_stocks"], stats["stocks"], stats["stock_at"], "15s")
        coverage("Option quotes", stats["prices"], stats["total"], stats["latest"], "15s")
        coverage("Option Greeks", stats["models"], stats["total"], stats["model_at"], "15s")
        add(section, "Options subscriptions", "At capacity" if stats["limited"] else "Active", "—",
            f"{stats['active']}/{stats['limit']} lines including underlyings", "warning" if stats["limited"] else "ok")
    else:
        waiting = ibkr_options.requests(cache)
        add(section, "Options subscriptions", "Waiting" if waiting else "Idle", "—", "On demand",
            "warning" if waiting else "idle")
    spx = ibkr_market_overview.snapshot(cache)["indices"]["SPX"]
    at = datetime.fromisoformat(spx["as_of"]).timestamp() if spx.get("as_of") else spx.get("received")
    live = spx["status"] == "live" and at and 0 <= now.timestamp() - at <= 90
    coverage("SPX index", int(bool(live)), 1, at, "90s")


def daily(now, add):
    today = now.astimezone(NEW_YORK).date()
    sessions = [today - timedelta(days=i) for i in range(1, 15)]
    previous, prior = [day for day in sessions if market_close(day)][:2]
    close = market_close(today)
    expected = today if close and now >= close + timedelta(hours=2) else previous

    def check(label, latest, due):
        ok = latest and latest >= due
        add("Daily observations", label, "Current" if ok else "Check data", latest or "—",
            f"Expected from {due}", "ok" if ok else "warning")

    benchmark = BenchmarkClose.objects.filter(symbol="^SP500TR").aggregate(last=Max("session_date"))
    check("S&P 500 Total Return", benchmark["last"], expected)
    check("30-day average SOFR", SofrObservation.objects.aggregate(Max("observation_date"))["observation_date__max"], prior)
    check("Fama–French factors", FactorReturn.objects.aggregate(Max("session_date"))["session_date__max"], today - timedelta(days=14))
    dates = list(held_securities().annotate(last=Max("risk_prices__session_date")).values_list("last", flat=True))
    ready = sum(bool(day and day >= previous) for day in dates)
    add("Daily observations", "Held USD stocks & ETFs", "Idle" if not dates else "Current" if ready == len(dates) else "Partial",
        max(filter(None, dates), default="—"), f"{ready}/{len(dates)} through {previous}",
        "idle" if not dates else "ok" if ready == len(dates) else "warning")


def accounts(user, now, add):
    connections = BrokerConnection.objects.filter(owner=user).exclude(status="disabled").annotate(
        latest=Max("accounts__valuations__valuation_date"))
    for item in connections:
        paper = item.provider == "paper"
        last = item.last_successful_sync_at
        status = item.get_status_display()
        if item.status == "active" and item.provider == "plaid" and (not last or now - last > timedelta(minutes=5)):
            status = "Sync overdue"
        elif not item.latest and item.status == "active":
            status = "No valuation"
        add("Your brokerage connections", item.institution_name or item.get_provider_display(), status,
            "Simulated" if paper else stamp(last), f"Latest valuation {item.latest or '—'}",
            "ok" if status == "Active" and item.latest else "warning")
    jobs = HistoryJob.objects.filter(connection__owner=user, connection__status="active")
    for job in jobs.exclude(state="estimated").select_related("connection"):
        overdue = job.due and now - job.due > timedelta(minutes=2)
        add("History queue", job.connection.institution_name, "Overdue" if overdue else job.state.title(),
            stamp(job.due), f"Due / lease expiry · {job.attempts} attempts",
            "warning" if overdue or job.state in ("waiting", "review") else "idle")


def migration_status():
    executor = MigrationExecutor(connection)
    return len(executor.migration_plan(executor.loader.graph.leaf_nodes())), stamp(timezone.now())


def snapshot(user):
    now = timezone.now()
    groups, counts, events = defaultdict(list), Counter(), []

    def add(section, label, state, observed, detail, level="ok"):
        groups[section].append((label, state, observed, detail, level))
        counts[level] += 1

    add("Background processes", "Django", "Responding", stamp(now), "Monitoring request served")
    try:
        start = perf_counter()
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        add("Infrastructure", connection.display_name, "Connected", stamp(now), f"{(perf_counter()-start)*1000:.1f} ms")
        pending, checked = local_cache.get_or_set("monitor:migrations", migration_status, 60)
        add("Infrastructure", "Migrations", "Pending" if pending else "Current", checked,
            f"{pending} pending", "warning" if pending else "ok")
        daily(now, add)
        accounts(user, now, add)
    except DatabaseError:
        add("Infrastructure", "Database checks", "Failed", stamp(now), "Check database and schema", "error")
    try:
        cache = caches["market_data"]
        token = uuid4().hex
        cache.set("monitor:probe:" + token, token, 15)
        if cache.get("monitor:probe:" + token) != token:
            raise RuntimeError
        cache.delete("monitor:probe:" + token)
        add("Infrastructure", "Market data cache", "Available", stamp(now), type(cache).__name__)
        workers(cache, now, add, events)
        last = cache.get(LAST_SYNC)
        recent = last and now - last < timedelta(hours=36)
        add("Scheduled jobs", "Full risk refresh", "Recent" if recent else "Check sync",
            stamp(last), "Daily", "ok" if recent else "warning")
        feeds(cache, now, add)
    except Exception:
        add("Infrastructure", "Telemetry", "Unavailable", stamp(now), "Check cache and feed workers", "error")
    return {"groups": dict(groups), "counts": dict(counts), "issues": counts["warning"] + counts["error"],
            "checked": stamp(now), "events": [(stamp(t), name, event) for t, name, event in sorted(events, reverse=True)[:10]]}


@login_required
@never_cache
@require_GET
def monitoring(request):
    if not request.user.is_staff:
        raise PermissionDenied
    data = snapshot(request.user)
    if request.GET.get("badge"):
        return JsonResponse({"issues": data["issues"]})
    template = "monitor_results" if request.GET.get("refresh") else "monitoring"
    return render(request, f"portfolio/{template}.html", data)

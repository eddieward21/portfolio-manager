"""Maintain one New York valuation per account and a separate intraday SPX mark."""

from collections import defaultdict, deque
from datetime import datetime, time, timedelta
import os
from threading import Thread
from time import monotonic, sleep

from django.conf import settings
from django.core.cache import caches
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, close_old_connections, reset_queries, transaction
from django.utils import timezone

from portfolio.telemetry import report

from portfolio.integrations import plaid
from portfolio.integrations.ibkr_market_overview import DEMAND, snapshot, valid
from portfolio.market_calendar import NEW_YORK, market_close
from portfolio.models import AccountValuation, BenchmarkClose

from .snapshot_plaid import connection_queryset, save_snapshots
from .snapshot_plaid_close import holdings_ready, save_close
from .sync_plaid_trades import save_and_reconcile
from .sync_risk_data import LAST_SYNC
from .sync_sp500 import SYMBOL


def job_name(key):
    if isinstance(key, tuple):
        command, closing = key
        return command + ("_close" if closing else "")
    return key


def sample_spx(now, cache):
    cache.set(DEMAND, True, timeout=30)
    quote = snapshot(cache)["indices"]["SPX"]
    if quote["status"] != "live" or not valid(quote.get("value")):
        return
    stamp = datetime.fromisoformat(quote["as_of"]) if quote.get("as_of") else datetime.fromtimestamp(
        quote["received"], NEW_YORK
    )
    day = now.astimezone(NEW_YORK).date()
    close = market_close(day)
    if not close or not datetime.combine(day, time(9, 30), NEW_YORK) <= stamp <= close:
        return
    if not 0 <= (now - stamp).total_seconds() <= 90:
        return
    key = {"symbol": "SPX", "session_date": day}
    if not BenchmarkClose.objects.filter(**key, close=quote["value"]).exists():
        BenchmarkClose.objects.update_or_create(**key, defaults={"close": quote["value"]})
    report("SPX", success=True)


def limit_pages(times):
    # Each transaction page counts separately. Leave room for manual requests.
    if len(times) == times.maxlen:
        delay = times[0] + 61 - monotonic()
        if delay > 0:
            sleep(delay)
    times.append(monotonic())


class Command(BaseCommand):
    help = "Poll Plaid and the IBKR equity stream every five seconds."

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pages = defaultdict(lambda: deque(maxlen=26))
        self.previous = {}
        self.completed = {}
        self.retry = {}

        self.risk_thread = None
        self.next_risk_check = 0

    def schedule_risk(self, day):
        if self.risk_thread and self.risk_thread.is_alive():
            return
        if monotonic() < self.next_risk_check or self.completed.get("risk") == day:
            return

        def refresh():
            try:
                last = caches["market_data"].get(LAST_SYNC)
                if not last or last.astimezone(NEW_YORK).date() < day:
                    call_command("sync_risk_data", stdout=self.stdout, stderr=self.stderr)
                self.completed["risk"] = day
            except Exception as exc:
                report("risk", "Retrying", error=exc)
                self.stderr.write(f"Risk sync failed ({type(exc).__name__}). Retrying in one hour.")
                self.next_risk_check = monotonic() + 3600
            finally:
                connections.close_all()

        self.risk_thread = Thread(target=refresh, name="risk-sync", daemon=True)
        self.risk_thread.start()

    def run_job(self, name, action):
        if monotonic() < self.retry.get(name, 0):
            return
        try:
            action()
        except Exception as exc:
            report(job_name(name), "Retrying", error=exc)
            self.stderr.write(f"{name} failed ({type(exc).__name__}). Retrying in 60s.")
            self.retry[name] = monotonic() + 60

    def daily(self, command, day, **options):
        key = (command, bool(options))
        if self.completed.get(key) != day:
            def run():
                call_command(command, **options)
                report(job_name(key), success=True)
                self.completed[key] = day
            self.run_job(key, run)

    def sync(self, day, close):
        connections = list(connection_queryset().prefetch_related("accounts"))
        if not connections:
            return
        cipher = plaid.token_cipher()
        history = self.completed.get("history") != day
        first = day - timedelta(days=28 if history else 2)
        start = day - timedelta(days=89 if history else 3)
        closing = bool(close and timezone.now() >= close and self.completed.get("close") != day
                       and BenchmarkClose.objects.filter(symbol=SYMBOL, session_date=day).exists())
        credentials, collected, activity = {}, {}, {}
        for item in connections:
            report("portfolio")
            pk = item.pk
            credentials[pk] = item.encrypted_access_token
            token = cipher.decrypt(item.encrypted_access_token.encode()).decode()
            updated = plaid.investments_last_updated_at(token)
            payload = plaid.fetch_holdings(token)
            observed = timezone.now()
            ids = [a.provider_account_id for a in item.accounts.all() if a.is_active]
            actual = {a["account_id"] for a in payload["accounts"] if a["type"] == "investment"}
            if not actual or not set(ids) <= actual:
                raise CommandError("Incomplete Plaid holdings.")
            collected[pk] = payload, observed
            if closing:
                closing = bool(updated and updated >= close and holdings_ready(payload, day, set(ids)))
            rows, securities, covered = plaid.fetch_investment_transactions(
                token, start, day, sorted(actual), before_page=lambda: limit_pages(self.pages[pk]),
            )
            activity[pk] = rows, securities, covered, updated

        # Never commit a partial portfolio or hold database locks during HTTP requests.
        with transaction.atomic():
            locked = connection_queryset().select_for_update()
            if {c.pk: c.encrypted_access_token for c in locked} != credentials:
                raise CommandError("Connections changed during poll.")
            if timezone.localdate(timezone=NEW_YORK) != day:
                return
            if history:
                # Freeze the last non-trading day's own marks, never today's prices.
                yesterday = day - timedelta(days=1)
                if market_close(yesterday) is None:
                    AccountValuation.objects.filter(
                        account__connection_id__in=credentials, valuation_date=yesterday,
                        status=AccountValuation.Status.PROVISIONAL, is_close_snapshot=False,
                        is_midnight_snapshot=False,
                    ).update(is_midnight_snapshot=True)
            if closing:
                save_close(day, collected, credentials)
            for pk, (payload, observed) in collected.items():
                rows, securities, covered, updated = activity[pk]
                previous = self.previous.get(pk)
                if not closing and (not previous or previous[:2] != (day, payload)):
                    save_snapshots(pk, payload, observed)
                save_and_reconcile(
                    pk, credentials[pk], rows, securities, covered, first, day, updated,
                    import_activity=history or not previous or previous[2:] != (rows, securities),
                )
            locked.update(last_successful_sync_at=timezone.now())
        report("Plaid", success=True)
        self.previous = {pk: (day, data[0], *activity[pk][:2]) for pk, data in collected.items()}
        self.completed["history"] = day
        if history:
            self.stdout.write(f"Completed first Plaid sync for {day} across {len(collected)} connections.")
        if closing:
            self.completed["close"] = day
            self.stdout.write(f"Verified portfolio close for {day}.")

    def tick(self):
        report("portfolio")
        reset_queries()
        close_old_connections()
        now = timezone.now()
        day = now.astimezone(NEW_YORK).date()
        close = market_close(day)
        self.run_job("SPX", lambda: sample_spx(now, caches["market_data"]))
        if close and now >= close and not BenchmarkClose.objects.filter(symbol=SYMBOL, session_date=day).exists():
            self.daily("sync_sp500", day, session_date=day)
        self.run_job("Plaid", lambda: self.sync(day, close))
        self.schedule_risk(day)
        for command in ("sync_sp500", "sync_sofr"):
            self.daily(command, day)
        report("portfolio", success=True)

    def handle(self, *args, **options):
        windows = os.name == "nt"
        path = settings.BASE_DIR / (".portfolio-worker.lock" if windows else "manage.py")
        with path.open("a+b" if windows else "rb") as lock:
            try:
                if windows:
                    import msvcrt
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, PermissionError) as exc:
                raise CommandError("Portfolio worker already running.") from exc
            self.stdout.write("Starting portfolio polling every five seconds.")
            try:
                while True:
                    started = monotonic()
                    self.run_job("poll", self.tick)
                    sleep(max(0, 5 - (monotonic() - started)))
            except KeyboardInterrupt:
                return

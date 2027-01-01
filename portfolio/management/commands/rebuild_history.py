import time
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.core.management.base import BaseCommand
from django.db import close_old_connections, transaction
from django.utils import timezone

from portfolio.telemetry import report

from portfolio.history import CurrentOnly, ReplayMismatch, Review, collect
from portfolio.integrations import plaid
from portfolio.models import AccountValuation, BrokerageAccount, HistoryJob, HoldingSnapshot, InvestmentTransaction, Security
from .snapshot_plaid import NEW_YORK, connection_queryset
from .sync_plaid_trades import save_activity


@transaction.atomic
def claim():
    now = timezone.now()
    job = HistoryJob.objects.select_for_update().filter(
        due__lte=now, connection__in=connection_queryset()
    ).order_by("due", "pk").first()
    if job:
        job.report = {}
        job.state = "running"
        job.message = "Checking transactions and prices"
        job.due = now + timedelta(minutes=30)
        job.lease = uuid4()
        job.attempts += 1
        job.save()
    return job


def check_record(record, total, cash, lines):
    if abs(record.net_equity - total) > max(Decimal("1"), abs(total) * Decimal("0.005")):
        raise Review("Recorded balance differs by more than tolerance")
    if record.cash_value is not None and abs(record.cash_value - cash) > Decimal("0.01"):
        raise Review("Recorded cash differs")
    observed = {h.security.provider_security_id: h.quantity for h in record.holdings.all()
                if h.security.asset_type != "cash" and h.quantity}
    if observed and (observed.keys() != lines.keys() or any(
            abs(q - lines[s][0]) > Decimal("0.00000001") for s, q in observed.items())):
        raise Review("Recorded positions differ")


def save_account(connection, account, key, history, rows, securities, sessions):
    if not account.is_active or account.currency != "USD":
        raise Review("Account settings changed")
    returned = {r["investment_transaction_id"] for r in rows if r["account_id"] == key}
    prior = InvestmentTransaction.objects.filter(
        account=account, trade_date__gte=min(history),
    ).exclude(provider_transaction_id__in=returned)
    if prior.exists():
        raise Review("Previously saved transactions missing from response")
    save_activity({key: account}, rows, securities)
    cache = {}
    existing = {v.valuation_date: v for v in AccountValuation.objects.filter(
        account=account, valuation_date__range=(min(history), max(history))
    ).prefetch_related("holdings__security")}
    pending = []
    checks = 0
    for day, (total, cash, flow, lines) in history.items():
        if day.day == 1:
            report("history", "Processing")
        record = existing.get(day)
        if record:
            if record.status == AccountValuation.Status.CONFIRMED or record.is_close_snapshot:
                check_record(record, total, cash, lines)
                checks += 1
            if (record.status != AccountValuation.Status.ESTIMATED or record.is_close_snapshot
                    or record.is_midnight_snapshot or not record.plaid_flow_reconciled):
                continue
            record.holdings.all().delete()
        else:
            record = AccountValuation(account=account, valuation_date=day)
        record.status = AccountValuation.Status.ESTIMATED
        record.observed_at = timezone.now()
        record.market_session = sessions[day]
        record.net_equity = total
        record.cash_value = cash
        record.net_external_flow = flow
        record.plaid_flow_reconciled = True
        record.save()
        for sid, (qty, price, asof) in lines.items():
            if sid not in cache:
                info = securities[sid]
                cache[sid], _ = Security.objects.get_or_create(
                    provider=connection.provider, provider_security_id=sid,
                    defaults={"ticker": info["ticker_symbol"], "asset_type": info["type"],
                              "name": info.get("name") or info["ticker_symbol"]},
                )
            pending.append(HoldingSnapshot(
                valuation=record, security=cache[sid], quantity=qty, unit_price=price,
                price_as_of=asof, market_value=qty * price,
            ))
    HoldingSnapshot.objects.bulk_create(pending, batch_size=500)
    return {"state": "estimated", "replay": "passed", "checks": checks,
            "hourly": list(getattr(history, "hourly", {})),
            "start": min(history).isoformat(), "end": max(history).isoformat()}


def publish(job, original, result):
    metadata, rows, securities, results, sessions = result
    summaries = {}
    for key, item in metadata.items():
        with transaction.atomic():
            connection = connection_queryset().select_for_update().filter(
                pk=original.pk, owner_id=original.owner_id,
                encrypted_access_token=original.encrypted_access_token,
            ).first()
            locked = HistoryJob.objects.select_for_update().filter(pk=job.pk, lease=job.lease).first()
            if not locked or not connection:
                return
            account, _ = BrokerageAccount.objects.get_or_create(
                connection=connection, provider_account_id=key,
                defaults={"name": item["name"], "mask": item.get("mask") or ""},
            )
            history = results[key]
            try:
                if isinstance(history, Review):
                    raise history
                with transaction.atomic():
                    summary = save_account(connection, account, key, history, rows, securities, sessions)
            except CurrentOnly as exc:
                summary = {"state": "current", "replay": "not_run", "reason": str(exc)}
            except Exception as exc:
                if not isinstance(exc, Review):
                    report("history", "Account publication failed", error=exc)
                replay = "passed"
                if isinstance(history, Review):
                    replay = "failed" if isinstance(history, ReplayMismatch) else "not_run"
                summary = {"state": "review", "replay": replay,
                           "reason": str(exc) if isinstance(exc, Review) else "Account publication failed"}
            summaries[str(account.pk)] = summary
            locked.report = summaries
            if len(summaries) == len(metadata):
                failures = sum(r["state"] == "review" for r in summaries.values())
                locked.lease = locked.due = None
                if failures:
                    schedule_retry(locked, f"{failures} of {len(metadata)} accounts need attention")
                else:
                    limited = sum(r["state"] == "current" for r in summaries.values())
                    locked.state = "estimated" if not limited else "limited"
                    locked.message = (f"{limited} of {len(metadata)} accounts have current data only"
                                      if limited else "Estimated from available activity")
            locked.save()
    return locked.state


def schedule_retry(job, message):
    delay = {1: 5, 2: 60, 3: 360}.get(job.attempts)
    job.lease = None
    job.state = "waiting" if delay else "review"
    job.due = timezone.now() + timedelta(minutes=delay) if delay else None
    job.message = message + (" · retry scheduled" if delay else " · review required")


def run_one():
    job = claim()
    if not job:
        return False
    report("history", "Processing")
    try:
        connection = job.connection
        token = plaid.token_cipher().decrypt(connection.encrypted_access_token.encode()).decode()
        excluded = connection.accounts.filter(is_active=False).values_list("provider_account_id", flat=True)
        result = collect(token, timezone.now().astimezone(NEW_YORK).date(), excluded)
        state = publish(job, connection, result)
        if state == "estimated":
            report("history", success=True)
        elif state:
            report("history", state)
    except Exception as exc:
        report("history", "Retrying", error=exc)
        lease = job.lease
        schedule_retry(job, str(exc) if isinstance(exc, Review) else f"History unavailable ({type(exc).__name__})")
        HistoryJob.objects.filter(pk=job.pk, lease=lease).update(
            state=job.state, lease=None, due=job.due, message=job.message,
        )
    return True


class Command(BaseCommand):
    help = "Process queued Plaid history requests"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, **options):
        while True:
            close_old_connections()
            processed = run_one()
            if options["once"]:
                return
            if not processed:
                report("history", "Idle")
                time.sleep(10)

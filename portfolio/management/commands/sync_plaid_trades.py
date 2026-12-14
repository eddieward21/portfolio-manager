from collections import defaultdict
from datetime import date, time, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from cryptography.fernet import InvalidToken
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from portfolio.integrations import plaid
from portfolio.models import AccountValuation, BrokerConnection, InvestmentTransaction, Security


NEW_YORK = ZoneInfo("America/New_York")
EXTERNAL_CASH = {"deposit", "withdrawal", "contribution", "distribution", "transfer"}
INTERNAL_CASH = {
    "dividend", "dividend reinvestment", "non-qualified dividend", "qualified dividend",
    "unqualified gain", "interest", "interest receivable", "interest reinvestment",
    "long-term capital gain", "long-term capital gain reinvestment",
    "short-term capital gain", "short-term capital gain reinvestment", "return of principal",
    "tax", "tax withheld",
}


def optional_decimal(value):
    if value is None:
        return None
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("Non-finite Plaid amount")
    return amount


def transaction_kind(row):
    kind = InvestmentTransaction.Kind
    provider_type = row.get("type")
    subtype = row.get("subtype")
    if provider_type in {"buy", "sell"} and subtype in EXTERNAL_CASH:
        return kind.OTHER  # A combined trade and transfer does not isolate the flow.
    if provider_type in {"buy", "sell", "fee"}:
        return kind(provider_type)
    if provider_type == "cancel":
        return kind.CANCELLATION
    if provider_type in {"cash", "transfer"} and subtype in EXTERNAL_CASH:
        return kind.TRANSFER
    if subtype == "split" and provider_type == "transfer":
        return kind.SPLIT
    if provider_type == "cash" and subtype in INTERNAL_CASH:
        if "interest" in subtype:
            return kind.INTEREST
        if subtype in {"tax", "tax withheld"}:
            return kind.FEE
        return kind.DIVIDEND
    return kind.OTHER


def save_activity(accounts, rows, securities):
    saved = 0
    for row in rows:
        account = accounts.get(row["account_id"])
        if account is None:
            continue

        kind = transaction_kind(row)
        currency = row.get("iso_currency_code") or ""
        if not currency and not row.get("unofficial_currency_code"):
            currency = account.currency
        amount = optional_decimal(row.get("amount"))
        security = None
        security_id = row.get("security_id")
        if security_id:
            details = securities.get(security_id, {})
            security, _ = Security.objects.get_or_create(
                provider=BrokerConnection.Provider.PLAID,
                provider_security_id=security_id,
                defaults={
                    "ticker": details.get("ticker_symbol") or "",
                    "name": details.get("name") or row.get("name") or security_id,
                    "asset_type": details.get("type") or "",
                    "currency": details.get("iso_currency_code") or currency or account.currency,
                    "sector": details.get("sector") or "",
                    "industry": details.get("industry") or "",
                },
            )

        InvestmentTransaction.objects.update_or_create(
            account=account,
            provider_transaction_id=row["investment_transaction_id"],
            defaults={
                "security": security,
                "trade_date": date.fromisoformat(row["date"]),
                "kind": kind,
                "provider_subtype": row.get("subtype") or "",
                "quantity": optional_decimal(row.get("quantity")),
                "unit_price": optional_decimal(row.get("price")),
                "cash_amount": -amount if amount is not None and currency else None,
                "fees": optional_decimal(row.get("fees")),
                "currency": currency,
                "raw_payload": row,
            },
        )
        saved += 1

    # A cancellation can appear before the transaction it cancels in the response.
    for row in rows:
        account = accounts.get(row["account_id"])
        canceled_id = row.get("cancel_transaction_id")
        if row.get("type") != "cancel" or account is None or not canceled_id:
            continue
        canceled = InvestmentTransaction.objects.filter(
            account=account, provider_transaction_id=canceled_id,
        ).first()
        if canceled:
            InvestmentTransaction.objects.filter(pk=canceled.pk).update(is_canceled=True)
            InvestmentTransaction.objects.filter(
                account=account, provider_transaction_id=row["investment_transaction_id"],
            ).update(cancels_transaction=canceled)

    return saved


def posting_cutoff(valuation):
    if valuation.is_midnight_snapshot:
        return valuation.valuation_date
    if valuation.market_session is not None:
        if valuation.market_session <= valuation.valuation_date:
            return valuation.market_session
        return None
    observed = valuation.observed_at.astimezone(NEW_YORK)
    if observed.time() >= time(16) and observed.date() == valuation.valuation_date:
        return observed.date()
    return None


def activity_by_date(rows, accounts):
    events = defaultdict(list)
    ids = [row["investment_transaction_id"] for row in rows]
    canceled = set(
        InvestmentTransaction.objects.filter(
            account__in=accounts.values(), provider_transaction_id__in=ids, is_canceled=True,
        ).values_list("provider_transaction_id", flat=True)
    )
    for row in rows:
        account = accounts.get(row["account_id"])
        if account is None or row["investment_transaction_id"] in canceled:
            continue
        kind = transaction_kind(row)
        value = Decimal("0")
        amount = optional_decimal(row.get("amount"))
        if kind == InvestmentTransaction.Kind.TRANSFER:
            subtype = row.get("subtype")
            valid_sign = amount is not None and (
                (subtype in {"deposit", "contribution"} and amount < 0)
                or (subtype in {"withdrawal", "distribution"} and amount > 0)
                or (subtype == "transfer" and amount != 0)
            )
            if valid_sign and not row.get("security_id") and row.get("iso_currency_code") == account.currency:
                value = -amount
            else:
                value = None
        elif kind == InvestmentTransaction.Kind.OTHER or (
            kind == InvestmentTransaction.Kind.CANCELLATION
            and not row.get("cancel_transaction_id")
        ):
            value = None

        events[account.pk].append((date.fromisoformat(row["date"]), value))
    return events


def reconcile_flows(accounts, rows, first_date, last_date, updated_at):
    if updated_at is None or timezone.is_naive(updated_at):
        return 0

    # Limit automatic reconciliation to the recent window, including during
    # Plaid's initial asynchronous Investments history load.
    # The current day is provisional and can be revised by a later sync.
    covered_through = min(last_date, updated_at.astimezone(NEW_YORK).date())
    events = activity_by_date(rows, accounts)
    valuations = AccountValuation.objects.filter(
        account__in=accounts.values(), valuation_date__range=(first_date, covered_through),
    ).order_by("account_id", "valuation_date")
    previous_by_account = {}
    changes = []
    for current in valuations:
        previous = previous_by_account.get(current.account_id)
        previous_by_account[current.account_id] = current
        if previous is None or previous.valuation_date != current.valuation_date - timedelta(days=1):
            continue
        if current.net_external_flow is not None and not current.plaid_flow_reconciled:
            continue  # Preserve manually supplied flows.

        start_cutoff = posting_cutoff(previous)
        end_cutoff = posting_cutoff(current)
        if start_cutoff is not None and end_cutoff is not None and start_cutoff < end_cutoff:
            values = [
                value for posted, value in events[current.account_id]
                if start_cutoff < posted <= end_cutoff
            ]
            flow = None if None in values else sum(values, Decimal("0"))
        else:
            # Even when the cutoff time is uncertain, no possible transfer in
            # the surrounding posting dates means the interval had zero flow.
            earliest = (
                start_cutoff + timedelta(days=1) if start_cutoff is not None
                else previous.valuation_date - timedelta(days=1)
            )
            latest = end_cutoff if end_cutoff is not None else current.valuation_date
            if earliest > latest:
                earliest = latest
            has_possible_flow = any(
                earliest <= posted <= latest and value != 0
                for posted, value in events[current.account_id]
            )
            flow = None if has_possible_flow else Decimal("0")
        if current.net_external_flow != flow or current.plaid_flow_reconciled != (flow is not None):
            current.net_external_flow = flow
            current.plaid_flow_reconciled = flow is not None
            changes.append(current)

    AccountValuation.objects.bulk_update(changes, ["net_external_flow", "plaid_flow_reconciled"])
    return len(changes)


@transaction.atomic
def save_and_reconcile(connection_id, access_token_ciphertext, rows, securities,
                       covered_ids, first_date, last_date, updated_at):
    connection = BrokerConnection.objects.select_for_update().get(pk=connection_id)
    if (connection.status != BrokerConnection.Status.ACTIVE
            or connection.owner_id is None
            or connection.encrypted_access_token != access_token_ciphertext):
        return 0, 0
    accounts = {
        account.provider_account_id: account
        for account in connection.accounts.filter(is_active=True)
    }
    saved = save_activity(accounts, rows, securities)
    covered = {key: account for key, account in accounts.items() if key in covered_ids}
    changed = reconcile_flows(covered, rows, first_date, last_date, updated_at)
    return saved, changed


class Command(BaseCommand):
    help = "Sync Plaid investment activity and reconcile available snapshot cash flows."

    def handle(self, *args, **options):
        end_date = timezone.localdate(timezone=NEW_YORK)
        start_date = end_date - timedelta(days=89)
        flow_start_date = end_date - timedelta(days=28)
        connections = BrokerConnection.objects.filter(
            provider=BrokerConnection.Provider.PLAID,
            status=BrokerConnection.Status.ACTIVE,
            owner__isnull=False,
        ).prefetch_related("accounts")

        try:
            cipher = plaid.token_cipher()
        except plaid.PlaidError as exc:
            raise CommandError(str(exc)) from exc

        saved = changed = failed = 0
        for connection in connections:
            account_ids = [
                account.provider_account_id for account in connection.accounts.all()
                if account.is_active
            ]
            if not account_ids:
                continue

            try:
                access_token = cipher.decrypt(connection.encrypted_access_token.encode()).decode()
                try:
                    updated_at = plaid.investments_last_updated_at(access_token)
                except plaid.PlaidError:
                    updated_at = None
                    self.stderr.write(
                        f"Connection {connection.pk}: Plaid update status unavailable."
                    )
                rows, securities, covered_ids = plaid.fetch_investment_transactions(
                    access_token, start_date, end_date, account_ids,
                )
                imported, reconciled = save_and_reconcile(
                    connection.pk, connection.encrypted_access_token, rows, securities,
                    covered_ids, flow_start_date, end_date, updated_at,
                )
                saved += imported
                changed += reconciled
            except (plaid.PlaidError, InvalidToken, InvalidOperation,
                    KeyError, TypeError, ValueError) as exc:
                failed += 1
                self.stderr.write(f"Connection {connection.pk} failed ({type(exc).__name__}).")

        self.stdout.write(f"Saved or updated {saved} investment transaction(s).")
        self.stdout.write(f"Updated cash flows on {changed} snapshot(s).")
        if failed:
            raise CommandError(f"{failed} Plaid connection(s) failed.")

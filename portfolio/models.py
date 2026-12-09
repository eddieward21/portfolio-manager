from django.db import models

# Create your models here.
from django.db import models


"""Store brokerage connections, accounts, transactions, holdings, and daily valuations."""

from django.conf import settings

class BrokerConnection(models.Model):
    class Provider(models.TextChoices):
        SCHWAB = "schwab", "Schwab API"
        PLAID = "plaid", "Plaid"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        REAUTH_REQUIRED = "reauth_required", "Reauthorization required"
        DISABLED = "disabled", "Disabled"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="broker_connections",
        null=True,

    )
    encrypted_access_token = models.TextField(blank=True, editable=False)
    provider = models.CharField(max_length=16, choices=Provider.choices)
    institution_name = models.CharField(max_length=100)
    provider_connection_id = models.CharField(max_length=255)
    credential_ref = models.CharField(max_length=255)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE
    )
    last_successful_sync_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "provider_connection_id"],
                name="portfolio_unique_provider_connection",
            )
        ]

    def __str__(self):
        return f"{self.institution_name} via {self.get_provider_display()}"


class BrokerageAccount(models.Model):
    connection = models.ForeignKey(
        BrokerConnection, on_delete=models.PROTECT, related_name="accounts"
    )
    provider_account_id = models.CharField(max_length=255)
    name = models.CharField(max_length=100)
    mask = models.CharField(max_length=8, blank=True)
    currency = models.CharField(max_length=3, default="USD")
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "provider_account_id"],
                name="portfolio_unique_connection_account",
            )
        ]

    def __str__(self):
        return f"{self.name} (••{self.mask})" if self.mask else self.name


class Security(models.Model):
    provider = models.CharField(
        max_length=16, choices=BrokerConnection.Provider.choices
    )
    provider_security_id = models.CharField(max_length=255)
    ticker = models.CharField(max_length=64, blank=True)
    name = models.CharField(max_length=255)
    asset_type = models.CharField(max_length=32, blank=True)
    currency = models.CharField(max_length=3, default="USD")
    sector = models.CharField(max_length=255, blank=True, default="")
    industry = models.CharField(max_length=255, blank=True, default="")
    
    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "provider_security_id"],
                name="portfolio_unique_provider_security",
            )
        ]


class InvestmentTransaction(models.Model):
    class Kind(models.TextChoices):
        BUY = "buy", "Buy"
        SELL = "sell", "Sell"
        DIVIDEND = "dividend", "Dividend"
        INTEREST = "interest", "Interest"
        FEE = "fee", "Fee"
        TRANSFER = "transfer", "Transfer"
        SPLIT = "split", "Split"
        CANCELLATION = "cancellation", "Cancellation"
        OTHER = "other", "Other"

    account = models.ForeignKey(
        BrokerageAccount, on_delete=models.PROTECT, related_name="transactions"
    )
    security = models.ForeignKey(
        Security, on_delete=models.PROTECT, null=True, blank=True
    )
    provider_transaction_id = models.CharField(max_length=255)
    trade_date = models.DateField()
    kind = models.CharField(max_length=16, choices=Kind.choices)
    provider_subtype = models.CharField(max_length=64, blank=True)
    quantity = models.DecimalField(
        max_digits=24, decimal_places=10, null=True, blank=True
    )
    unit_price = models.DecimalField(
        max_digits=24, decimal_places=10, null=True, blank=True
    )
    # Net cash movement. Positive adds cash to the account.
    cash_amount = models.DecimalField(
        max_digits=20, decimal_places=6, null=True, blank=True
    )
    fees = models.DecimalField(
        max_digits=20, decimal_places=6, null=True, blank=True
    )
    currency = models.CharField(max_length=3, default="USD")
    is_canceled = models.BooleanField(default=False)
    cancels_transaction = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True,
        related_name="cancellations",
    )
    raw_payload = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "provider_transaction_id"],
                name="portfolio_unique_account_transaction",
            )
        ]
        indexes = [models.Index(fields=["account", "trade_date"])]


class AccountValuation(models.Model):
    class Status(models.TextChoices):
        PROVISIONAL = "provisional", "Provisional"
        CONFIRMED = "confirmed", "Confirmed"

    account = models.ForeignKey(
        BrokerageAccount, on_delete=models.PROTECT, related_name="valuations"
    )
    valuation_date = models.DateField()
    observed_at = models.DateTimeField()
    net_equity = models.DecimalField(max_digits=20, decimal_places=6)
    cash_value = models.DecimalField(
        max_digits=20, decimal_places=6, null=True, blank=True
    )
    # Net value transferred into this account since its prior valuation.
    # Include in-kind transfers. Null means the flow is still unknown.
    net_external_flow = models.DecimalField(
        max_digits=20, decimal_places=6, null=True, blank=True
    )
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PROVISIONAL
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "valuation_date"],
                name="portfolio_unique_account_valuation_date",
            )
        ]


class HoldingSnapshot(models.Model):
    valuation = models.ForeignKey(
        AccountValuation, on_delete=models.CASCADE, related_name="holdings"
    )
    security = models.ForeignKey(Security, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=24, decimal_places=10)
    unit_price = models.DecimalField(
        max_digits=24, decimal_places=10, null=True, blank=True
    )
    price_as_of = models.DateField(null=True, blank=True)
    market_value = models.DecimalField(max_digits=20, decimal_places=6)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["valuation", "security"],
                name="portfolio_unique_valuation_security",
            )
        ]
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

# Create your models here.
from django.db import models


"""Store brokerage connections, accounts, transactions, holdings, and daily valuations."""

from django.conf import settings

class BrokerConnection(models.Model):
    class Provider(models.TextChoices):
        SCHWAB = "schwab", "Schwab API"
        PLAID = "plaid", "Plaid"
        PAPER = "paper", "Paper trading"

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
    data_deleted = models.BooleanField(default=False)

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
        ESTIMATED = "estimated", "Reconstructed"

    account = models.ForeignKey(
        BrokerageAccount, on_delete=models.PROTECT, related_name="valuations"
    )
    valuation_date = models.DateField()
    observed_at = models.DateTimeField()
    # The market close this valuation represents, once verified.
    market_session = models.DateField(null=True, blank=True)
    is_midnight_snapshot = models.BooleanField(default=False)
    is_close_snapshot = models.BooleanField(default=False)
    net_equity = models.DecimalField(max_digits=20, decimal_places=6)
    cash_value = models.DecimalField(
        max_digits=20, decimal_places=6, null=True, blank=True
    )
    # Net value transferred into this account since its prior valuation.
    # Include in-kind transfers. Null means the flow is still unknown.
    net_external_flow = models.DecimalField(
        max_digits=20, decimal_places=6, null=True, blank=True
    )
    plaid_flow_reconciled = models.BooleanField(default=False)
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

class BenchmarkClose(models.Model):
    symbol = models.CharField(max_length=20)
    session_date = models.DateField()
    close = models.DecimalField(max_digits=18, decimal_places=6)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("symbol", "session_date"),
                name="portfolio_unique_benchmark_session",
            )
        ]


class SofrObservation(models.Model):
    observation_date = models.DateField(primary_key=True)
    annual_percent = models.DecimalField(max_digits=9, decimal_places=5)


class ResearchCompany(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    ticker = models.CharField(max_length=20)

    company_name = models.CharField(max_length=255, blank=True)
    sector = models.CharField(max_length=255, blank=True)
    industry = models.CharField(max_length=255, blank=True)

    @staticmethod
    def metadata(data):
        fields = ("company_name", "sector", "industry")
        return {k: data[k] for k in fields if data.get(k) and data[k] != "Unclassified"}

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("owner", "ticker"),
                name="portfolio_unique_research_company",
            )
        ]


class RiskSettings(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    paper = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "paper"], name="risk_owner_mode")]

    var_limit = models.DecimalField(
        "One-day value at risk (VaR)", max_digits=6, decimal_places=2,
        null=True, blank=True, validators=[MinValueValidator(Decimal("0.01"))],
    )
    volatility_limit = models.DecimalField(
        "Annualized volatility", max_digits=6, decimal_places=2,
        null=True, blank=True, validators=[MinValueValidator(Decimal("0.01"))],
    )
    drawdown_limit = models.DecimalField(
        "Maximum drawdown", max_digits=5, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(100)],
    )
    sharpe_minimum = models.DecimalField(
        "Minimum Sharpe ratio", max_digits=6, decimal_places=2, null=True, blank=True,
    )
    beta_maximum = models.DecimalField(
        "Maximum portfolio beta", max_digits=6, decimal_places=2, null=True, blank=True,
    )


class HistoryJob(models.Model):
    connection = models.OneToOneField(BrokerConnection, on_delete=models.CASCADE)
    state = models.CharField(max_length=16, default="queued")
    message = models.CharField(max_length=255, default="Waiting for history worker")
    due = models.DateTimeField(null=True, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    lease = models.UUIDField(null=True)
    report = models.JSONField(default=dict)


class FactorReturn(models.Model):
    """Daily US FF5, momentum and risk-free returns in decimal units (0.01 = 1%)."""
    session_date = models.DateField(primary_key=True)
    market_excess = models.FloatField()
    size = models.FloatField()
    value = models.FloatField()
    profitability = models.FloatField()
    investment = models.FloatField()
    momentum = models.FloatField(null=True)
    jp_market_excess = models.FloatField(null=True)
    manufacturing = models.FloatField(null=True)
    business_equipment = models.FloatField(null=True)
    energy = models.FloatField(null=True)
    short_rate = models.FloatField(null=True)
    curve_level = models.FloatField(null=True)
    curve_slope = models.FloatField(null=True)
    curve_curvature = models.FloatField(null=True)
    risk_free = models.FloatField()


class SecurityPrice(models.Model):
    """USD daily prices for risk estimation, separate from brokerage marks."""
    security = models.ForeignKey(Security, on_delete=models.CASCADE, related_name="risk_prices")
    session_date = models.DateField()
    source_symbol = models.CharField(max_length=64)
    close = models.FloatField()
    adjusted_close = models.FloatField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["security", "session_date"], name="risk_security_day"),
        ]


class OptionWatchlist(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    conid = models.BigIntegerField()
    underlying = models.CharField(max_length=20)
    expiration = models.DateField()
    strike = models.DecimalField(max_digits=18, decimal_places=6)
    right = models.CharField(max_length=1, choices=[("C", "Call"), ("P", "Put")])
    multiplier = models.PositiveIntegerField(default=100)
    exchange = models.CharField(max_length=20)
    trading_class = models.CharField(max_length=32)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "conid"], name="unique_user_option_contract")
        ]


class ResearchClose(models.Model):
    """One USD close per research symbol and exchange session. Null until reconciled."""
    ticker = models.CharField(max_length=20)
    session_date = models.DateField()
    close = models.FloatField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["ticker", "session_date"], name="research_ticker_session")]

from django.contrib import admin

# Register your models here.

from django.contrib import admin

from portfolio.models import (
    AccountValuation,
    BenchmarkClose,
    BrokerageAccount,
    BrokerConnection,
    HoldingSnapshot,
    InvestmentTransaction,
    Security,
)

class HoldingSnapshotInline(admin.TabularInline):
    model = HoldingSnapshot
    fields = (
        "security",
        "quantity",
        "unit_price",
        "price_as_of",
        "market_value",
    )
    readonly_fields = fields
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(AccountValuation)
class AccountValuationAdmin(admin.ModelAdmin):
    list_display = (
        "valuation_date",
        "account",
        "net_equity",
        "net_external_flow",
        "status",
        "observed_at",
    )
    list_filter = ("status", "valuation_date")
    list_select_related = ("account",)
    search_fields = ("account__name", "account__mask")
    ordering = ("-valuation_date", "-observed_at")
    date_hierarchy = "valuation_date"
    inlines = (HoldingSnapshotInline,)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BrokerConnection)
class BrokerConnectionAdmin(ReadOnlyAdmin):
    fields = (
        "owner", "provider", "institution_name", "status",
        "last_successful_sync_at",
    )
    list_display = fields
    list_filter = ("provider", "status")
    search_fields = ("institution_name",)


@admin.register(BrokerageAccount)
class BrokerageAccountAdmin(ReadOnlyAdmin):
    list_display = ("name", "mask", "connection", "currency", "is_active")
    list_filter = ("currency", "is_active")
    search_fields = ("name", "mask", "connection__institution_name")


@admin.register(Security)
class SecurityAdmin(ReadOnlyAdmin):
    list_display = (
        "ticker", "name", "asset_type", "sector", "industry",
        "currency", "provider",
    )
    list_filter = ("asset_type", "sector", "currency", "provider")
    search_fields = ("ticker", "name", "sector", "industry")
    empty_value_display = "—"

@admin.register(InvestmentTransaction)
class InvestmentTransactionAdmin(ReadOnlyAdmin):
    fields = (
        "account", "trade_date", "kind", "security", "quantity",
        "unit_price", "cash_amount", "fees", "currency", "is_canceled",
    )
    list_display = (
        "trade_date", "account", "kind", "security", "cash_amount", "currency",
    )
    list_filter = ("kind", "is_canceled")
    search_fields = ("account__name", "security__ticker")
    date_hierarchy = "trade_date"


@admin.register(HoldingSnapshot)
class HoldingSnapshotAdmin(ReadOnlyAdmin):
    list_display = (
        "valuation", "security", "quantity", "unit_price",
        "market_value", "price_as_of",
    )
    search_fields = ("security__ticker", "security__name", "valuation__account__name")
    date_hierarchy = "valuation__valuation_date"


@admin.register(BenchmarkClose)
class BenchmarkCloseAdmin(ReadOnlyAdmin):
    list_display = ("session_date", "symbol", "close")
    list_filter = ("symbol",)
    ordering = ("-session_date", "symbol")
    date_hierarchy = "session_date"
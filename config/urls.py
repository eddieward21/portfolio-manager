"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path

from portfolio import options_views, paper_views
from portfolio.monitoring import monitoring
from portfolio.backtest_data import backtest_start, monthly_returns
from portfolio.equity_risk import equity_risk
from portfolio.views import (
    bonds,
    bonds_live_data,
    dashboard,
    equity,
    equity_live_data,
    equity_market_overview,
    futures,
    fx,
    fx_history,
    fx_live_data,
    news,
    news_company_data,
    plaid_exchange,
    rebuild_history,
    history_status,
    brokerage_import,
    plaid_link_token,
    remove_research_company,
    research,
    research_company_data,
    research_price_history,
    research_search,
    risk_control,
    account_settings,
    treasury_curve_model,
)

urlpatterns = [
    path('admin/', admin.site.urls),
    path("accounts/", include("allauth.urls")),
    path("dashboard/", dashboard, name="dashboard"),
    path("portfolio/mode/", paper_views.portfolio_mode, name="portfolio_mode"),
    path("paper/quote/", paper_views.paper_quote, name="paper_quote"),
    path("paper/order/", paper_views.paper_order, name="paper_order"),
    path("paper/reset/", paper_views.paper_reset, name="paper_reset"),
    path("settings/", account_settings, name="account_settings"),
    path("monitoring/", monitoring, name="monitoring"),
    path("risk-control/", risk_control, name="risk_control"),
    path("equity/backtest/start/", backtest_start, name="backtest_start"),
    path("equity/backtest/returns/", monthly_returns, name="backtest_returns"),
    path("equity/risk/", equity_risk, name="equity_risk"),
    path("equity/", equity, name="equity"),
    path("equity/market-overview/", equity_market_overview, name="equity_market_overview"),
    path("equity/live-data/", equity_live_data, name="equity_live_data"),
    path("research/", research, name="research"),
    path("news/", news, name="news"),
    path("fx/", fx, name="fx"),
    path("fx/live-data/", fx_live_data, name="fx_live_data"),
    path("fx/history/", fx_history, name="fx_history"),
    path("futures/", futures, name="futures"),
    path("options/", options_views.options, name="options"),
    path("options/chain/", options_views.option_chain, name="option_chain"),
    path("options/watchlist/", options_views.option_watchlist, name="option_watchlist"),
    path("bonds/", bonds, name="bonds"),
    path("bonds/live-data/", bonds_live_data, name="bonds_live_data"),
    path("bonds/curve-model/", treasury_curve_model, name="treasury_curve_model"),
    path("news/company-data/", news_company_data, name="news_company_data"),
    path(
        "research/companies/<str:ticker>/remove/",
        remove_research_company,
        name="remove_research_company",
    ),
    path("research/company-data/", research_company_data, name="research_company_data"),
    path("research/price-history/", research_price_history, name="research_price_history"),
    path("research/search/", research_search, name="research_search"),
    path("", dashboard, name="home"),
    path("plaid/link-token/", plaid_link_token, name="plaid_link_token"),
    path("plaid/<int:pk>/import/", brokerage_import, name="brokerage_import"),
    path("plaid/<int:pk>/history/", history_status, name="history_status"),
    path("plaid/<int:pk>/history/rebuild/", rebuild_history, name="rebuild_history"),
    path("plaid/exchange/", plaid_exchange, name="plaid_exchange"),
]

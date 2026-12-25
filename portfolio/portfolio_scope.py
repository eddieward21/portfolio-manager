"""Account selection shared by the dashboard, simulated trades and risk views."""
from .models import BrokerConnection, BrokerageAccount


def is_paper(request):
    return request.session.get("portfolio_mode") == "paper"


def provider(request):
    return BrokerConnection.Provider.PAPER if is_paper(request) else BrokerConnection.Provider.PLAID


def paper_accounts():
    return BrokerageAccount.objects.filter(
        connection__provider=BrokerConnection.Provider.PAPER,
        connection__status=BrokerConnection.Status.ACTIVE,
        connection__owner__isnull=False, is_active=True,
    )

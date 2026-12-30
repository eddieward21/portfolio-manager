from django.core.management.base import BaseCommand

from portfolio.integrations.yahoo_finance import fetch_stock_research
from portfolio.models import ResearchCompany


class Command(BaseCommand):
    help = "Populate missing Research sectors once per distinct ticker."

    def handle(self, *args, **options):
        missing = ResearchCompany.objects.filter(sector="")
        for ticker in list(missing.values_list("ticker", flat=True).distinct()):
            fields = ResearchCompany.metadata(fetch_stock_research(ticker))
            if "sector" in fields:
                missing.filter(ticker=ticker).update(**fields)
            else:
                self.stderr.write(f"{ticker}: sector unavailable")

import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from io import StringIO

import requests
from django.core.management.base import BaseCommand, CommandError

from portfolio.models import SofrObservation


SERIES = "SOFR30DAYAVG"
CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"


class Command(BaseCommand):
    help = "Save published 30-Day Average SOFR observations."

    def handle(self, *args, **options):
        try:
            response = requests.get(CSV_URL, params={"id": SERIES}, timeout=(5, 20))
            response.raise_for_status()

            rows = []
            for record in csv.DictReader(StringIO(response.text)):
                raw_rate = record[SERIES]
                if raw_rate in ("", "."):
                    continue

                raw_date = record.get("observation_date") or record["DATE"]
                rate = Decimal(raw_rate)
                if not rate.is_finite():
                    raise ValueError("Invalid SOFR rate")

                rows.append(SofrObservation(
                    observation_date=date.fromisoformat(raw_date),
                    annual_percent=rate,
                ))
        except (requests.RequestException, KeyError, ValueError, InvalidOperation) as exc:
            raise CommandError("Could not load the 30-day SOFR series.") from exc

        if not rows:
            raise CommandError("The SOFR download contained no observations.")

        SofrObservation.objects.bulk_create(
            rows,
            update_conflicts=True,
            unique_fields=["observation_date"],
            update_fields=["annual_percent"],
        )
        self.stdout.write(f"Saved or refreshed {len(rows)} SOFR observations.")

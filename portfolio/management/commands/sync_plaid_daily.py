from datetime import timedelta

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from portfolio.market_calendar import NEW_YORK, market_close


class Command(BaseCommand):
    help = "Capture Plaid snapshots and refresh cash flows, S&P 500, and SOFR."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--midnight", action="store_true",
            help="Record the previous New York calendar day.",
        )
        mode.add_argument(
            "--overnight", action="store_true",
            help="Refresh data and capture a midnight snapshot only for a non-trading day.",
        )

    def handle(self, *args, **options):
        steps = []
        if options["overnight"]:
            yesterday = timezone.localdate(timezone=NEW_YORK) - timedelta(days=1)
            if market_close(yesterday) is None:
                steps.append(("snapshot_plaid", {"midnight": True}))
        else:
            steps.append(("snapshot_plaid", {"midnight": options["midnight"]}))

        steps.extend([
            ("sync_plaid_trades", {}),
            ("sync_sp500", {}),
            ("sync_sofr", {}),
        ])
        failed = []
        for command, arguments in steps:
            try:
                call_command(command, stdout=self.stdout, stderr=self.stderr, **arguments)
            except (CommandError, ImportError) as exc:
                failed.append(command)
                self.stderr.write(f"{command}: {exc}")

        if failed:
            raise CommandError(f"Daily sync failed in: {', '.join(failed)}.")

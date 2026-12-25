"""Stream configured bonds and Treasury benchmarks into Django's market-data cache."""

import json
import os
from datetime import date, timedelta
from math import isfinite
from pathlib import Path
from time import monotonic, sleep
from zoneinfo import ZoneInfo

import requests
from django.core.cache import caches
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from portfolio.telemetry import report

from portfolio.integrations import bond_reference
from portfolio.integrations.bond_snapshots import LIVE_KEY, publish
from portfolio.integrations.ibkr_logging import FeedLog, coverage

NEW_YORK = ZoneInfo("America/New_York")


def _watchlist(path):
    if path is None:
        return []
    try:
        entries = json.loads(Path(path).read_text())
        securities = []
        for entry in entries:
            security = {
                "cusip": entry["cusip"].strip().upper(),
                "name": entry["name"],
                "asset_class": entry["asset_class"],
                "rating": entry.get("rating"),
                "coupon": float(entry["coupon"]),
                "issue_date": date.fromisoformat(entry["issue_date"]),
                "maturity": date.fromisoformat(entry["maturity"]),
                "benchmark": False,
            }
            if (
                len(security["cusip"]) != 9 or not security["cusip"].isalnum()
                or security["asset_class"] not in {"UST", "IG_CORP"}
                or not isfinite(security["coupon"]) or security["coupon"] < 0
                or security["issue_date"] >= security["maturity"]
            ):
                raise ValueError("Invalid bond reference data.")
            securities.append(security)
        return securities
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        raise CommandError(f"Invalid watchlist: {exc}") from exc


class Command(BaseCommand):
    help = "Publish read-only IBKR bond quotes and an indicative Treasury curve."

    def add_arguments(self, parser):
        parser.add_argument("--host", default=os.getenv("IBKR_HOST") or os.getenv("IBKR_GATEWAY_HOST", "127.0.0.1"))
        parser.add_argument("--port", type=int, default=os.getenv("IBKR_PORT") or os.getenv("IBKR_GATEWAY_PORT", "4002"))
        parser.add_argument("--client-id", type=int, default=os.getenv("IBKR_BONDS_CLIENT_ID", "71"))
        parser.add_argument("--watchlist", default=os.getenv("IBKR_BONDS_WATCHLIST"))

    def handle(self, *args, **options):
        try:
            from portfolio.integrations.bond_analytics import COVERAGE, build_snapshot
            from portfolio.integrations.ibkr_bonds import (
                move_quote, subscribe_move,
                connect_to_gateway, retry_missing, subscribe_bond, update_quote_mode,
            )
        except ImportError as exc:
            raise CommandError("Run the worker with Python 3.11+ and install requirements.txt.") from exc

        configured = _watchlist(options["watchlist"])
        cache = caches["market_data"]
        securities, history, reference_date = [], None, None
        refresh_after = 0
        last_snapshot = {"curve": [], "historical": None, "securities": [], "observed_at": None}
        offline_since = None
        retry = 2
        try:
            while True:
                report("bonds")
                today = timezone.localdate(timezone=NEW_YORK)
                if today != reference_date and monotonic() >= refresh_after:
                    try:
                        benchmarks = bond_reference.treasury_benchmarks(today)
                        if not benchmarks:
                            raise ValueError("No Treasury benchmarks in the auction response")
                        missing = bond_reference.BENCHMARK_TERMS - {row["term"] for row in benchmarks}
                        if missing:
                            self.stderr.write(f"Missing Treasury terms: {', '.join(sorted(missing))}")
                        active = {row["cusip"]: row for row in configured if row["maturity"] > today}
                        for row in benchmarks:
                            if row["cusip"] in active:
                                row["rating"] = active[row["cusip"]]["rating"]
                            active[row["cusip"]] = row
                        securities = list(active.values())
                        reference_date = today
                        try:
                            history = bond_reference.historical_curve(today)
                        except (requests.RequestException, KeyError, StopIteration, ValueError) as exc:
                            self.stderr.write(f"Historical Treasury curve unavailable: {exc}")
                    except (requests.RequestException, KeyError, ValueError) as exc:
                        self.stderr.write(f"Treasury reference data unavailable: {exc}")
                        if not securities:
                            securities = [row for row in configured if row["maturity"] > today]
                        refresh_after = monotonic() + 60

                ib = None
                try:
                    ib = connect_to_gateway(options["host"], options["port"], options["client_id"])
                    move = subscribe_move(ib)
                    quotes = {row["cusip"]: {} for row in securities}
                    subscriptions = {}
                    for cusip, quote in quotes.items():
                        try:
                            subscriptions[cusip] = subscribe_bond(ib, cusip, quote)
                        except (TimeoutError, ValueError) as exc:
                            quote["mode"] = "unavailable"
                            self.stderr.write(str(exc))
                    self.stdout.write(f"Connected to IB Gateway. Requested {len(subscriptions)} bond feeds.")
                    log = FeedLog(self.stdout.write)
                    next_attempt = monotonic() + 12
                    data_type = 2
                    while ib.isConnected():
                        ib.sleep(2)
                        if not ib.isConnected():
                            break
                        now = timezone.now()
                        market_date = now.astimezone(NEW_YORK).date()
                        if market_date != today or (
                            reference_date != today and monotonic() >= refresh_after
                        ):
                            break
                        for cusip, ticker in subscriptions.items():
                            update_quote_mode(ticker, quotes[cusip])
                        last_snapshot = build_snapshot(
                            securities, quotes, market_date, now, timedelta(seconds=60), history,
                        )
                        if reference_date != today:
                            last_snapshot.update(status="reference unavailable", curve=[])
                        elif last_snapshot["curve"] and not all(
                            isfinite(point.get(field, float("nan")))
                            for point in last_snapshot["curve"] for field in ("spot_pct", "par_pct")
                        ):
                            last_snapshot.update(status="insufficient", curve=[])
                        last_snapshot["move"] = move_quote(move)
                        rows = last_snapshot["securities"]
                        indicative = {r["cusip"] for r in rows if r.get("indicative")}
                        crosses = [f"{r.get('term') or r['cusip']} +{r['bid'] - r['ask']:.4f}"
                                   for r in rows if r.get("indicative")]
                        if not last_snapshot["curve"]:
                            last_snapshot["curve_crosses"] = []
                        log.report(
                            now, coverage("Bonds", {row["cusip"]: row["status"]
                                                   for row in last_snapshot["securities"]}),
                            f"MOVE: {(last_snapshot['move'] or {}).get('status', 'no quote')}",
                            f"Best maturity coverage: {last_snapshot['coverage']}/{len(COVERAGE)}",
                            f"Curve: {last_snapshot['status']}" + (" calibrated" if last_snapshot["curve"] else ""),
                            *(["Indicative crossed quotes: " + ", ".join(crosses)] if crosses else []),
                        )
                        publish(cache, last_snapshot)
                        report("bonds", success=True)
                        offline_since = None
                        if monotonic() >= next_attempt:
                            # Renew old, unchanged feeds in normal mode, not as frozen quotes.
                            if data_type == 3:
                                for quote in quotes.values():
                                    if any(now - quote.get(side, now) >= timedelta(hours=1)
                                           for side in ("bid_at", "ask_at")):
                                        quote.clear()
                            retry_missing(ib, subscriptions, quotes, data_type, indicative)
                            # Try frozen, then delayed frozen, then resume normal streaming.
                            next_attempt = monotonic() + (300 if data_type == 4 else 12)
                            data_type = {2: 4, 4: 3, 3: 2}[data_type]
                        retry = 2
                    if ib.isConnected():  # Planned reference refresh
                        continue
                    report("bonds", "Retrying", error=ConnectionError())
                except (ConnectionError, OSError, TimeoutError) as exc:
                    report("bonds", "Retrying", error=exc)
                    self.stderr.write(f"IB Gateway connection failed: {exc or type(exc).__name__}. Retry in {retry}s.")
                finally:
                    if ib is not None:
                        ib.disconnect()

                offline_since = offline_since or timezone.now().timestamp()
                cache.set(LIVE_KEY, {**last_snapshot, "status": "disconnected",
                                     "offline_since": offline_since}, timeout=120)
                sleep(retry)
                retry = min(retry * 2, 60)
        except KeyboardInterrupt:
            cache.set(LIVE_KEY, {**last_snapshot, "status": "disconnected"}, timeout=120)

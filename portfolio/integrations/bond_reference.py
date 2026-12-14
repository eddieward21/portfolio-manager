"""Treasury auction reference data and historical Fed zero-coupon yields."""

import csv
from datetime import date
from math import isfinite

import requests
from dateutil.relativedelta import relativedelta

AUCTIONS = "https://www.treasurydirect.gov/TA_WS/securities/auctioned"
FED_CURVE = "https://www.federalreserve.gov/data/yield-curve-tables/feds200628.csv"
BENCHMARK_TERMS = {
    "4-Week", "6-Week", "8-Week", "13-Week", "17-Week", "26-Week", "52-Week",
    "2-Year", "3-Year", "5-Year", "7-Year", "10-Year", "20-Year", "30-Year",
}


def treasury_benchmarks(today):
    response = requests.get(AUCTIONS, params={"format": "json"}, timeout=10)
    response.raise_for_status()
    securities = {}
    for row in sorted(response.json(), key=lambda r: r["issueDate"], reverse=True):
        kind = row["type"]  # securityType alone also matches TIPS and FRNs.
        if kind not in ("Bill", "Note", "Bond"):
            continue
        bill = kind == "Bill"
        term = row["securityTerm"] if bill else row["originalSecurityTerm"]
        if term not in BENCHMARK_TERMS or term in securities:
            continue
        issue = date.fromisoformat(row["issueDate"][:10])
        maturity = date.fromisoformat(row["maturityDate"][:10])
        if not issue <= today < maturity or (not bill and not row["interestRate"]):
            continue
        # Reopenings keep the original coupon schedule. Reject old, run-down benchmarks.
        dated = issue if bill else date.fromisoformat(row["datedDate"][:10])
        if bill:
            max_days = 35 if term == "52-Week" else 14
        else:
            max_days = 110 if term in {"10-Year", "20-Year", "30-Year"} else 45
        if (today - dated).days > max_days:
            continue
        securities[term] = {
            "cusip": row["cusip"], "name": f"U.S. Treasury {term} {kind}",
            "asset_class": "UST", "rating": None, "benchmark": True,
            "coupon": 0.0 if bill else float(row["interestRate"]),
            "issue_date": dated, "maturity": maturity, "term": term,
        }
    return list(securities.values())


def historical_curve(as_of):
    target = as_of - relativedelta(years=1)
    response = requests.get(FED_CURVE, timeout=15)
    response.raise_for_status()
    lines = response.text.splitlines()
    header = next(index for index, line in enumerate(lines) if line.startswith("Date,"))
    selected = None
    for row in csv.DictReader(lines[header:]):
        try:
            day = date.fromisoformat(row["Date"])
        except (TypeError, ValueError):
            continue
        if day <= target and (selected is None or day > selected[0]):
            selected = (day, row)
    if selected is None:
        return None

    day, row = selected
    spot = {}
    for year in (1, 2, 3, 5, 7, 10, 20, 30):
        try:
            value = float(row[f"SVENY{year:02d}"])
        except (TypeError, ValueError):
            continue
        if isfinite(value):
            spot[year * 12] = value
    return {"date": day.isoformat(), "spot": spot} if spot else None

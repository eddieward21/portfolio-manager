"""Read the latest published U.S. Treasury par yield curve."""

import logging
from datetime import date, timedelta
from math import isfinite
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import requests
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)
FEED_URL = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
CACHE_KEY = "portfolio:treasury:yield-curve"
MATURITIES = (
    ("1MONTH", 1, "1M"), ("1_5MONTH", 1.5, "1.5M"), ("2MONTH", 2, "2M"),
    ("3MONTH", 3, "3M"), ("4MONTH", 4, "4M"), ("6MONTH", 6, "6M"),
    ("1YEAR", 12, "1Y"), ("2YEAR", 24, "2Y"), ("3YEAR", 36, "3Y"),
    ("5YEAR", 60, "5Y"), ("7YEAR", 84, "7Y"), ("10YEAR", 120, "10Y"),
    ("20YEAR", 240, "20Y"), ("30YEAR", 360, "30Y"),
)


RATE_FIELDS = ("short_rate", "curve_level", "curve_slope", "curve_curvature")


def rate_changes(dates):
    """Return decimal yield changes only across matching daily factor intervals."""
    dates = sorted(dates)
    curves = {}
    for year in range(dates[0].year, dates[-1].year + 1):
        response = requests.get(FEED_URL, params={
            "data": "daily_treasury_yield_curve", "field_tdr_date_value": year,
        }, timeout=15)
        response.raise_for_status()
        for row in ElementTree.fromstring(response.content).findall(".//{*}properties"):
            fields = {tag.tag.split("}")[-1]: tag.text for tag in row}
            yields = [fields.get("BC_" + k) for k in ("3MONTH", "2YEAR", "5YEAR", "10YEAR")]
            if not all(yields):
                continue
            short, y2, y5, y10 = (float(v) / 100 for v in yields)
            point = (short, (y2 + y5 + y10) / 3, y10 - y2, 2 * y5 - y2 - y10)
            if all(map(isfinite, point)):
                curves[date.fromisoformat(fields["NEW_DATE"][:10])] = point
    return {b: tuple(y - x for x, y in zip(curves[a], curves[b]))
            for a, b in zip(dates, dates[1:]) if a in curves and b in curves}


def _monthly_curve(month, today):
    response = requests.get(FEED_URL, params={
        "data": "daily_treasury_yield_curve",
        "field_tdr_date_value_month": month.strftime("%Y%m"),
    }, timeout=5)
    response.raise_for_status()
    latest = None
    for row in ElementTree.fromstring(response.content).findall(".//{*}properties"):
        fields = {field.tag.rsplit("}", 1)[-1]: field.text for field in row}
        try:
            observed = date.fromisoformat((fields.get("NEW_DATE") or "")[:10])
        except ValueError:
            continue
        if observed > today or (latest and observed <= latest["date"]):
            continue

        points = []
        for field, months, label in MATURITIES:
            try:
                rate = float(fields.get(f"BC_{field}") or "")
            except ValueError:
                continue
            if isfinite(rate):
                points.append({"months": months, "label": label, "yield": rate})
        if len(points) >= 2:
            latest = {"date": observed, "points": points}
    return latest


def latest_yield_curve():
    cached = cache.get(CACHE_KEY)
    if cached is not None:
        return cached["curve"]

    today = timezone.localdate(timezone=ZoneInfo("America/New_York"))
    previous_month = today.replace(day=1) - timedelta(days=1)
    try:
        curve = _monthly_curve(today, today) or _monthly_curve(previous_month, today)
    except (requests.RequestException, ElementTree.ParseError) as exc:
        logger.warning("Treasury yield curve unavailable (%s)", type(exc).__name__)
        curve = None

    cache.set(CACHE_KEY, {"curve": curve}, timeout=3600 if curve else 60)
    return curve

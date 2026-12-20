"""Calculate bond marks and an indicative curve from current cash Treasury quotes."""

from datetime import timedelta
from decimal import Decimal
from math import isfinite, log
from zoneinfo import ZoneInfo

import QuantLib as ql

TENORS = ((1, "1M"), (3, "3M"), (6, "6M"), (12, "1Y"), (24, "2Y"),
          (36, "3Y"), (60, "5Y"), (84, "7Y"), (120, "10Y"), (240, "20Y"), (360, "30Y"))
CALENDAR = ql.UnitedStates(ql.UnitedStates.GovernmentBond)
CURVE_DAY_COUNT = ql.Actual365Fixed()
NEW_YORK = ZoneInfo("America/New_York")
# Require support across bills, notes and both long bonds, in remaining months.
COVERAGE = ((0, 2), (2, 7), (9, 13), (20, 37), (55, 85), (113, 121), (233, 241), (354, 361))


def _date(day):
    return ql.Date(day.day, day.month, day.year)


def _bond(security, settlement):
    maturity = _date(security["maturity"])
    if maturity <= settlement:
        return None, None
    if security["coupon"] == 0:
        return ql.ZeroCouponBond(1, CALENDAR, 100, maturity, ql.Following), ql.Actual365Fixed()

    schedule = ql.Schedule(
        _date(security["issue_date"]), maturity, ql.Period(ql.Semiannual), CALENDAR,
        ql.Unadjusted, ql.Unadjusted, ql.DateGeneration.Backward,
        ql.Date.isEndOfMonth(maturity),
    )
    day_count = (
        ql.ActualActual(ql.ActualActual.Bond, schedule)
        if security["asset_class"] == "UST" else ql.Thirty360(ql.Thirty360.USA)
    )
    bond = ql.FixedRateBond(1, 100, schedule, [security["coupon"] / 100], day_count)
    # Yield calculations can extend to a payment date beyond the accrual schedule.
    if security["asset_class"] == "UST" and bond.redemption().date() > maturity:
        day_count = ql.ActualActual(ql.ActualActual.Bond)
    return bond, day_count


def _ytm(bond, price, day_count, settlement):
    return ql.BondFunctions.bondYield(
        bond, ql.BondPrice(price, ql.BondPrice.Clean), day_count,
        ql.Compounded, ql.Semiannual, settlement,
    )


def _risk(bond, day_count, settlement, mid, curve):
    rate = _ytm(bond, mid, day_count, settlement)
    interest = ql.InterestRate(rate, day_count, ql.Compounded, ql.Semiannual)
    duration = ql.BondFunctions.duration(bond, interest, ql.Duration.Modified, settlement)
    convexity = ql.BondFunctions.convexity(bond, interest, settlement)
    dirty = mid + bond.accruedAmount(settlement)
    result = {
        "mid_ytm": rate * 100,
        "duration": duration, "convexity": convexity,
        "dv01": duration * dirty,  # price per 100 × 10,000 units × 0.0001
    }
    if curve and all(flow.date() <= curve.maxDate() for flow in bond.cashflows()):
        spread = ql.BondFunctions.zSpread(
            bond, ql.BondPrice(mid, ql.BondPrice.Clean), curve, CURVE_DAY_COUNT,
            ql.Continuous, ql.Annual, settlement,
        )
        result["z_spread_bps"] = spread * 10_000
    return result


FROZEN_CROSS_TOLERANCE = Decimal("0.01")


def indicative_cross(security, mode, bid, ask):
    return (security["benchmark"] and security["asset_class"] == "UST"
            and mode in ("frozen", "delayed frozen") and bid > ask
            and Decimal(str(bid)) - Decimal(str(ask)) <= FROZEN_CROSS_TOLERANCE)


def coverage_count(settlement, inputs):
    maturities = [bond.maturityDate() for bond, _ in inputs]
    covered = 0
    for lo, hi in COVERAGE:
        start = settlement + ql.Period(lo, ql.Months)
        end = settlement + ql.Period(hi, ql.Months)
        covered += any(start <= day < end for day in maturities)
    return covered


def _fit_curve(settlement, inputs):
    if coverage_count(settlement, inputs) != len(COVERAGE):
        return None
    try:
        helpers = [ql.BondHelper(ql.QuoteHandle(ql.SimpleQuote(mid)), bond) for bond, mid in inputs]
        curve = ql.PiecewiseConvexMonotoneForward(settlement, helpers, CURVE_DAY_COUNT)
        curve.discount(curve.maxDate())  # Force lazy calibration before publication.
        for helper, (_, mid) in zip(helpers, inputs):
            error = abs(helper.impliedQuote() - mid)
            if not isfinite(error) or error > 0.001:
                return None
        return curve
    except RuntimeError:
        return None


def _curve_points(curve, settlement):
    points = []
    for months, label in TENORS:
        maturity = settlement + ql.Period(months, ql.Months)
        time = CURVE_DAY_COUNT.yearFraction(settlement, maturity)
        point = {"label": label, "months": months}
        estimated = maturity > curve.maxDate()
        if not estimated or (months == 360 and maturity <= curve.maxDate() + ql.Period(6, ql.Months)):
            if estimated:
                point.update(estimated=True, label="30Y (est.)")
            periods = [settlement + ql.Period(step, ql.Months) for step in range(6, months, 6)]
            dates = [settlement, *periods, maturity]
            discount = curve.discount(maturity, estimated)
            annuity = sum(
                CURVE_DAY_COUNT.yearFraction(start, end) * curve.discount(end, estimated)
                for start, end in zip(dates, dates[1:])
            )
            point.update(spot_pct=-100 * log(discount) / time, par_pct=100 * (1 - discount) / annuity)
            forward_end = maturity + ql.Period(1, ql.Years)
            if forward_end <= curve.maxDate():
                time_forward = CURVE_DAY_COUNT.yearFraction(maturity, forward_end)
                point["forward_1y_pct"] = 100 * ((discount / curve.discount(forward_end)) ** (1 / time_forward) - 1)
        points.append(point)
    return points


def _usable_price(value):
    return value is not None and isfinite(value) and value > 0


def build_snapshot(securities, quotes, market_date, observed_at, max_age, history):
    trade_date = CALENDAR.adjust(_date(market_date), ql.Preceding)
    settlement = CALENDAR.advance(trade_date, 1, ql.Days)
    # BondHelper computes settlement from QuantLib's evaluation date.
    with ql.SavedSettings():
        ql.Settings.instance().evaluationDate = trade_date
        return _snapshot(securities, quotes, settlement, observed_at, max_age, history)


def _snapshot(securities, quotes, settlement, observed_at, max_age, history):
    inputs, rows, priced = {}, [], []
    session = (observed_at.astimezone(NEW_YORK) + timedelta(hours=6)).date()
    for security in securities:
        quote = quotes.get(security["cusip"], {})
        bid, ask = quote.get("bid"), quote.get("ask")
        bid_time, ask_time = quote.get("bid_at"), quote.get("ask_at")
        timestamps = [stamp for stamp in (bid_time, ask_time) if stamp is not None]
        source_mode = mode = quote.get("mode", "pending")
        # Keep the stricter watchlist label, but allow unchanged same-session quotes.
        eligible = len(timestamps) == 2 and all(
            timedelta(0) <= observed_at - stamp <= timedelta(hours=1)
            and (stamp.astimezone(NEW_YORK) + timedelta(hours=6)).date() == session
            for stamp in timestamps
        )
        if not timestamps:
            mode = "unavailable"
        elif mode in ("live", "delayed") and observed_at - min(timestamps) > max_age:
            mode = "stale"
        row = {
            **security, "bid": bid, "ask": ask,
            "quote_at": max(timestamps).isoformat() if timestamps else None,
            "status": mode,
        }
        rows.append(row)
        try:
            bond, day_count = _bond(security, settlement)
            if bond is None:
                continue
            for side, price in (("bid", bid), ("ask", ask)):
                if _usable_price(price):
                    try:
                        row[f"{side}_ytm"] = _ytm(bond, price, day_count, settlement) * 100
                    except RuntimeError:
                        continue
            if not (_usable_price(bid) and _usable_price(ask)):
                continue
            if eligible and indicative_cross(security, source_mode, bid, ask):
                row["indicative"] = True
            if bid <= ask or row.get("indicative"):
                mid = (bid + ask) / 2
                priced.append((row, bond, day_count, mid))
                if (security["benchmark"] and eligible and ask - bid <= 0.5
                        and source_mode in ("live", "frozen", "delayed frozen")):
                    inputs.setdefault(source_mode, []).append((bond, mid))
        except (RuntimeError, ValueError):
            continue

    # Keep frozen and live benchmark sets separate, including for corporate spreads.
    curves = {mode: _fit_curve(settlement, marks) for mode, marks in inputs.items()}
    source = next((key for key in ("live", "frozen", "delayed frozen") if curves.get(key)), None)
    for row, bond, day_count, mid in priced:
        try:
            row.update(_risk(bond, day_count, settlement, mid, None))
            close = quotes[row["cusip"]].get("close")
            if row["benchmark"] and _usable_price(close):
                # Previous business day's T+1 settlement, same CUSIP and clean price basis.
                prior = CALENDAR.advance(settlement, -1, ql.Days)
                prior_yield = _ytm(bond, close, day_count, prior) * 100
                row["change_bp"] = (row["mid_ytm"] - prior_yield) * 100
            curve = curves.get(row["status"])
            if row["asset_class"] == "IG_CORP" and curve:
                risk_with_spread = _risk(bond, day_count, settlement, mid, curve)
                row.update(risk_with_spread)
        except RuntimeError:
            continue

    for row in rows:
        for key, value in row.items():
            if isinstance(value, float) and not isfinite(value):
                row[key] = None

    return {
        "status": source or "insufficient",
        "coverage": max((coverage_count(settlement, marks) for marks in inputs.values()), default=0),
        "curve_crosses": [row["term"] if "term" in row else row["cusip"] for row in rows
                          if row.get("indicative") and row["status"] == source],
        "observed_at": observed_at.isoformat(),
        "curve": _curve_points(curves[source], settlement) if source else [],
        "historical": history,
        "securities": rows,
    }

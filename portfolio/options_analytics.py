"""Research estimates for a single long contract entered at its quoted midpoint."""
from math import sqrt


def payoff(spot, strike, right, premium, multiplier=100):
    sign = 1 if right == "C" else -1
    return round((max(0, sign * (spot - strike)) - premium) * multiplier, 2)


def analyze(quote, spot, move):
    strike, right, premium = quote["strike"], quote["right"], quote["mid"]
    multiplier = quote["multiplier"]
    if premium is None:
        return {}
    be = strike + premium if right == "C" else strike - premium
    result = dict(breakeven=be, loss=premium * multiplier,
                  profit=None if right == "C" else be * multiplier)
    if spot:
        span = max(1.5 * (move or spot * .08), 1.3 * abs(spot - be), 1.3 * abs(spot - strike))
        points = sorted({max(0, spot - span), strike, be, spot + span})
        result["points"] = [[x, payoff(x, strike, right, premium, multiplier)] for x in points if x >= 0]
    return result


def expected_move(spot, iv, days):
    if spot and iv and days >= 0:
        return spot * iv * sqrt(days / 365)

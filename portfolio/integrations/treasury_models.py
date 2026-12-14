"""Illustrative term-structure scenarios with fixed, uncalibrated parameters."""

from math import exp, expm1, log, sqrt

import numpy as np

MODELS = {"vasicek", "cir", "hull-white", "hjm", "nelson-siegel"}
SCENARIO_SEED = 42


class CurveModelError(ValueError):
    pass


def _coupon_schedule(maturity):
    # Semiannual coupon periods followed by a prorated final stub.
    times = np.append(np.arange(0.5, maturity - 1e-10, 0.5), maturity)
    return times, np.diff(times, prepend=0.0)


def _par_yield(discount, maturity):
    times, accruals = _coupon_schedule(maturity)
    factors = discount(times)
    return (1 - factors[-1]) / np.dot(accruals, factors)


def _bootstrap(maturities, rates):
    knots = [0.0]
    log_factors = [0.0]

    for maturity, rate in zip(maturities, rates):
        times, accruals = _coupon_schedule(maturity)
        curve_times = [*knots, maturity]

        def price_error(log_factor):
            factors = np.exp(np.interp(times, curve_times, [*log_factors, log_factor]))
            return rate * np.dot(accruals, factors) + factors[-1] - 1

        low, high = -20.0, 10.0
        if not price_error(low) < 0 < price_error(high):
            raise CurveModelError("Could not bootstrap the Treasury discount curve.")

        for _ in range(60):
            midpoint = (low + high) / 2
            if price_error(midpoint) > 0:
                high = midpoint
            else:
                low = midpoint

        knots.append(maturity)
        log_factors.append((low + high) / 2)

    def log_discount(times):
        last_forward = (log_factors[-1] - log_factors[-2]) / (knots[-1] - knots[-2])
        return np.interp(times, knots, log_factors) + np.maximum(times - knots[-1], 0) * last_forward

    return log_discount


def _b(decay, time):
    return -np.expm1(-decay * time) / decay


def _vasicek(rate, horizon, rng):
    speed, mean, volatility = 0.30, 0.04, 0.01
    horizon_rate = rng.normal(
        mean + (rate - mean) * exp(-speed * horizon),
        volatility * sqrt(_b(2 * speed, horizon)),
    )

    def discount(times):
        b = _b(speed, times)
        log_a = (mean - volatility**2 / (2 * speed**2)) * (b - times)
        log_a -= volatility**2 * b**2 / (4 * speed)
        return np.exp(log_a - b * horizon_rate)

    return discount, "Mean reversion 0.30/yr · Long-run rate 4% · Volatility 1%"


def _cir(rate, horizon, rng):
    speed, mean, volatility = 0.30, 0.04, 0.08
    scale = volatility**2 * _b(speed, horizon) / 4
    degrees = 4 * speed * mean / volatility**2
    horizon_rate = scale * rng.noncentral_chisquare(
        degrees, max(rate, 0) * exp(-speed * horizon) / scale,
    )
    gamma = sqrt(speed**2 + 2 * volatility**2)

    def discount(times):
        change = np.expm1(gamma * times)
        denominator = (gamma + speed) * change + 2 * gamma
        b = 2 * change / denominator
        log_a = (2 * speed * mean / volatility**2) * (
            log(2 * gamma) + (speed + gamma) * times / 2 - np.log(denominator)
        )
        return np.exp(log_a - b * horizon_rate)

    return discount, "Mean reversion 0.30/yr · Long-run rate 4% · Square-root volatility 0.08"


def _gaussian_forward_curve(log_discount, horizon, factors, rng):
    # Exponential HJM volatilities with independent Brownian factors.
    # One factor gives the Gaussian Hull–White term structure.
    draws = [
        (decay, sigma, rng.normal(0, sqrt(_b(2 * decay, horizon))))
        for decay, sigma in factors
    ]

    def discount(times):
        integrated_forward = log_discount(horizon) - log_discount(horizon + times)
        for decay, sigma, shock in draws:
            b = _b(decay, times)
            integrated_forward += sigma * shock * b
            integrated_forward += sigma**2 / decay * (
                _b(decay, horizon) * b
                - _b(2 * decay, horizon) * _b(2 * decay, times)
            )
        return np.exp(-integrated_forward)

    return discount


def _fit_nelson_siegel(maturities, rates):
    if len(maturities) < 4:
        raise CurveModelError("Nelson–Siegel needs at least four Treasury maturities.")

    best_error = float("inf")
    for decay in np.geomspace(0.1, 15.0, 120):
        scaled = maturities / decay
        slope = -np.expm1(-scaled) / scaled
        factors = np.column_stack((np.ones_like(scaled), slope, slope - np.exp(-scaled)))
        coefficients = np.linalg.lstsq(factors, rates, rcond=None)[0]
        fitted = factors @ coefficients
        error = float(np.sum((fitted - rates) ** 2))
        if error < best_error:
            best_error, best_fit, best_decay = error, fitted, decay

    return best_fit, f"Same-day par yield fit · Decay: {best_decay:.2f} years"


def model_curve(points, model, horizon_months):
    if model not in MODELS:
        raise CurveModelError("Invalid model.")
    maturities = np.array([point["months"] / 12 for point in points])
    rates = np.array([point["yield"] / 100 for point in points])

    if model == "nelson-siegel":
        fitted, assumptions = _fit_nelson_siegel(maturities, rates)
    else:
        horizon = horizon_months / 12
        rng = np.random.default_rng(SCENARIO_SEED)
        log_discount = _bootstrap(maturities, rates)
        initial_rate = -log_discount(maturities[0]) / maturities[0]
        if model == "vasicek":
            discount, assumptions = _vasicek(initial_rate, horizon, rng)
        elif model == "cir":
            discount, assumptions = _cir(initial_rate, horizon, rng)
        elif model == "hull-white":
            discount = _gaussian_forward_curve(log_discount, horizon, [(0.30, 0.01)], rng)
            assumptions = "Mean reversion 0.30/yr · Volatility 1%"
        else:
            discount = _gaussian_forward_curve(log_discount, horizon, [(0.10, 0.007), (0.80, 0.008)], rng)
            assumptions = "Decay 0.10 and 0.80/yr · Factor volatilities 0.7% and 0.8% · Independent factors"

        fitted = [_par_yield(discount, maturity) for maturity in maturities]
        assumptions += f" · Fixed seed {SCENARIO_SEED}"

    return {
        "points": [{**point, "yield": float(rate) * 100} for point, rate in zip(points, fitted)],
        "assumptions": assumptions,
    }

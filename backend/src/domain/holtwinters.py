"""Additive Holt–Winters fit used when statsmodels is unavailable.

The production image installs statsmodels (see ``requirements.txt``), which is the
preferred backend in :mod:`src.domain.algorithm`. This module is a dependency-light
fallback so the blind comparison stays runnable in restricted environments. It
implements the same additive recurrence with an optional damped trend and fixed
smoothing weights, matching the candidate settings used by the blind protocol.
"""
import numpy as np
from scipy.optimize import minimize


class Forecast:
    """Holds the terminal components and reproduces ``result.forecast(steps)``."""

    def __init__(self, level, trend, seasonal_position, period, phi, has_trend):
        self.level = float(level)
        self.trend = float(trend)
        self.seasonal_position = seasonal_position
        self.period = int(period)
        self.phi = float(phi)
        self.has_trend = has_trend

    def forecast(self, steps):
        horizon = np.arange(1, int(steps) + 1)
        if self.has_trend:
            damp = np.cumsum(self.phi ** horizon)
            trend_term = damp * self.trend
        else:
            trend_term = np.zeros_like(horizon, dtype=float)
        last_index = len(self.seasonal_position) - 1
        seasonal = np.array([
            self.seasonal_position[(last_index + h) % self.period] for h in horizon
        ])
        return self.level + trend_term + seasonal


def _initial_components(values, period, has_trend):
    cycles = len(values) // period
    cycle_means = [float(np.mean(values[k * period:(k + 1) * period])) for k in range(cycles)]
    seasonal = np.zeros(period)
    for position in range(period):
        members = [
            values[k * period + position] - cycle_means[k]
            for k in range(cycles)
            if k * period + position < len(values)
        ]
        seasonal[position] = float(np.mean(members))
    seasonal -= seasonal.mean()
    level = cycle_means[0]
    if has_trend and cycles >= 2:
        trend = (cycle_means[-1] - cycle_means[0]) / ((cycles - 1) * period)
    else:
        trend = 0.0
    return level, trend, seasonal


def _recurse(values, period, alpha, beta, gamma, phi, has_trend):
    level, trend, seasonal = _initial_components(values, period, has_trend)
    positions = seasonal.copy()
    squared_error = 0.0
    for index in range(period, len(values)):
        position = index % period
        prior_level = level
        if has_trend:
            damped_trend = phi * trend
            prediction = prior_level + damped_trend + positions[position]
        else:
            damped_trend = 0.0
            prediction = prior_level + positions[position]
        observed = float(values[index])
        level = alpha * (observed - positions[position]) + (1 - alpha) * (prior_level + damped_trend)
        if has_trend:
            trend = beta * (level - prior_level) + (1 - beta) * damped_trend
        positions[position] = gamma * (observed - level) + (1 - gamma) * positions[position]
        squared_error += (observed - prediction) ** 2
    return level, trend, positions, squared_error


def fit(values, period, setting):
    """Fit with explicit weights; tune them by SSE only when ``optimized`` is set."""
    series = np.asarray(values, dtype=float)
    has_trend = setting["trend"] != "none"
    # Optimized candidates leave the weights to the solver; seed it with stable
    # defaults rather than propagating ``None`` into the recurrence.
    start = np.array([
        setting["alpha"] if setting.get("alpha") is not None else 0.3,
        setting.get("beta") if setting.get("beta") is not None else 0.1,
        setting["gamma"] if setting.get("gamma") is not None else 0.2,
        setting.get("phi") if setting.get("phi") is not None else 0.95,
    ])

    def objective(weights):
        alpha, beta, gamma, phi = weights
        try:
            return _recurse(series, period, alpha, beta, gamma, phi, has_trend)[3]
        except (FloatingPointError, ValueError):
            return np.inf

    if setting.get("optimized"):
        import warnings

        bounds = [(1e-4, 0.9999), (1e-4, 0.9999), (1e-4, 0.9999), (0.8, 0.9999)]
        with warnings.catch_warnings():
            # SLSQP probes just outside the box before clipping; the result is valid.
            warnings.simplefilter("ignore", RuntimeWarning)
            optimized = minimize(objective, start, method="SLSQP", bounds=bounds,
                                 options={"maxiter": 60, "ftol": 1e-10})
        alpha, beta, gamma, phi = optimized.x
    else:
        alpha, beta, gamma, phi = start
    level, trend, positions, _ = _recurse(series, period, alpha, beta, gamma, phi, has_trend)
    return Forecast(level, trend, positions, period, phi, has_trend)

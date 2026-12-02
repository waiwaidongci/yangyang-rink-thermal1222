"""Sanity checks for the dependency-light Holt-Winters fallback."""
import numpy as np

from src.domain import holtwinters
from src.domain.algorithm import CANDIDATE_SETTINGS, PERIOD


def _seasonal_series(n=96, seed=7):
    rng = np.random.default_rng(seed)
    slots = np.arange(n)
    return 60 + 0.2 * slots + 12 * np.sin(2 * np.pi * slots / PERIOD) + rng.normal(0, 0.5, n)


def test_forecast_is_finite_and_tracks_seasonal_amplitude():
    series = _seasonal_series()
    result = holtwinters.fit(series, PERIOD, CANDIDATE_SETTINGS["damped_additive"])
    forecast = np.asarray(result.forecast(PERIOD), dtype=float)
    assert forecast.shape == (PERIOD,)
    assert np.isfinite(forecast).all()
    # Forecasts stay on the observed load scale rather than exploding or collapsing.
    assert forecast.mean() > 40
    assert np.ptp(forecast) > 5  # retains a seasonal swing rather than a flat line


def test_fixed_weights_match_explicit_recurrence():
    series = _seasonal_series()
    setting = CANDIDATE_SETTINGS["fixed_weights"]
    result = holtwinters.fit(series, PERIOD, setting)
    level, trend, positions, _ = holtwinters._recurse(
        series, PERIOD, setting["alpha"], setting["beta"], setting["gamma"], setting["phi"], True,
    )
    assert result.level == level
    assert result.trend == trend


def test_no_trend_candidate_runs_without_beta_update():
    series = _seasonal_series()
    result = holtwinters.fit(series, PERIOD, CANDIDATE_SETTINGS["no_trend"])
    assert np.isfinite(result.forecast(PERIOD)).all()

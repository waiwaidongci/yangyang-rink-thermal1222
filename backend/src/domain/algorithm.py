"""Fit daily-seasonal Holt–Winters trends and compare with a seasonal naïve baseline.

Two entry points share the same smoothing backend:

* :func:`evaluate` powers ordinary trial runs (试算) and is unchanged for the
  existing handoff workflow.
* :func:`blind_evaluate` scores the frozen seasonal smoothing candidates over the
  sealed blind holdout days, fitting each day strictly on observations that
  precede that day (no future information).
"""
import numpy as np

from src.domain.numeric import matrix, number

try:  # pragma: no cover - exercised implicitly by the installed backend
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    _HAS_STATSMODELS = True
except ImportError:  # restricted environments fall back to the local recurrence
    ExponentialSmoothing = None
    _HAS_STATSMODELS = False

from src.domain import holtwinters
from src.domain.contract import MIN_ROWS


PERIOD = 12
SLOTS_PER_DAY = PERIOD
# A full holdout day needs at least this many historical slots before it.
MIN_HISTORY_SLOTS = MIN_ROWS


# Frozen seasonal smoothing candidates under blind comparison. Keys are stable
# identifiers stored in audit history; do not reorder or reuse once a blind test
# has referenced them.
CANDIDATE_SETTINGS = {
    "damped_additive": {
        "label": "阻尼加性 Holt-Winters（默认）",
        "trend": "add_damped",
        "seasonal": "add",
        "alpha": None, "beta": None, "gamma": None, "phi": None,
        "optimized": True,
    },
    "undamped_additive": {
        "label": "无阻尼加性趋势",
        "trend": "add",
        "seasonal": "add",
        "alpha": None, "beta": None, "gamma": None, "phi": None,
        "optimized": True,
    },
    "no_trend": {
        "label": "去趋势季节平滑",
        "trend": "none",
        "seasonal": "add",
        "alpha": None, "beta": None, "gamma": None, "phi": None,
        "optimized": True,
    },
    "fixed_weights": {
        "label": "固定权重（α0.55 γ0.20 阻尼φ0.90）",
        "trend": "add_damped",
        "seasonal": "add",
        "alpha": 0.55, "beta": 0.10, "gamma": 0.20, "phi": 0.90,
        "optimized": False,
    },
}
DEFAULT_CANDIDATE = "damped_additive"


def fit(load):
    """Original trial-run fit: damped additive Holt–Winters with fitted weights."""
    if _HAS_STATSMODELS:
        return ExponentialSmoothing(
            load, trend="add", damped_trend=True, seasonal="add", seasonal_periods=PERIOD,
        ).fit()
    return holtwinters.fit(
        np.asarray(load, dtype=float), PERIOD, CANDIDATE_SETTINGS[DEFAULT_CANDIDATE],
    )


def fit_setting(load, setting):
    """Fit an explicit candidate setting and return an object with ``forecast``."""
    series = np.asarray(load, dtype=float)
    if _HAS_STATSMODELS:
        kwargs = {"seasonal": setting["seasonal"], "seasonal_periods": PERIOD}
        if setting["trend"] == "add":
            kwargs["trend"] = "add"
        elif setting["trend"] == "add_damped":
            kwargs["trend"] = "add"
            kwargs["damped_trend"] = True
        model = ExponentialSmoothing(series, **kwargs)
        if setting.get("optimized"):
            return model.fit()
        return model.fit(
            smoothing_level=setting["alpha"], smoothing_trend=setting.get("beta"),
            smoothing_seasonal=setting["gamma"],
            damping_trend=setting.get("phi") if setting["trend"] == "add_damped" else None,
            optimized=False,
        )
    return holtwinters.fit(series, PERIOD, setting)


def evaluate(rows, params):
    values = matrix(rows, ["load_kwh"]).ravel()
    if not np.any(values):
        raise ValueError("At least one thermal load reading must be positive.")
    history, actual = values[:-PERIOD], values[-PERIOD:]
    estimate = np.maximum(fit(history).forecast(PERIOD), 0)
    baseline = history[-PERIOD:]
    weights = np.maximum(actual, 1.0)
    forecast = np.maximum(fit(values).forecast(params.horizon), 0)
    cutoff = float(np.quantile(values, 0.35))
    return {
        "metrics": {"holdout_mape": number(np.mean(np.abs(estimate - actual) / weights)),
                    "naive_mape": number(np.mean(np.abs(baseline - actual) / weights))},
        "diagnostics": {"seasonal_slots": PERIOD, "holdout_actual_kwh": list(map(number, actual)),
                        "holdout_estimated_kwh": list(map(number, estimate)), "window_cutoff_kwh": number(cutoff)},
        "records": [
            {"id": f"future-{offset:02}", "slot": rows[-1]["slot"] + offset, "forecast_kwh": number(value),
             "review": bool(value <= cutoff)}
            for offset, value in enumerate(forecast, 1)
        ],
    }


def day_index(slot):
    """Map a slot to the complete calendar-day block it belongs to."""
    return int(slot) // SLOTS_PER_DAY


def trial_holdout_days(rows):
    """Days whose scores a trial run produced: the final ``PERIOD`` holdout slots."""
    if len(rows) < PERIOD:
        return []
    holdout_slots = (int(rows[-1]["slot"]) - PERIOD + 1, int(rows[-1]["slot"]))
    first_day, last_day = day_index(holdout_slots[0]), day_index(holdout_slots[1])
    return list(range(first_day, last_day + 1))


def _mape(actual, estimate):
    weights = np.maximum(np.asarray(actual, dtype=float), 1.0)
    return float(np.mean(np.abs(np.asarray(estimate) - np.asarray(actual)) / weights))


def blind_evaluate(rows, holdout_days, settings=None):
    """Score every candidate on each sealed day using only pre-day observations.

    Returns a mapping ``candidate -> {day -> mape}`` plus the raw forecast series
    per day. Each forecast is generated independently from the contiguous history
    ending immediately before the day's first slot.
    """
    settings = CANDIDATE_SETTINGS if settings is None else settings
    slots = np.asarray([int(row["slot"]) for row in rows])
    values = matrix(rows, ["load_kwh"]).ravel()
    if not np.any(values):
        raise ValueError("At least one thermal load reading must be positive.")
    # Rows are normalized gap-free and slot-ordered before this call.
    origin = int(slots[0])
    index_by_slot = {int(slot): offset for offset, slot in enumerate(slots)}
    results = {}
    for candidate, setting in settings.items():
        per_day = {}
        for day in sorted(holdout_days):
            first_slot = origin + day * SLOTS_PER_DAY
            last_slot = first_slot + SLOTS_PER_DAY - 1
            history_end = index_by_slot[first_slot]  # exclusive
            actual_start = index_by_slot[first_slot]
            actual_end = index_by_slot[last_slot] + 1
            if history_end < MIN_HISTORY_SLOTS:
                raise ValueError(
                    f"Holdout day {day} has only {history_end} preceding slots; "
                    f"{MIN_HISTORY_SLOTS} are required."
                )
            if actual_end - actual_start != SLOTS_PER_DAY:
                raise ValueError(f"Holdout day {day} is not a complete day in this batch.")
            history = values[:history_end]
            actual = values[actual_start:actual_end]
            estimate = np.maximum(fit_setting(history, setting).forecast(SLOTS_PER_DAY), 0)
            finite = np.isfinite(estimate)
            if not np.all(finite):
                raise ValueError(f"Candidate {candidate} produced non-finite output for day {day}.")
            per_day[int(day)] = {
                "mape": number(_mape(actual, estimate)),
                "actual_kwh": list(map(number, actual)),
                "forecast_kwh": list(map(number, estimate)),
                "history_slots": history_end,
            }
        results[candidate] = per_day
    return results

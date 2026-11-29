import math

import numpy as np
from sklearn.linear_model import QuantileRegressor
from sklearn.metrics import mean_pinball_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from core.errors import DomainError
from domain.design_matrix import (
    FEATURE_NAMES,
    design_matrix,
    out_of_range_cues,
    split_history,
    training_digest,
)

QUANTILES = (0.5, 0.9)


def fit_quantiles(history, workload_rows, *, forbid_outside=True):
    """Fit P50/P90 on the chronological split and predict for workload rows.

    Returns the raw (unrounded) forecasts for every requested row plus the
    validation diagnostics, so callers can shape either full cue intervals or a
    single alternative route with the same model and training history.
    """
    train, validation = split_history(history)
    if forbid_outside:
        outside = out_of_range_cues(workload_rows, train)
        if outside:
            raise DomainError(409, "cue workload outside training range: " + ", ".join(outside))
    x_train = design_matrix(train)
    x_validation = design_matrix(validation)
    x_workload = design_matrix(workload_rows)
    y_train = np.array([row["elapsed_seconds"] for row in train], dtype=float)
    y_validation = np.array([row["elapsed_seconds"] for row in validation], dtype=float)
    forecasts = {}
    diagnostics = {}
    for quantile in QUANTILES:
        model = make_pipeline(
            StandardScaler(),
            QuantileRegressor(quantile=quantile, alpha=0.02, solver="highs"),
        )
        model.fit(x_train, y_train)
        predicted = model.predict(x_validation)
        forecasts[quantile] = model.predict(x_workload)
        diagnostics[f"p{quantile * 100:.0f}"] = {
            "pinball_loss_seconds": round(float(mean_pinball_loss(y_validation, predicted, alpha=quantile)), 3),
            "empirical_coverage": round(float(np.mean(y_validation <= predicted)), 3),
        }
    return train, validation, forecasts, diagnostics


def round_quantiles(row, median, high):
    """Apply the house rounding floors: whole seconds, P50 above hold, P90 >= P50."""
    p50 = max(row["hold_seconds"] + 1, math.ceil(median))
    p90 = max(p50, math.ceil(high))
    return p50, p90


def fit_intervals(history, cues):
    train, validation, forecasts, diagnostics = fit_quantiles(history, cues)
    estimates = []
    for cue, median, high in zip(cues, forecasts[0.5], forecasts[0.9], strict=True):
        p50, p90 = round_quantiles(cue, median, high)
        estimates.append({**cue, "p50_seconds": p50, "p90_seconds": p90})
    return estimates, {
        "algorithm": "linear_quantile_regression",
        "features": FEATURE_NAMES,
        "training_days": len({row["measured_on"] for row in train}),
        "training_rows": len(train),
        "validation_rows": len(validation),
        "validation_first_day": str(min(row["measured_on"] for row in validation)),
        "validation": diagnostics,
    }, training_digest(history)

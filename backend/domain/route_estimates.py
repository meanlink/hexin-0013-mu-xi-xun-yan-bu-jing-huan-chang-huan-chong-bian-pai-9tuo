import logging

from core.errors import DomainError
from domain.design_matrix import training_digest
from domain.quantiles import fit_quantiles, round_quantiles
from domain.route_repo import BASE_PREFIX, mark_failed, mark_ready, route_of
from domain.timing_repo import recent_samples

log = logging.getLogger(__name__)


def estimate_trial(conn, trial_id):
    """Price the cue's snapshotted route and the alternative with one model.

    Both forecasts share a chronological split and training digest so the crew
    lead compares like with like.  Estimation never mutates the cue or the
    running order.  A workload the training data has not seen, or a history too
    thin to fit, marks the trial failed with the reason rather than inventing
    seconds; returning normally lets the failed state commit with the worker job.
    """
    trial = conn.execute(
        "SELECT * FROM route_trials WHERE trial_id = %s", (trial_id,)
    ).fetchone()
    if trial is None:
        raise DomainError(404, "route trial not found")
    history = recent_samples(conn, trial["venue_class"], 400)
    original = {**route_of(trial, BASE_PREFIX), "cue_code": trial["cue_code"]}
    alternative = {**route_of(trial), "cue_code": f"{trial['cue_code']} (alternative)"}
    try:
        _, _, forecasts, _ = fit_quantiles(history, [original, alternative])
    except DomainError as exc:
        mark_failed(conn, trial_id, exc.detail)
        return _failure(trial, exc.detail)
    except Exception as exc:  # numerical solver failure: keep the reason for the lead
        log.exception("Route trial %s could not be estimated", trial_id)
        reason = f"estimation failed: {str(exc) or exc.__class__.__name__}"
        mark_failed(conn, trial_id, reason)
        return _failure(trial, reason)

    original_p50, original_p90 = round_quantiles(
        original, forecasts[0.5][0], forecasts[0.9][0]
    )
    alternative_p50, alternative_p90 = round_quantiles(
        alternative, forecasts[0.5][1], forecasts[0.9][1]
    )
    row = mark_ready(
        conn, trial_id,
        (original_p50, original_p90), (alternative_p50, alternative_p90),
        training_digest(history),
    )
    return {
        "trial_id": str(row["trial_id"]),
        "status": row["status"],
        "original_p50_seconds": original_p50,
        "original_p90_seconds": original_p90,
        "alternative_p50_seconds": alternative_p50,
        "alternative_p90_seconds": alternative_p90,
        "saved_p90_seconds": original_p90 - alternative_p90,
        "saved_p50_seconds": original_p50 - alternative_p50,
    }


def _failure(trial, reason):
    return {
        "trial_id": str(trial["trial_id"]),
        "status": "failed",
        "reason": reason,
    }

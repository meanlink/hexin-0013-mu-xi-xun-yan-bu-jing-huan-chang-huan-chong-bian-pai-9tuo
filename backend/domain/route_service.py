from core.errors import DomainError
from domain.allocations import review_allocations
from domain.cue_order import current_cues
from domain.plan_repo import get_intervals, get_plan, insert_plan
from domain.quantiles import fit_intervals
from domain.route_repo import (
    BASE_PREFIX,
    ROUTE_FIELDS,
    get_cue,
    get_trial,
    insert_trial,
    list_trials,
    mark_adopted,
    route_of,
    update_cue_route,
)
from domain.show_repo import advance_revision, fetch_performance, fetch_planning_performance
from domain.timing_repo import recent_samples

CUE_FIELDS = ("cue_code", "ordinal", "scene", *ROUTE_FIELDS, "slot_limit_seconds")


def open_trial(conn, show_code, payload):
    """Snapshot the cue's current route and queue a side estimate for the alternative.

    The running order is untouched: the trial only records the workload it wants
    priced.  Locking the performance first serialises with cue edits so the
    snapshot cannot mix two revisions.
    """
    show = fetch_planning_performance(conn, show_code)
    cue = get_cue(conn, show_code, payload.cue_code, lock=True)
    if cue is None:
        raise DomainError(404, "cue not found on this performance")
    if route_of(payload.model_dump()) == route_of(cue):
        raise DomainError(409, "the alternative route repeats the cue's current route")
    if payload.hold_seconds >= cue["slot_limit_seconds"]:
        raise DomainError(409, "the alternative technical hold must fit inside the cue slot")
    trial = insert_trial(conn, show, cue, payload)
    return trial


def _cue_workload(cues, cue_code, route):
    rows = []
    for cue in cues:
        row = {field: cue[field] for field in CUE_FIELDS}
        if row["cue_code"] == cue_code:
            row.update({field: route[field] for field in ROUTE_FIELDS})
        rows.append(row)
    return rows


def _review(intervals, budget):
    total = sum(interval["p90_seconds"] for interval in intervals)
    problems = [
        f"{interval['cue_code']} P90 {interval['p90_seconds']}s exceeds its "
        f"{interval['slot_limit_seconds']}s window"
        for interval in intervals
        if interval["p90_seconds"] > interval["slot_limit_seconds"]
    ]
    if total > budget:
        problems.append(f"total P90 {total}s exceeds the {budget}s budget")
    return total, problems


def adopt_trial(conn, trial_id, actor, reason):
    """Switch the cue sheet and its estimates in one transaction, or change nothing.

    The performance row is locked first, so two simultaneous adoptions run one
    after the other: the later re-estimates from the cues as the earlier one
    left them ("算进先收下的走法").  Only when every cue's fresh P90 sits inside
    its window and the total stays within budget do the route, the revision and
    a new draft plan move together.
    """
    trial = get_trial(conn, trial_id)
    # Lock the performance before the trial row, matching cue edits and
    # publication, so two adoptions cannot invert lock order.
    show = fetch_planning_performance(conn, trial["show_code"])
    trial = get_trial(conn, trial_id, lock=True)
    cue = get_cue(conn, show["code"], trial["cue_code"], lock=True)
    if cue is None:
        raise DomainError(409, "the cue is no longer on this performance")
    if trial["status"] != "ready":
        raise DomainError(
            409, f"route trial is {trial['status']}; only a ready trial can be adopted"
        )
    if any(cue[field] != trial[f"{BASE_PREFIX}{field}"] for field in ROUTE_FIELDS):
        # The crew lead priced a route the cue no longer takes: back off.
        raise DomainError(
            409, "the cue's original route changed after the trial; request a fresh trial"
        )
    if trial["hold_seconds"] >= cue["slot_limit_seconds"]:
        # The window shrank under the priced hold since the trial was requested.
        raise DomainError(
            409,
            f"the alternative hold {trial['hold_seconds']}s does not fit the cue's "
            f"{cue['slot_limit_seconds']}s window",
        )

    cues = current_cues(conn, show["code"])
    adopted = _cue_workload(cues, trial["cue_code"], route_of(trial))
    history = recent_samples(conn, show["venue_class"], 400)
    try:
        intervals, metrics, digest = fit_intervals(history, adopted)
    except DomainError as exc:
        raise DomainError(409, "cannot re-estimate the running order: " + exc.detail) from None

    total, problems = _review(intervals, show["changeover_budget_seconds"])
    if problems:
        raise DomainError(409, "cannot switch the route: " + "; ".join(problems))

    update_cue_route(conn, show["code"], trial["cue_code"], route_of(trial))
    show = advance_revision(conn, show["code"])
    plan_id = insert_plan(conn, show, intervals, metrics, digest)
    adopted_trial = mark_adopted(conn, trial_id, actor, reason, plan_id)
    plan = get_plan(conn, plan_id)
    interval_rows = get_intervals(conn, plan_id)
    return {
        "trial": adopted_trial,
        "revision": show["revision"],
        "plan_id": str(plan_id),
        "intervals": interval_rows,
        "budget_review": review_allocations(plan, interval_rows),
        "total_p90_seconds": total,
    }


def _comparison(trial):
    if trial["original_p90_seconds"] is None:
        return None
    return {
        "original_p50_seconds": trial["original_p50_seconds"],
        "original_p90_seconds": trial["original_p90_seconds"],
        "alternative_p50_seconds": trial["alternative_p50_seconds"],
        "alternative_p90_seconds": trial["alternative_p90_seconds"],
        "saved_p50_seconds": trial["original_p50_seconds"] - trial["alternative_p50_seconds"],
        "saved_p90_seconds": trial["original_p90_seconds"] - trial["alternative_p90_seconds"],
    }


def _flags(show, cue, trial):
    original_changed = cue is None or any(
        cue[field] != trial[f"{BASE_PREFIX}{field}"] for field in ROUTE_FIELDS
    )
    return {
        "current_route": None if cue is None else route_of(cue),
        "original_route": route_of(trial, BASE_PREFIX),
        "original_route_changed": original_changed,
        "venue_class_changed": show["venue_class"] != trial["venue_class"],
    }


def _entry(show, cue, trial):
    flags = _flags(show, cue, trial)
    return {
        **trial,
        **flags,
        "comparison": _comparison(trial),
        "adoptable": (
            trial["status"] == "ready"
            and not flags["original_route_changed"]
            and show["state"] == "planning"
        ),
    }


def trial_view(conn, trial):
    show = fetch_performance(conn, trial["show_code"])
    cue = get_cue(conn, trial["show_code"], trial["cue_code"])
    return _entry(show, cue, trial)


def trial_list(conn, show_code):
    show = fetch_performance(conn, show_code)
    cues = {cue["cue_code"]: cue for cue in current_cues(conn, show_code)}
    return {
        "revision": show["revision"],
        "trials": [
            _entry(show, cues.get(trial["cue_code"]), trial)
            for trial in list_trials(conn, show_code)
        ],
    }

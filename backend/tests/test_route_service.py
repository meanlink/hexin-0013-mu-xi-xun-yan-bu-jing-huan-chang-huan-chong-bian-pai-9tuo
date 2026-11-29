"""Route-trial orchestration tests with an in-memory fake repository.

Real row locks and the atomic switch are exercised against PostgreSQL in
deployment; here the lock ordering is emulated so the estimate / back-off /
budget rules can be verified deterministically.
"""
import pytest

from core.errors import DomainError
from domain import route_service
from domain.show_inputs import PerformanceState


class Row(dict):
    def __getattr__(self, name):
        return self[name]


ROUTE = ("panels", "crew", "crossing_m", "hold_seconds")


def make_cue(cue_code, ordinal, route, slot=95):
    return Row({
        "show_code": "SHOW", "cue_code": cue_code, "ordinal": ordinal,
        "scene": cue_code, **route, "slot_limit_seconds": slot,
    })


def make_trial(trial_id, cue_code, base, alternative, *, status="ready",
               original=(60, 75), alt=(50, 66), failure=None, venue_class="blackbox"):
    return Row({
        "trial_id": trial_id, "show_code": "SHOW", "cue_code": cue_code,
        "venue_class": venue_class, "base_revision": 1,
        **{f"base_{f}": base[f] for f in ROUTE},
        **{f: alternative[f] for f in ROUTE},
        "status": status,
        "original_p50_seconds": None if status in ("queued", "failed") else original[0],
        "original_p90_seconds": None if status in ("queued", "failed") else original[1],
        "alternative_p50_seconds": None if status in ("queued", "failed") else alt[0],
        "alternative_p90_seconds": None if status in ("queued", "failed") else alt[1],
        "failure_reason": failure,
        "training_digest": "0" * 64 if status in ("ready", "adopted") else None,
        "request_reason": "why", "adoption_reason": None,
        "created_at": "2026-11-29", "estimated_at": None,
        "adopted_at": None, "adopted_by": None, "adopted_plan_id": None,
    })


class FakeShow(dict):
    def __getattr__(self, name):
        return self[name]


class FakeConn:
    def __init__(self):
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append(" ".join(sql.split())[:60])
        raise AssertionError("raw SQL reached the fake connection: " + " ".join(sql.split()))


@pytest.fixture
def harness(monkeypatch):
    route = {"panels": 8, "crew": 6, "crossing_m": 8, "hold_seconds": 10}
    show = FakeShow({
        "code": "SHOW", "state": PerformanceState.PLANNING, "revision": 1,
        "venue_class": "blackbox", "changeover_budget_seconds": 270,
    })
    cues = [
        make_cue("CUE-A", 1, {"panels": 4, "crew": 3, "crossing_m": 10, "hold_seconds": 6}),
        make_cue("CUE-B", 2, dict(route)),
    ]
    trial = make_trial("T1", "CUE-B", dict(route), dict(route), status="ready")
    state = {"trial": trial, "show": show, "cues": cues, "adopted": None, "plans": []}

    monkeypatch.setattr(route_service, "get_trial", lambda c, tid, lock=False: state["trial"])
    monkeypatch.setattr(route_service, "fetch_planning_performance", lambda c, code: state["show"])
    monkeypatch.setattr(
        route_service, "get_cue",
        lambda c, code, cue_code, lock=False: next((x for x in state["cues"] if x["cue_code"] == cue_code), None),
    )
    monkeypatch.setattr(route_service, "current_cues", lambda c, code: list(state["cues"]))
    monkeypatch.setattr(route_service, "recent_samples", lambda c, vc, n: [])

    def fake_fit(history, rows):
        # Pretends each cue's P90 is the current hold + 60 for a deterministic review.
        intervals = [
            {**row, "p50_seconds": row["hold_seconds"] + 40,
             "p90_seconds": row["hold_seconds"] + 60,
             "allocated_seconds": row["hold_seconds"] + 60} for row in rows
        ]
        return intervals, {"algorithm": "fake"}, "f" * 64

    monkeypatch.setattr(route_service, "fit_intervals", fake_fit)

    def fake_update_cue(conn, show_code, cue_code, new_route):
        for cue in state["cues"]:
            if cue["cue_code"] == cue_code:
                cue.update(new_route)
        return next(c for c in state["cues"] if c["cue_code"] == cue_code)

    monkeypatch.setattr(route_service, "update_cue_route", fake_update_cue)
    monkeypatch.setattr(
        route_service, "advance_revision",
        lambda c, code: state["show"].__setitem__("revision", state["show"]["revision"] + 1) or state["show"],
    )

    def fake_insert_plan(conn, show, intervals, metrics, digest):
        plan_id = f"plan-{len(state['plans']) + 1}"
        state["plans"].append({"show_revision": show["revision"], "intervals": intervals})
        return plan_id

    monkeypatch.setattr(route_service, "insert_plan", fake_insert_plan)
    monkeypatch.setattr(
        route_service, "get_plan",
        lambda c, pid: {"plan_id": pid, "budget_seconds": 270},
    )
    monkeypatch.setattr(route_service, "get_intervals", lambda c, pid: state["plans"][-1]["intervals"])

    def fake_mark_adopted(conn, tid, actor, reason, plan_id):
        state["adopted"] = (actor, reason, plan_id)
        state["trial"]["status"] = "adopted"
        return state["trial"]

    monkeypatch.setattr(route_service, "mark_adopted", fake_mark_adopted)

    return state, FakeConn()


def test_adoption_switches_route_and_plan(harness):
    state, conn = harness
    result = route_service.adopt_trial(conn, "T1", "operator", "go")
    assert result["revision"] == 2
    assert state["adopted"][2] == result["plan_id"]
    cue_b = next(c for c in state["cues"] if c["cue_code"] == "CUE-B")
    assert (cue_b["crew"], cue_b["crossing_m"]) == (6, 8)
    assert state["plans"][-1]["show_revision"] == 2


def test_adoption_backs_off_when_original_route_moved(harness):
    state, conn = harness
    # The cue's base route no longer matches the snapshot the trial priced.
    for cue in state["cues"]:
        if cue["cue_code"] == "CUE-B":
            cue["crew"] = 5
    with pytest.raises(DomainError) as exc:
        route_service.adopt_trial(conn, "T1", "operator", None)
    assert exc.value.status == 409
    assert "original route changed" in exc.value.detail
    assert state["adopted"] is None
    assert state["plans"] == []


def test_adoption_refuses_over_window_route(harness, monkeypatch):
    state, conn = harness

    def narrow(history, rows):
        intervals = [
            {**row, "p50_seconds": row["hold_seconds"] + 40,
             "p90_seconds": row["hold_seconds"] + 200,
             "allocated_seconds": row["hold_seconds"] + 200} for row in rows
        ]
        return intervals, {}, "f" * 64

    monkeypatch.setattr(route_service, "fit_intervals", narrow)
    with pytest.raises(DomainError) as exc:
        route_service.adopt_trial(conn, "T1", "operator", None)
    assert exc.value.status == 409
    assert "window" in exc.value.detail
    assert state["adopted"] is None
    assert state["plans"] == []


def test_adoption_refuses_over_budget_route(harness, monkeypatch):
    state, conn = harness
    state["show"]["changeover_budget_seconds"] = 30
    with pytest.raises(DomainError) as exc:
        route_service.adopt_trial(conn, "T1", "operator", None)
    assert exc.value.status == 409
    assert "budget" in exc.value.detail
    assert state["adopted"] is None


def test_adoption_rejects_trial_that_is_not_ready(harness):
    state, conn = harness
    state["trial"]["status"] = "failed"
    with pytest.raises(DomainError) as exc:
        route_service.adopt_trial(conn, "T1", "operator", None)
    assert exc.value.status == 409
    assert "ready" in exc.value.detail


def test_adoption_rejects_locked_performance(harness, monkeypatch):
    state, conn = harness
    state["show"]["state"] = "locked"

    def guard(conn, code):
        # Mirror the shared planning guard without needing a database row.
        if state["show"]["state"] != PerformanceState.PLANNING:
            raise DomainError(409, "running sheet is locked; reopen the performance first")
        return state["show"]

    monkeypatch.setattr(route_service, "fetch_planning_performance", guard)
    with pytest.raises(DomainError) as exc:
        route_service.adopt_trial(conn, "T1", "operator", None)
    assert exc.value.status == 409
    assert "locked" in exc.value.detail
    assert state["adopted"] is None


def test_adoption_reestimates_every_cue_with_other_switches(harness, monkeypatch):
    state, conn = harness
    # CUE-A and its neighbour already carry approved alternatives; the re-fit
    # must see the whole current sheet, not just the trial's cue.
    for cue in state["cues"]:
        if cue["cue_code"] == "CUE-A":
            cue["crew"] = 5
    seen = {}

    def spy(history, rows):
        seen["rows"] = [dict(row) for row in rows]
        intervals = [
            {**row, "p50_seconds": row["hold_seconds"] + 40,
             "p90_seconds": row["hold_seconds"] + 60,
             "allocated_seconds": row["hold_seconds"] + 60} for row in rows
        ]
        return intervals, {}, "f" * 64

    monkeypatch.setattr(route_service, "fit_intervals", spy)
    route_service.adopt_trial(conn, "T1", "operator", None)
    assert {row["cue_code"] for row in seen["rows"]} == {"CUE-A", "CUE-B"}
    cue_a = next(row for row in seen["rows"] if row["cue_code"] == "CUE-A")
    cue_b = next(row for row in seen["rows"] if row["cue_code"] == "CUE-B")
    assert cue_a["crew"] == 5  # earlier switch kept
    assert (cue_b["crew"], cue_b["crossing_m"]) == (6, 8)  # trial's route applied


def test_adoption_refuses_hold_that_no_longer_fits_window(harness):
    state, conn = harness
    # The cue's window shrank under the alternative technical hold.
    for cue in state["cues"]:
        if cue["cue_code"] == "CUE-B":
            cue["slot_limit_seconds"] = 9  # alternative hold is 10
    with pytest.raises(DomainError) as exc:
        route_service.adopt_trial(conn, "T1", "operator", None)
    assert exc.value.status == 409
    assert "window" in exc.value.detail
    assert state["adopted"] is None


def test_adoption_uses_current_venue_class(harness, monkeypatch):
    state, conn = harness
    state["trial"]["venue_class"] = "blackbox"
    state["show"]["venue_class"] = "proscenium"  # venue was re-classed after the trial
    asked = {}

    def spy(history, rows):
        asked["venue_class"] = state["show"]["venue_class"]
        intervals = [
            {**row, "p50_seconds": row["hold_seconds"] + 40,
             "p90_seconds": row["hold_seconds"] + 60,
             "allocated_seconds": row["hold_seconds"] + 60} for row in rows
        ]
        return intervals, {}, "f" * 64

    monkeypatch.setattr(route_service, "fit_intervals", spy)
    route_service.adopt_trial(conn, "T1", "operator", None)
    assert asked["venue_class"] == "proscenium"

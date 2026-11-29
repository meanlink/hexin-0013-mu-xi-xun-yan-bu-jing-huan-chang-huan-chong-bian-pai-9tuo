from datetime import date, timedelta

import numpy as np

from domain.route_estimates import estimate_trial
from domain.route_repo import BASE_PREFIX


def _history(n=120):
    rng = np.random.default_rng(3)
    rows = []
    for i in range(n):
        panels = int(rng.integers(2, 9))
        crew = int(rng.integers(2, 7))
        crossing = int(rng.integers(4, 28))
        hold = int(rng.integers(0, 20))
        elapsed = round(16 + 1.6 * panels + 5.2 * panels / crew + 1.1 * crossing + hold
                        + int(rng.integers(-4, 8)))
        rows.append({
            "sample_code": f"S-{i:03d}", "venue_class": "blackbox",
            "measured_on": date(2026, 9, 6) + timedelta(days=(i // 10) * 3),
            "panels": panels, "crew": crew, "crossing_m": crossing,
            "hold_seconds": hold, "elapsed_seconds": max(elapsed, hold + 2),
        })
    return rows


TRIAL_ID = "11111111-1111-1111-1111-111111111111"


def _trial(base, alternative, venue_class="blackbox", trial_id=TRIAL_ID):
    return {
        "trial_id": trial_id, "cue_code": "CUE-X", "venue_class": venue_class,
        **{f"{BASE_PREFIX}{field}": base[field] for field in base},
        **alternative,
    }


class FakeConn:
    def __init__(self, history, trial, *, fail_with=None):
        self.history = history
        self.trial = trial
        self.fail_with = fail_with
        self.ready = None
        self.failed = None

    def execute(self, sql, params=None):
        text = " ".join(sql.split())
        if text.startswith("SELECT * FROM route_trials"):
            return _One(self.trial)
        if text.startswith("SELECT * FROM changeover_samples"):
            return _Rows(self.history)
        if text.startswith("UPDATE route_trials SET status = 'ready'"):
            self.ready = params
            return _One({**self.trial, "status": "ready", "trial_id": params[-1]})
        if text.startswith("UPDATE route_trials SET status = 'failed'"):
            self.failed = params[0]
            return _One({**self.trial, "status": "failed"})
        raise AssertionError("unexpected SQL: " + text)


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)


class _One:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


BASE = {"panels": 6, "crew": 4, "crossing_m": 14, "hold_seconds": 8}
ALT = {"panels": 6, "crew": 6, "crossing_m": 8, "hold_seconds": 8}


def test_estimates_both_routes_with_one_model():
    history = _history()
    conn = FakeConn(history, _trial(BASE, ALT))
    result = estimate_trial(conn, TRIAL_ID)
    assert result["status"] == "ready"
    # House floors: P50 above the hold, P90 at least P50.
    assert result["original_p50_seconds"] >= BASE["hold_seconds"] + 1
    assert result["alternative_p50_seconds"] >= ALT["hold_seconds"] + 1
    assert result["original_p90_seconds"] >= result["original_p50_seconds"]
    assert result["alternative_p90_seconds"] >= result["alternative_p50_seconds"]
    assert result["saved_p90_seconds"] == (
        result["original_p90_seconds"] - result["alternative_p90_seconds"]
    )
    assert conn.ready is not None


def test_extra_crew_shortens_the_estimate():
    history = _history()
    result = estimate_trial(FakeConn(history, _trial(BASE, ALT)), TRIAL_ID)
    # Same panels, more crew, shorter crossing: the alternative should not price
    # slower than the route it replaces.
    assert result["alternative_p90_seconds"] <= result["original_p90_seconds"]


def test_out_of_range_route_fails_with_reason():
    history = _history()
    wild = {"panels": 18, "crew": 12, "crossing_m": 40, "hold_seconds": 90}
    conn = FakeConn(history, _trial(BASE, wild))
    result = estimate_trial(conn, TRIAL_ID)
    assert result["status"] == "failed"
    assert "training range" in result["reason"]
    assert conn.failed is not None and "training range" in conn.failed


def test_thin_history_fails_with_reason():
    conn = FakeConn(_history(12), _trial(BASE, ALT))
    result = estimate_trial(conn, TRIAL_ID)
    assert result["status"] == "failed"
    assert "30 timings" in result["reason"]

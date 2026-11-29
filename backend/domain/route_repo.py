from uuid import UUID, uuid4

from core.errors import DomainError

ROUTE_FIELDS = ("panels", "crew", "crossing_m", "hold_seconds")
BASE_PREFIX = "base_"


def _key(trial_id):
    # Job payloads carry the uuid as a string; normalise for uuid columns.
    return trial_id if isinstance(trial_id, UUID) else UUID(str(trial_id))


def route_of(row, prefix=""):
    return {field: row[f"{prefix}{field}"] for field in ROUTE_FIELDS}


def get_cue(conn, show_code, cue_code, *, lock=False):
    query = "SELECT * FROM scene_cues WHERE show_code = %s AND cue_code = %s"
    if lock:
        query += " FOR UPDATE"
    return conn.execute(query, (show_code, cue_code)).fetchone()


def insert_trial(conn, show, cue, payload):
    trial_id = uuid4()
    conn.execute(
        """INSERT INTO route_trials
           (trial_id, show_code, cue_code, venue_class, base_revision,
            base_panels, base_crew, base_crossing_m, base_hold_seconds,
            panels, crew, crossing_m, hold_seconds, request_reason)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (trial_id, show["code"], cue["cue_code"], show["venue_class"], show["revision"],
         cue["panels"], cue["crew"], cue["crossing_m"], cue["hold_seconds"],
         payload.panels, payload.crew, payload.crossing_m, payload.hold_seconds,
         payload.reason),
    )
    return get_trial(conn, trial_id)


def get_trial(conn, trial_id, *, lock=False):
    query = "SELECT * FROM route_trials WHERE trial_id = %s"
    if lock:
        query += " FOR UPDATE"
    row = conn.execute(query, (_key(trial_id),)).fetchone()
    if row is None:
        raise DomainError(404, "route trial not found")
    return row


def list_trials(conn, show_code):
    return conn.execute(
        """SELECT * FROM route_trials WHERE show_code = %s
           ORDER BY created_at DESC, trial_id LIMIT 50""",
        (show_code,),
    ).fetchall()


def mark_ready(conn, trial_id, original, alternative, digest):
    row = conn.execute(
        """UPDATE route_trials
           SET status = 'ready', original_p50_seconds = %s, original_p90_seconds = %s,
               alternative_p50_seconds = %s, alternative_p90_seconds = %s,
               training_digest = %s, estimated_at = now()
           WHERE trial_id = %s AND status = 'queued' RETURNING *""",
        (*original, *alternative, digest, _key(trial_id)),
    ).fetchone()
    if row is None:
        raise DomainError(409, "route trial is no longer queued for estimation")
    return row


def mark_failed(conn, trial_id, reason):
    return conn.execute(
        """UPDATE route_trials
           SET status = 'failed', failure_reason = %s, estimated_at = now()
           WHERE trial_id = %s AND status = 'queued' RETURNING *""",
        (reason, _key(trial_id)),
    ).fetchone()


def mark_adopted(conn, trial_id, actor, reason, plan_id):
    row = conn.execute(
        """UPDATE route_trials
           SET status = 'adopted', adopted_at = now(), adopted_by = %s,
               adoption_reason = %s, adopted_plan_id = %s
           WHERE trial_id = %s AND status = 'ready' RETURNING *""",
        (actor, reason, plan_id, _key(trial_id)),
    ).fetchone()
    if row is None:
        raise DomainError(409, "route trial is no longer ready to adopt")
    return row


def update_cue_route(conn, show_code, cue_code, route):
    return conn.execute(
        """UPDATE scene_cues
           SET panels = %s, crew = %s, crossing_m = %s, hold_seconds = %s
           WHERE show_code = %s AND cue_code = %s RETURNING *""",
        (route["panels"], route["crew"], route["crossing_m"], route["hold_seconds"],
         show_code, cue_code),
    ).fetchone()

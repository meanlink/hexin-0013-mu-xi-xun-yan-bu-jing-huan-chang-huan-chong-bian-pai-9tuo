-- A crew lead may price one alternative "走法" (panels / crew / crossing
-- distance / technical hold) for a single cue without touching the running
-- order.  The cue's route is snapshotted when the trial is requested so that
-- adoption can back off if that route has moved since.
CREATE TABLE IF NOT EXISTS route_trials (
    trial_id uuid PRIMARY KEY,
    show_code text NOT NULL REFERENCES performances(code) ON DELETE CASCADE,
    cue_code text NOT NULL,
    venue_class text NOT NULL CHECK (venue_class IN ('blackbox', 'proscenium', 'community')),
    base_revision integer NOT NULL CHECK (base_revision >= 1),
    base_panels integer NOT NULL CHECK (base_panels BETWEEN 1 AND 18),
    base_crew integer NOT NULL CHECK (base_crew BETWEEN 2 AND 12),
    base_crossing_m integer NOT NULL CHECK (base_crossing_m BETWEEN 1 AND 40),
    base_hold_seconds integer NOT NULL CHECK (base_hold_seconds BETWEEN 0 AND 90),
    panels integer NOT NULL CHECK (panels BETWEEN 1 AND 18),
    crew integer NOT NULL CHECK (crew BETWEEN 2 AND 12),
    crossing_m integer NOT NULL CHECK (crossing_m BETWEEN 1 AND 40),
    hold_seconds integer NOT NULL CHECK (hold_seconds BETWEEN 0 AND 90),
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'ready', 'failed', 'adopted')),
    original_p50_seconds integer,
    original_p90_seconds integer,
    alternative_p50_seconds integer,
    alternative_p90_seconds integer,
    failure_reason text,
    training_digest text CHECK (training_digest IS NULL OR length(training_digest) = 64),
    request_reason text,
    adoption_reason text,
    created_at timestamptz NOT NULL DEFAULT now(),
    estimated_at timestamptz,
    adopted_at timestamptz,
    adopted_by text,
    adopted_plan_id uuid REFERENCES buffer_plans(plan_id),
    FOREIGN KEY (show_code, cue_code) REFERENCES scene_cues(show_code, cue_code)
        ON DELETE CASCADE,
    CHECK ((original_p50_seconds IS NULL) = (original_p90_seconds IS NULL)),
    CHECK ((alternative_p50_seconds IS NULL) = (alternative_p90_seconds IS NULL)),
    CHECK ((status IN ('ready', 'adopted')) = (alternative_p50_seconds IS NOT NULL)),
    CHECK ((status IN ('ready', 'adopted')) = (original_p50_seconds IS NOT NULL)),
    CHECK ((status = 'failed') = (failure_reason IS NOT NULL)),
    CHECK ((status = 'queued') = (estimated_at IS NULL)),
    CHECK ((status = 'adopted') = (
        adopted_at IS NOT NULL AND adopted_by IS NOT NULL AND adopted_plan_id IS NOT NULL
    )),
    CHECK (original_p90_seconds IS NULL OR original_p90_seconds >= original_p50_seconds),
    CHECK (alternative_p90_seconds IS NULL OR alternative_p90_seconds >= alternative_p50_seconds),
    CHECK ((base_panels, base_crew, base_crossing_m, base_hold_seconds)
        <> (panels, crew, crossing_m, hold_seconds))
);

CREATE INDEX IF NOT EXISTS route_trials_show
    ON route_trials (show_code, created_at DESC, trial_id);

CREATE INDEX IF NOT EXISTS route_trials_cue
    ON route_trials (show_code, cue_code, created_at DESC);

-- Sealed blind comparison of seasonal smoothing settings.
CREATE TABLE blind_tests (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    created_by uuid NOT NULL REFERENCES users(id),
    state text NOT NULL CHECK (state IN (
        'pending','running','sealed','recalculating','blocked','issued','failed'
    )),
    holdout_days integer[] NOT NULL,
    candidate_ids text[] NOT NULL,
    scores jsonb,
    ranking jsonb,
    failure text,
    sealed_at timestamptz,
    issued_by uuid REFERENCES users(id),
    issued_at timestamptz,
    lease_owner text,
    lease_until timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (array_length(holdout_days, 1) = 3),
    CHECK (array_length(candidate_ids, 1) >= 1),
    CHECK ((state IN ('sealed','issued')) = (scores IS NOT NULL)),
    CHECK ((state = 'issued') = (issued_at IS NOT NULL)),
    CHECK ((state = 'failed') = (failure IS NOT NULL)),
    CHECK ((state = 'running') = (lease_until IS NOT NULL AND lease_owner IS NOT NULL))
);
CREATE TABLE blind_scores (
    blind_id uuid NOT NULL REFERENCES blind_tests(id) ON DELETE CASCADE,
    candidate_id text NOT NULL,
    holdout_day integer NOT NULL,
    mape double precision NOT NULL,
    actual_kwh jsonb NOT NULL,
    forecast_kwh jsonb NOT NULL,
    history_slots integer NOT NULL,
    PRIMARY KEY (blind_id, candidate_id, holdout_day)
);
-- Append-only registry of days a trial run has ever scored. Re-uploading a
-- batch cannot un-burn a day, so the same day can never serve as a blind holdout.
CREATE TABLE trial_burns (
    day_index integer PRIMARY KEY,
    run_id uuid REFERENCES runs(id),
    dataset_id uuid REFERENCES datasets(id),
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE blind_contaminations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    blind_id uuid NOT NULL REFERENCES blind_tests(id) ON DELETE CASCADE,
    holdout_day integer NOT NULL,
    kind text NOT NULL CHECK (kind IN ('trial_burn','replaced','unsealed')),
    run_id uuid REFERENCES runs(id),
    replacement_day integer,
    details jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX blind_tests_state ON blind_tests (state, created_at, id);
CREATE INDEX blind_scores_lookup ON blind_scores (blind_id, candidate_id);
CREATE INDEX blind_contamination_lookup ON blind_contaminations (blind_id, created_at);

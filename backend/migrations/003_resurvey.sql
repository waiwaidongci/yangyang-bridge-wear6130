CREATE TABLE resurvey_batches (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    incumbent_run_id uuid NOT NULL REFERENCES runs(id),
    candidate_run_id uuid NOT NULL REFERENCES runs(id),
    survey_date date NOT NULL,
    quota integer NOT NULL CHECK (quota >= 1),
    seed bigint NOT NULL,
    frame_size integer NOT NULL CHECK (frame_size >= 1),
    strata jsonb NOT NULL,
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','assessed')),
    result jsonb,
    created_by uuid NOT NULL REFERENCES users(id),
    request_key text,
    created_at timestamptz NOT NULL DEFAULT now(),
    assessed_at timestamptz,
    UNIQUE (created_by, request_key),
    CHECK (incumbent_run_id <> candidate_run_id),
    CHECK ((state='assessed') = (result IS NOT NULL)),
    CHECK ((state='assessed') = (assessed_at IS NOT NULL))
);
CREATE TABLE resurvey_points (
    batch_id uuid NOT NULL REFERENCES resurvey_batches(id) ON DELETE CASCADE,
    point_id text NOT NULL,
    stratum text NOT NULL CHECK (stratum IN ('flagged','other')),
    selected boolean NOT NULL,
    inclusion_probability double precision,
    incumbent_prediction_mm double precision NOT NULL,
    candidate_prediction_mm double precision NOT NULL,
    measured_wear_mm double precision,
    received_at timestamptz,
    PRIMARY KEY (batch_id, point_id),
    CHECK (selected = (inclusion_probability IS NOT NULL)),
    CHECK (inclusion_probability IS NULL OR inclusion_probability > 0),
    CHECK ((measured_wear_mm IS NULL) = (received_at IS NULL)),
    CHECK (selected OR measured_wear_mm IS NULL)
);
CREATE INDEX resurvey_batches_recent ON resurvey_batches (created_at DESC, id DESC);
CREATE INDEX resurvey_batches_lineage ON resurvey_batches (dataset_id, created_at DESC);
CREATE INDEX resurvey_points_pending ON resurvey_points (batch_id) WHERE selected AND measured_wear_mm IS NULL;

-- Blind trials for relaxing the fold-density split line, one material at a time.
CREATE TABLE fold_line_trials (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    material text NOT NULL CHECK (material IN ('cotton','silicone','polyester')),
    status text NOT NULL DEFAULT 'collecting'
        CHECK (status IN ('collecting','ready','decided')),
    roster_size integer NOT NULL CHECK (roster_size BETWEEN 1 AND 200),
    reference_ids jsonb NOT NULL,
    bandwidth double precision NOT NULL,
    model_fingerprint text NOT NULL,
    candidate_quantile double precision NOT NULL,
    candidate_threshold double precision NOT NULL,
    legacy_threshold double precision NOT NULL,
    inspection_version integer NOT NULL DEFAULT 0,
    ready_at timestamptz,
    decided_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX fold_line_trials_material ON fold_line_trials (material, id DESC);
-- Only one blind trial may be open for a material at any moment.
CREATE UNIQUE INDEX fold_line_trials_one_open_per_material
    ON fold_line_trials (material) WHERE status IN ('collecting','ready');

CREATE TABLE fold_line_trial_mats (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trial_id bigint NOT NULL REFERENCES fold_line_trials(id) ON DELETE CASCADE,
    mat_id bigint NOT NULL REFERENCES returned_mats(id),
    predicted_lane text NOT NULL CHECK (predicted_lane IN ('clean','dry_rewash','wet_rewash')),
    predicted_reason text NOT NULL
        CHECK (predicted_reason IN ('wet','visible_soil','low_density','profile_match')),
    log_density double precision NOT NULL,
    UNIQUE (trial_id, mat_id)
);
CREATE INDEX fold_line_trial_mats_trial ON fold_line_trial_mats (trial_id);

CREATE TABLE fold_line_inspections (
    trial_mat_id bigint PRIMARY KEY REFERENCES fold_line_trial_mats(id) ON DELETE CASCADE,
    verdict text NOT NULL CHECK (verdict IN ('clean','rewash')),
    recorded_by bigint NOT NULL REFERENCES users(id),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE fold_line_decisions (
    trial_id bigint PRIMARY KEY REFERENCES fold_line_trials(id),
    material text NOT NULL CHECK (material IN ('cotton','silicone','polyester')),
    decision text NOT NULL CHECK (decision IN ('activated','rejected')),
    inspection_version integer NOT NULL,
    basis jsonb NOT NULL,
    decided_by bigint NOT NULL REFERENCES users(id),
    decided_at timestamptz NOT NULL DEFAULT now()
);

-- The line and shared fold model that sealed handovers actually screen against.
CREATE TABLE active_fold_lines (
    material text PRIMARY KEY CHECK (material IN ('cotton','silicone','polyester')),
    trial_id bigint NOT NULL REFERENCES fold_line_trials(id),
    reference_ids jsonb NOT NULL,
    bandwidth double precision NOT NULL,
    model_fingerprint text NOT NULL,
    threshold_rule text NOT NULL CHECK (threshold_rule IN ('q10','q05')),
    threshold_value double precision NOT NULL,
    activated_by bigint NOT NULL REFERENCES users(id),
    activated_at timestamptz NOT NULL DEFAULT now()
);

-- Every sealed screening keeps the line rule and model fingerprint it was judged with.
ALTER TABLE fold_screenings
    ADD COLUMN model_fingerprint text,
    ADD COLUMN threshold_rule text;

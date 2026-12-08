-- Bilingual intake lanes, late supplements, capacity-aware batch triage and
-- versioned adjudication rules. Every assessment keeps its own immutable
-- evidence snapshot; later supplements or rule updates never rewrite it.

-- One evidence record per language lane (zh = Chinese body, en = English
-- transfer sheet) for each catalog assessment.
CREATE TABLE catalog_assessment_sides (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    assessment_id bigint NOT NULL REFERENCES catalog_assessments (id) ON DELETE CASCADE,
    lane text NOT NULL CHECK (lane IN ('zh', 'en')),
    lane_text text NOT NULL DEFAULT '',
    category text NOT NULL CHECK (category IN ('short', 'extended', 'permanent')),
    confidence double precision NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    scores jsonb NOT NULL CHECK (jsonb_typeof(scores) = 'object'),
    matched_terms integer NOT NULL CHECK (matched_terms >= 0),
    matched_tokens jsonb NOT NULL CHECK (jsonb_typeof(matched_tokens) = 'array'),
    recognizable boolean NOT NULL,
    evidence_status text NOT NULL CHECK (evidence_status IN ('hit', 'zero_terms', 'absent')),
    text_digest text NOT NULL CHECK (length(text_digest) = 64),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (assessment_id, lane)
);
CREATE INDEX catalog_assessment_sides_assessment ON catalog_assessment_sides (assessment_id);

-- Rule version stamped on every assessment and triage batch so that rules
-- published later never invalidate earlier suggestions.
ALTER TABLE catalog_assessments ADD COLUMN rule_version text NOT NULL DEFAULT 'legacy-single-v0';
ALTER TABLE catalog_assessments ADD COLUMN input_digest text CHECK (input_digest IS NULL OR length(input_digest) = 64);
ALTER TABLE catalog_assessments ADD COLUMN missing_sides jsonb NOT NULL DEFAULT '[]'
    CHECK (jsonb_typeof(missing_sides) = 'array');

-- Late-arriving supplementary records (for example the English transfer sheet
-- arriving after the Chinese-only intake summary). Recording one never touches
-- existing assessments; a new assessment must be run to include it.
CREATE TABLE box_supplements (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    accession text NOT NULL REFERENCES archive_boxes (accession),
    lane text NOT NULL DEFAULT 'auto' CHECK (lane IN ('auto', 'zh', 'en')),
    text text NOT NULL CHECK (length(text) BETWEEN 2 AND 1600),
    source_ref text NOT NULL CHECK (length(source_ref) BETWEEN 3 AND 96),
    received_at timestamptz NOT NULL DEFAULT now(),
    recorded_by text NOT NULL
);
CREATE INDEX box_supplements_by_accession ON box_supplements (accession, id);

-- Adjudication rule versions. The active row drives new batches only.
CREATE TABLE catalog_rule_versions (
    version text PRIMARY KEY,
    min_confidence double precision NOT NULL DEFAULT 0.60 CHECK (min_confidence BETWEEN 0 AND 1),
    review_capacity integer NOT NULL DEFAULT 5 CHECK (review_capacity BETWEEN 0 AND 100),
    conflict_policy text NOT NULL DEFAULT 'block_direct_proposal'
        CHECK (conflict_policy IN ('block_direct_proposal', 'route_to_review')),
    note text,
    published_by text NOT NULL,
    published_at timestamptz NOT NULL DEFAULT now(),
    active boolean NOT NULL DEFAULT false
);
INSERT INTO catalog_rule_versions (version, min_confidence, review_capacity, conflict_policy, note, published_by, active)
VALUES ('bilingual-triage-v1', 0.60, 5, 'block_direct_proposal',
        'Chinese and English lanes are scored separately; disagreements and missing lanes are recorded; conflict blocks direct proposal entry.',
        'system', true)
ON CONFLICT (version) DO NOTHING;

-- One batch adjudication run over a list of boxes.
CREATE TABLE triage_batches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_no text NOT NULL UNIQUE,
    rule_version text NOT NULL,
    review_capacity integer NOT NULL CHECK (review_capacity BETWEEN 0 AND 100),
    accessions jsonb NOT NULL CHECK (jsonb_typeof(accessions) = 'array'),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    error text,
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz
);

-- Per-box routing verdict left by the system for every box in the batch.
CREATE TABLE box_triage_results (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id bigint NOT NULL REFERENCES triage_batches (id) ON DELETE CASCADE,
    accession text NOT NULL REFERENCES archive_boxes (accession),
    assessment_id bigint NOT NULL REFERENCES catalog_assessments (id),
    route text NOT NULL CHECK (route IN ('proposal_ready', 'manual_review', 'review_waiting')),
    decision_code text NOT NULL,
    reason text NOT NULL,
    message text NOT NULL DEFAULT '',
    reason_codes jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(reason_codes) = 'array'),
    missing_sides jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(missing_sides) = 'array'),
    suggested_category text CHECK (suggested_category IN ('short', 'extended', 'permanent')),
    priority integer NOT NULL CHECK (priority BETWEEN 0 AND 3),
    risk_score double precision NOT NULL DEFAULT 0,
    review_slot integer CHECK (review_slot IS NULL OR review_slot >= 1),
    capacity_deferred boolean NOT NULL DEFAULT false,
    rule_version text NOT NULL,
    review_status text NOT NULL DEFAULT 'pending'
        CHECK (review_status IN ('pending', 'cleared', 'rejected')),
    review_note text,
    reviewed_by text,
    reviewed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (batch_id, accession)
);
CREATE INDEX box_triage_results_by_box ON box_triage_results (accession, id DESC);
CREATE INDEX box_triage_results_review ON box_triage_results (assessment_id, review_status);

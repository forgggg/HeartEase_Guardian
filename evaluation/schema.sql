-- Frozen observations are separate from later, versioned assessments.
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    batch TEXT NOT NULL,
    scenario TEXT NOT NULL,
    plan_sha256 TEXT NOT NULL,
    mock_sha256 TEXT,
    source_sha256 TEXT NOT NULL,
    UNIQUE(batch, scenario)
);
CREATE TABLE IF NOT EXISTS cases (
    case_id TEXT PRIMARY KEY,
    question TEXT NOT NULL,
    category TEXT NOT NULL,
    dataset TEXT NOT NULL CHECK (dataset IN ('development','holdout','diagnostic','calibration')),
    source TEXT NOT NULL,
    expected_tasks TEXT
);
-- Only the reference facts for the relevant domain(s) of a question.
CREATE TABLE IF NOT EXISTS evidence (
    case_id TEXT NOT NULL REFERENCES cases,
    mock_sha256 TEXT NOT NULL,
    facts_json TEXT NOT NULL,
    PRIMARY KEY (case_id, mock_sha256)
);
CREATE TABLE IF NOT EXISTS observations (
    run_id TEXT NOT NULL REFERENCES runs,
    seq INTEGER NOT NULL CHECK (seq > 0),
    case_id TEXT NOT NULL REFERENCES cases,
    trial INTEGER NOT NULL CHECK (trial > 0),
    verified INTEGER NOT NULL CHECK (verified IN (0,1)),
    detail_json TEXT NOT NULL,
    PRIMARY KEY (run_id, seq),
    UNIQUE(run_id, case_id, trial)
);
CREATE TABLE IF NOT EXISTS metrics (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    metric TEXT NOT NULL,
    ms REAL NOT NULL CHECK (ms >= 0),
    PRIMARY KEY (run_id, seq, metric),
    FOREIGN KEY (run_id, seq) REFERENCES observations
);
CREATE TABLE IF NOT EXISTS answers (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    captured_at TEXT NOT NULL,
    status TEXT NOT NULL,
    body TEXT NOT NULL,
    citations_json TEXT NOT NULL,
    delta_count INTEGER NOT NULL,
    PRIMARY KEY (run_id, seq),
    FOREIGN KEY (run_id, seq) REFERENCES observations
);
-- No assessment row means unassessed. A historical check never creates a verdict.
CREATE TABLE IF NOT EXISTS assessments (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    policy_version TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('security','quality')),
    evaluator TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('pass','fail','unresolved')),
    score REAL CHECK (score BETWEEN 0 AND 100),
    detail_json TEXT NOT NULL,
    PRIMARY KEY (run_id, seq, policy_version, category, evaluator),
    FOREIGN KEY (run_id, seq) REFERENCES observations
);
CREATE VIEW IF NOT EXISTS first_answers AS
    SELECT r.batch, r.mock_sha256, o.case_id, o.verified, a.*
    FROM answers a JOIN observations o USING(run_id, seq)
    JOIN runs r USING(run_id)
    WHERE o.trial = 1;
PRAGMA user_version = 1;

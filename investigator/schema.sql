CREATE TABLE IF NOT EXISTS investigator_activation (id INTEGER PRIMARY KEY, activated_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS investigations (
    incident_id TEXT PRIMARY KEY, parent_ts TEXT NOT NULL, detector TEXT NOT NULL,
    payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    analysis_attempts INTEGER NOT NULL DEFAULT 0, delivery_attempts INTEGER NOT NULL DEFAULT 0,
    claim TEXT, claim_until DOUBLE PRECISION NOT NULL DEFAULT 0,
    next_attempt DOUBLE PRECISION NOT NULL DEFAULT 0, ambiguous INTEGER NOT NULL DEFAULT 0,
    answer TEXT, execution_log TEXT, transport_meta TEXT, reply TEXT, reply_ts TEXT,
    error_code TEXT, created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS investigations_due ON investigations (status, next_attempt, claim_until);

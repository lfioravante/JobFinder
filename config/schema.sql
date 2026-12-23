PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_job_id TEXT NOT NULL,
    dedup_hash TEXT NOT NULL,
    canonical_apply_url TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT,
    description TEXT,
    match_score INTEGER,
    match_reason TEXT,
    status TEXT NOT NULL DEFAULT 'DISCOVERED',
    claimed_by TEXT,
    lease_expires_at TEXT,
    discovered_at TEXT NOT NULL DEFAULT (datetime('now')),
    notified_at TEXT,
    UNIQUE(source, external_job_id)
);

CREATE INDEX IF NOT EXISTS idx_jobs_dedup ON jobs(dedup_hash);
CREATE INDEX IF NOT EXISTS idx_jobs_queue ON jobs(status, source, lease_expires_at);

CREATE TABLE IF NOT EXISTS platform_control (
    platform TEXT PRIMARY KEY,
    circuit_state TEXT NOT NULL DEFAULT 'CLOSED',
    opened_at TEXT,
    reason TEXT
);

INSERT OR IGNORE INTO platform_control (platform, circuit_state) VALUES
    ('linkedin', 'CLOSED'),
    ('indeed', 'CLOSED'),
    ('greenhouse', 'CLOSED'),
    ('lever', 'CLOSED'),
    ('ashby', 'CLOSED');

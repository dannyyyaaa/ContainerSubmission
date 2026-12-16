CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    login TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at TEXT NOT NULL,
    csrf TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS containers (
    id INTEGER PRIMARY KEY,
    number TEXT NOT NULL UNIQUE,
    type TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL,
    profile TEXT NOT NULL,
    actor_id INTEGER NOT NULL REFERENCES users(id),
    state TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS import_rows (
    id INTEGER PRIMARY KEY,
    import_id INTEGER NOT NULL REFERENCES imports(id),
    sheet TEXT NOT NULL,
    row_no INTEGER NOT NULL,
    raw_number TEXT,
    normalized TEXT,
    type TEXT,
    result TEXT NOT NULL,
    reason TEXT,
    container_id INTEGER REFERENCES containers(id),
    UNIQUE (import_id, sheet, row_no)
);

CREATE TABLE IF NOT EXISTS import_event_rows (
    id INTEGER PRIMARY KEY,
    import_id INTEGER NOT NULL REFERENCES imports(id),
    sheet TEXT NOT NULL,
    row_no INTEGER NOT NULL,
    raw_number TEXT,
    normalized TEXT,
    kind TEXT,
    occurred_at TEXT,
    payload_json TEXT,
    reason_text TEXT,
    result TEXT NOT NULL,
    error TEXT,
    UNIQUE (import_id, sheet, row_no)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    container_id INTEGER NOT NULL REFERENCES containers(id),
    kind TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    actor_id INTEGER NOT NULL REFERENCES users(id),
    reason TEXT,
    payload_json TEXT NOT NULL,
    request_key TEXT UNIQUE
);

CREATE INDEX IF NOT EXISTS idx_events_container_time
    ON events (container_id, occurred_at, id);

CREATE TRIGGER IF NOT EXISTS events_no_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events: изменение запрещено');
END;

CREATE TRIGGER IF NOT EXISTS events_no_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events: удаление запрещено');
END;

CREATE TABLE IF NOT EXISTS inspections (
    id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL UNIQUE REFERENCES events(id),
    description TEXT NOT NULL,
    photo_key TEXT,
    sha256 TEXT
);

CREATE TABLE IF NOT EXISTS repairs (
    id INTEGER PRIMARY KEY,
    start_event_id INTEGER NOT NULL UNIQUE REFERENCES events(id),
    inspection_id INTEGER NOT NULL REFERENCES inspections(id),
    contractor TEXT NOT NULL,
    finish_event_id INTEGER UNIQUE REFERENCES events(id),
    cost_kop INTEGER
);

CREATE TABLE IF NOT EXISTS rent_expectations (
    issue_event_id INTEGER PRIMARY KEY REFERENCES events(id),
    expected_date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS charges (
    id INTEGER PRIMARY KEY,
    issue_event_id INTEGER NOT NULL UNIQUE REFERENCES events(id),
    return_event_id INTEGER NOT NULL UNIQUE REFERENCES events(id),
    total_days INTEGER NOT NULL,
    free_used INTEGER NOT NULL,
    paid_days INTEGER NOT NULL,
    rate_kop INTEGER NOT NULL,
    amount_kop INTEGER NOT NULL,
    rule_version TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    charge_id INTEGER NOT NULL UNIQUE REFERENCES charges(id),
    key TEXT NOT NULL UNIQUE,
    number TEXT UNIQUE,
    status TEXT NOT NULL,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS mock_receipts (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    body_hash TEXT NOT NULL,
    number TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edo_exchanges (
    id INTEGER PRIMARY KEY,
    doc_key TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL UNIQUE,
    provider TEXT NOT NULL,
    status TEXT NOT NULL,
    external_number TEXT UNIQUE,
    last_error TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mock_diadoc_receipts (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    body_hash TEXT NOT NULL,
    number TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL
);

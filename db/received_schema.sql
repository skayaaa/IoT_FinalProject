-- Destination database: everything the subscriber received over MQTT.
CREATE TABLE IF NOT EXISTS received_readings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    TEXT    NOT NULL UNIQUE,      -- transport-level duplicate guard (QoS 1 resends)
    device_id   TEXT    NOT NULL,
    metric      TEXT    NOT NULL,
    value       REAL    NOT NULL,
    unit        TEXT    NOT NULL,
    measured_at TEXT    NOT NULL,             -- time in the field (from the message)
    received_at TEXT    NOT NULL,             -- wall-clock time the subscriber stored it
    topic       TEXT    NOT NULL,
    UNIQUE (device_id, metric, measured_at)   -- device-level duplicate guard (same measurement sent twice)
);
CREATE INDEX IF NOT EXISTS idx_recv_device ON received_readings (device_id, metric, measured_at);

CREATE TABLE IF NOT EXISTS rejected_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT NOT NULL,
    topic       TEXT NOT NULL,
    payload     TEXT,
    reason      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id       TEXT NOT NULL,
    device_id     TEXT NOT NULL,
    metric        TEXT,
    severity      TEXT NOT NULL,
    message       TEXT NOT NULL,
    trigger_value REAL,
    threshold     REAL,
    measured_at   TEXT,
    status        TEXT NOT NULL CHECK (status IN ('active', 'resolved')),
    raised_at     TEXT NOT NULL,
    resolved_at   TEXT
);

CREATE TABLE IF NOT EXISTS event_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL,
    level     TEXT NOT NULL,
    component TEXT NOT NULL,
    event     TEXT NOT NULL,
    detail    TEXT
);

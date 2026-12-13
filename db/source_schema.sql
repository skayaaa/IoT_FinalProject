-- Source database: the original dataset that the simulator replays.
CREATE TABLE IF NOT EXISTS devices (
    device_id   TEXT PRIMARY KEY,
    device_type TEXT NOT NULL,
    location    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_readings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    TEXT    NOT NULL UNIQUE,      -- id carried inside every MQTT message
    device_id   TEXT    NOT NULL REFERENCES devices(device_id),
    measured_at TEXT    NOT NULL,             -- ISO-8601 UTC, original field time
    metric      TEXT    NOT NULL,
    value       REAL,                         -- NULL = sensor returned nothing (test case)
    unit        TEXT    NOT NULL,
    note        TEXT                          -- marks deliberately injected test anomalies
);

CREATE INDEX IF NOT EXISTS idx_source_time ON source_readings (measured_at, id);

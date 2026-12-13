-- Handy queries for showing the data in DB Browser for SQLite (or any SQLite tool).
-- Open data\received.db READ-ONLY while the system runs, and re-run a query (Ctrl+Enter / F5)
-- to see new rows. Times are stored in UTC; datetime(x, '+3 hours') shows Turkey time.

-- 1) Newest ingested readings (watch this grow during the demo)
SELECT id, device_id, metric, value, unit,
       datetime(measured_at, '+3 hours') AS field_time_tr,
       datetime(received_at, '+3 hours') AS received_tr
FROM received_readings
ORDER BY id DESC
LIMIT 20;

-- 2) How many readings per device and metric
SELECT device_id, metric, COUNT(*) AS readings, ROUND(MIN(value), 1) AS min, ROUND(MAX(value), 1) AS max
FROM received_readings
GROUP BY device_id, metric
ORDER BY device_id, metric;

-- 3) Alerts: open ones first, then the history
SELECT status, severity, rule_id, device_id, trigger_value, threshold,
       datetime(measured_at, '+3 hours') AS field_time_tr,
       datetime(raised_at, '+3 hours')   AS raised_tr,
       datetime(resolved_at, '+3 hours') AS resolved_tr
FROM alerts
ORDER BY status = 'active' DESC, id DESC;

-- 4) Rejected messages and why (validation + duplicates)
SELECT datetime(received_at, '+3 hours') AS received_tr, topic, reason
FROM rejected_messages
ORDER BY id DESC;

-- 5) Event log: connects, disconnects, alerts, config reloads, gaps
SELECT datetime(ts, '+3 hours') AS time_tr, level, event, detail
FROM event_log
ORDER BY id DESC
LIMIT 30;

-- 6) Latest value of every sensor (current state)
SELECT r.device_id, r.metric, r.value, r.unit, datetime(r.measured_at, '+3 hours') AS field_time_tr
FROM received_readings r
JOIN (SELECT device_id, metric, MAX(measured_at) AS m FROM received_readings GROUP BY device_id, metric) last
  ON last.device_id = r.device_id AND last.metric = r.metric AND last.m = r.measured_at
ORDER BY r.device_id, r.metric;

-- 7) Source vs received: which source readings never arrived and why.
--    Run in received.db after attaching the source database once:
--    ATTACH DATABASE 'data/source.db' AS src;   (use the full path if the tool needs it)
SELECT s.event_id, s.device_id, s.metric, s.value, datetime(s.measured_at, '+3 hours') AS field_time_tr, s.note
FROM src.source_readings s
LEFT JOIN received_readings r ON r.event_id = s.event_id
WHERE r.event_id IS NULL
  AND s.measured_at <= (SELECT MAX(measured_at) FROM received_readings);

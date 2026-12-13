"""Ingestion service: receives MQTT readings, validates, stores and raises alerts.

Reliability behaviour
  * Persistent session (fixed client id, clean_session=False) + QoS 1:
    while this service is stopped the broker queues messages for it, and they
    are delivered when it comes back - nothing is lost during a restart.
  * Automatic reconnect with back-off if the broker goes down.
  * Duplicates are ignored twice over: by event_id (same message delivered
    again) and by (device, metric, measured_at) (same measurement sent twice).
  * Invalid messages are never stored as readings; they go to
    rejected_messages with the reason.
  * config.toml is re-read when it changes, so thresholds can be tuned live.

Usage:  python subscriber.py
"""
from __future__ import annotations

import threading
import time

import paho.mqtt.client as mqtt

from common import (CONFIG_PATH, connect, db_path, init_schema, load_config, mqtt_credentials,
                    setup_logging, topics, utc_now_iso)
from rules import AlertEvent, RuleEngine, misplaced_clear_levels
from validator import ValidationError, validate_message

log = setup_logging("subscriber")


class Ingestor:
    def __init__(self, config: dict):
        self.config = config
        self.t = topics(config)
        self.db_lock = threading.Lock()
        self.engine_lock = threading.Lock()   # message thread and watchdog both touch the rule engine
        self.db = connect(db_path(config, "received"))
        init_schema(self.db, "received_schema.sql")

        self.engine = RuleEngine(config["rules"])
        self._restore_active_alerts()
        self.last_seen: dict[str, float] = {}   # device -> monotonic time of last valid reading
        self.last_seq: dict[tuple[str, str], int] = {}   # (device, metric) -> last replay step seen
        self.config_mtime = CONFIG_PATH.stat().st_mtime
        self.stats = {"stored": 0, "rejected": 0, "duplicates": 0}

        user, password = mqtt_credentials("ingestor")
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="farm-ingestor",
                                  clean_session=False)
        self.client.username_pw_set(user, password)
        self.client.reconnect_delay_set(min_delay=1, max_delay=15)
        self.client.on_connect = self.on_connect
        self.client.on_disconnect = self.on_disconnect
        self.client.on_message = self.on_message

    # --- persistence helpers ------------------------------------------------
    def log_event(self, level: str, event: str, detail: str = "") -> None:
        getattr(log, level.lower())("%s %s", event, detail)
        with self.db_lock:
            self.db.execute("INSERT INTO event_log (ts, level, component, event, detail) VALUES (?, ?, ?, ?, ?)",
                            (utc_now_iso(), level.upper(), "subscriber", event, detail))
            self.db.commit()

    def _restore_active_alerts(self) -> None:
        """After a restart, remember which alerts are still open so they are not raised twice."""
        rows = self.db.execute("SELECT rule_id, device_id FROM alerts WHERE status = 'active'").fetchall()
        self.engine.active.update((r["rule_id"], r["device_id"]) for r in rows)

    def store_alert(self, ev: AlertEvent) -> None:
        now = utc_now_iso()
        with self.db_lock:
            if ev.action == "raise":
                self.db.execute(
                    "INSERT INTO alerts (rule_id, device_id, metric, severity, message, trigger_value, threshold, "
                    "measured_at, status, raised_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)",
                    (ev.rule_id, ev.device_id, ev.metric, ev.severity, ev.message, ev.value, ev.threshold,
                     ev.measured_at, now))
            else:
                self.db.execute(
                    "UPDATE alerts SET status = 'resolved', resolved_at = ? "
                    "WHERE rule_id = ? AND device_id = ? AND status = 'active'",
                    (now, ev.rule_id, ev.device_id))
            self.db.commit()
        level = "WARNING" if ev.action == "raise" else "INFO"
        self.log_event(level, f"ALERT {ev.action.upper()}",
                       f"{ev.rule_id} on {ev.device_id} value={ev.value} threshold={ev.threshold}")

    def reject(self, topic: str, payload: bytes, reason: str) -> None:
        with self.db_lock:
            self.db.execute("INSERT INTO rejected_messages (received_at, topic, payload, reason) VALUES (?, ?, ?, ?)",
                            (utc_now_iso(), topic, payload[:500].decode("utf-8", errors="replace"), reason))
            self.db.commit()

    # --- MQTT callbacks -----------------------------------------------------
    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("Broker refused connection: %s", reason_code)
            return
        resumed = "resumed persistent session" if flags.session_present else "new session"
        self.log_event("INFO", "CONNECTED", f"to broker ({resumed})")
        client.subscribe([(f"{self.t['data']}/#", 1), (f"{self.t['status']}/#", 1)])

    def on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.log_event("WARNING", "DISCONNECTED", f"from broker ({reason_code}) - reconnecting automatically")

    def on_message(self, client, userdata, msg):
        try:
            if msg.topic.startswith(self.t["status"] + "/"):
                state = msg.payload.decode("utf-8", errors="replace")[:20]
                self.log_event("INFO" if state == "online" else "WARNING", "STATUS",
                               f"{msg.topic.rsplit('/', 1)[-1]} is {state}")
                return
            self.handle_reading(msg.topic, msg.payload)
        except Exception:  # never let one bad message kill the network thread
            log.exception("Unexpected error while handling message on %s", msg.topic)

    def handle_reading(self, topic: str, payload: bytes) -> None:
        try:
            reading = validate_message(topic, payload, self.config, self.t["data"])
        except ValidationError as exc:
            self.stats["rejected"] += 1
            self.reject(topic, payload, str(exc))
            self.log_event("WARNING", "REJECTED", f"{topic}: {exc}")
            return

        with self.db_lock:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO received_readings "
                "(event_id, device_id, metric, value, unit, measured_at, received_at, topic) "
                "VALUES (:event_id, :device_id, :metric, :value, :unit, :measured_at, :received_at, :topic)",
                {**reading, "received_at": utc_now_iso(), "topic": topic})
            self.db.commit()
        # Any valid message (even a duplicate) proves the device can still communicate.
        self.last_seen[reading["device_id"]] = time.monotonic()
        if cur.rowcount == 0:
            self.stats["duplicates"] += 1
            self.reject(topic, payload, "duplicate (already stored)")
            self.log_event("INFO", "DUPLICATE", f"{reading['event_id']} {reading['device_id']} "
                                                f"{reading['metric']} {reading['measured_at']} ignored")
            return

        self.stats["stored"] += 1
        self.check_sequence(reading)
        with self.engine_lock:
            events = self.engine.evaluate(reading)
        for ev in events:
            self.store_alert(ev)
        if self.stats["stored"] % 40 == 0:
            log.info("Progress: %s", self.stats)

    def check_sequence(self, reading: dict) -> None:
        """Log missing measurements: the replay step number should grow by 1 per stream."""
        seq = reading.get("seq")
        if seq is None:
            return
        key = (reading["device_id"], reading["metric"])
        last = self.last_seq.get(key)
        if last is not None and seq > last + 1:
            self.log_event("WARNING", "GAP", f"{key[0]} {key[1]}: {seq - last - 1} step(s) missing "
                                             f"before {reading['measured_at']}")
        if last is None or seq > last:
            self.last_seq[key] = seq

    # --- watchdog -----------------------------------------------------------
    def watchdog(self) -> None:
        while True:
            wd = self.config["watchdog"]
            time.sleep(wd["check_every_seconds"])
            try:
                self.reload_config_if_changed()
                with self.engine_lock:
                    events = self.engine.check_silence(dict(self.last_seen), time.monotonic(),
                                                       wd["no_data_timeout_seconds"])
                for ev in events:
                    self.store_alert(ev)
            except Exception:
                log.exception("Watchdog error")

    def reload_config_if_changed(self) -> None:
        mtime = CONFIG_PATH.stat().st_mtime
        if mtime == self.config_mtime:
            return
        self.config_mtime = mtime
        try:
            new = load_config()
        except Exception as exc:
            self.log_event("ERROR", "CONFIG", f"config.toml has an error, keeping old settings: {exc}")
            return
        self.config = new
        with self.engine_lock:
            self.engine.update_rules(new["rules"])
        self.log_event("INFO", "CONFIG", "config.toml changed - rules and thresholds reloaded")
        self.warn_rule_config()

    def warn_rule_config(self) -> None:
        for rule_id in misplaced_clear_levels(self.config["rules"]):
            self.log_event("WARNING", "CONFIG", f"rule '{rule_id}': clear_at is on the wrong side of the "
                                                "threshold - using the threshold to resolve instead")

    def run(self) -> None:
        broker = self.config["broker"]
        threading.Thread(target=self.watchdog, daemon=True).start()
        self.log_event("INFO", "START", "subscriber started")
        self.warn_rule_config()
        self.client.connect_async(broker["host"], broker["port"], keepalive=broker["keepalive"])
        try:
            self.client.loop_forever(retry_first_connection=True)
        except KeyboardInterrupt:
            pass
        finally:
            self.log_event("INFO", "STOP", f"subscriber stopped {self.stats}")
            self.client.disconnect()


if __name__ == "__main__":
    Ingestor(load_config()).run()

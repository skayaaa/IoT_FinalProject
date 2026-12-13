"""Sensor simulator: replays source.db over MQTT as if the devices were live.

One replay step = all readings that share the same measured_at timestamp
(10 minutes of field time). Steps are published every `interval_seconds`.

Reliability behaviour
  * QoS 1 publishes; a step only counts as sent once the broker acknowledged
    every message of it. If the broker goes away the simulator holds its
    position and retries the same step after reconnecting (the subscriber
    discards any resulting duplicates by event_id).
  * The next step to send is stored in data/simulator_state.json, so a
    restarted simulator continues where it stopped (use --reset to restart).
  * A retained "online"/"offline" status plus a Last Will message tell the
    rest of the system whether the simulator is alive.

Control (from the dashboard or any client with the dashboard account):
  publish to iot/farm/control/simulator:  pause | resume | interval=<seconds>

Usage:  python simulator.py [--interval 1.0] [--reset] [--loop]
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from collections import OrderedDict
from datetime import datetime
from zoneinfo import ZoneInfo

import paho.mqtt.client as mqtt

from common import ROOT, connect, db_path, load_config, mqtt_credentials, setup_logging, topics

STATE_FILE = ROOT / "data" / "simulator_state.json"
log = setup_logging("simulator")


def load_steps(config: dict) -> list[tuple[str, list[dict]]]:
    conn = connect(db_path(config, "source"), read_only=True)
    rows = conn.execute(
        "SELECT event_id, device_id, measured_at, metric, value, unit "
        "FROM source_readings ORDER BY measured_at, id"
    ).fetchall()
    conn.close()
    steps: OrderedDict[str, list[dict]] = OrderedDict()
    for r in rows:
        steps.setdefault(r["measured_at"], []).append(dict(r))
    return list(steps.items())


def read_state() -> int:
    try:
        return int(json.loads(STATE_FILE.read_text())["next_step"])
    except (FileNotFoundError, KeyError, ValueError):
        return 0


def write_state(next_step: int) -> None:
    STATE_FILE.parent.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps({"next_step": next_step}))


class Simulator:
    def __init__(self, config: dict, interval: float, loop: bool):
        self.config = config
        self.t = topics(config)
        self.status_topic = f"{self.t['status']}/simulator"
        self.interval = interval
        self.loop = loop
        self.tz = ZoneInfo(config.get("site", {}).get("timezone", "UTC"))  # for log output only
        self.paused = threading.Event()
        self.connected = threading.Event()

        user, password = mqtt_credentials("simulator")
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="farm-simulator")
        self.client.username_pw_set(user, password)
        # Last Will: the broker publishes this if we vanish without disconnecting.
        self.client.will_set(self.status_topic, "offline", qos=1, retain=True)
        self.client.reconnect_delay_set(min_delay=1, max_delay=10)
        self.client.on_connect = self.on_connect
        self.client.on_disconnect = self.on_disconnect
        self.client.on_message = self.on_message

    # --- MQTT callbacks -----------------------------------------------------
    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("Broker refused connection: %s", reason_code)
            return
        log.info("Connected to broker")
        self.connected.set()
        client.publish(self.status_topic, "online", qos=1, retain=True)
        client.subscribe(self.t["control"], qos=1)

    def on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected.clear()
        if reason_code.is_failure:
            log.warning("Lost broker connection (%s) - holding position, will retry", reason_code)
        else:
            log.info("Disconnected from broker")

    def on_message(self, client, userdata, msg):
        if msg.topic != self.t["control"]:
            return
        command =msg.payload.decode("utf-8", errors="replace").strip().lower()
        if command == "pause":
            self.paused.set()
            log.info("Control: paused")
        elif command == "resume":
            self.paused.clear()
            log.info("Control: resumed")
        elif command.startswith("interval="):
            try:
                value = float(command.split("=", 1)[1])
                if not 0.1 <= value <= 60:
                    raise ValueError
                self.interval = value
                log.info("Control: interval set to %.1f s", value)
            except ValueError:
                log.warning("Control: ignored bad interval command %r", command)
        else:
            log.warning("Control: unknown command %r", command)

    # --- main loop ----------------------------------------------------------
    def publish_step(self, step_index: int, rows: list[dict]) -> bool:
        infos = []
        for row in rows:
            payload = {
                "event_id": row["event_id"],
                "device_id": row["device_id"],
                "metric": row["metric"],
                "value": row["value"],          # may be null on purpose (test anomaly)
                "unit": row["unit"],
                "measured_at": row["measured_at"],
                "seq": step_index,
            }
            topic = f"{self.t['data']}/{row['device_id']}/{row['metric']}"
            infos.append(self.client.publish(topic, json.dumps(payload), qos=1))
        for info in infos:
            try:
                info.wait_for_publish(timeout=5)
            except (RuntimeError, ValueError):
                return False
            if not info.is_published():
                return False
        return True

    def run(self, start_step: int) -> None:
        steps = load_steps(self.config)
        if not steps:
            raise SystemExit("source.db is empty - run generate_data.py first")
        broker = self.config["broker"]
        log.info("Loaded %d steps (%d readings). Starting at step %d, interval %.1f s",
                 len(steps), sum(len(r) for _, r in steps), start_step, self.interval)
        self.client.connect_async(broker["host"], broker["port"], keepalive=broker["keepalive"])
        self.client.loop_start()

        i = start_step
        try:
            while True:
                if i >= len(steps):
                    if not self.loop:
                        log.info("Replay finished (%d steps). Use --reset to start again.", len(steps))
                        break
                    log.info("Replay finished - looping back to the start")
                    i = 0
                if self.paused.is_set() or not self.connected.wait(timeout=0.5):
                    time.sleep(0.2)
                    continue
                measured_at, rows = steps[i]
                if self.publish_step(i, rows):
                    local = datetime.fromisoformat(measured_at.replace("Z", "+00:00")).astimezone(self.tz)
                    log.info("Step %d/%d  field time %s  sent %d readings",
                             i + 1, len(steps), local.strftime("%d.%m %H:%M"), len(rows))
                    i += 1
                    write_state(i)
                else:
                    log.warning("Step %d not acknowledged by broker - will resend it", i + 1)
                    continue
                self._sleep(self.interval)
        except KeyboardInterrupt:
            log.info("Stopped by user at step %d", i)
        finally:
            write_state(i)
            if self.connected.is_set():
                self.client.publish(self.status_topic, "offline", qos=1, retain=True).wait_for_publish(2)
            self.client.disconnect()
            self.client.loop_stop()

    def _sleep(self, seconds: float) -> None:
        """Sleep in small slices so Ctrl+C and control commands feel responsive."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            time.sleep(min(0.1, left))


def main() -> None:
    config = load_config()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--interval", type=float, default=config["simulator"]["interval_seconds"],
                        help="seconds between replay steps")
    parser.add_argument("--reset", action="store_true", help="start from the first step")
    parser.add_argument("--loop", action="store_true", default=config["simulator"]["loop"],
                        help="restart from the beginning when the data ends")
    args = parser.parse_args()
    start = 0 if args.reset else read_state()
    Simulator(config, args.interval, args.loop).run(start)


if __name__ == "__main__":
    main()

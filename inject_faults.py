"""Send deliberately bad messages to show that validation works (test scenario 3).

Usage:  python inject_faults.py            (send all fault types)
        python inject_faults.py duplicate  (only one type)

Fault types: malformed, missing_field, wrong_type, wrong_unit, out_of_range,
             unknown_device, topic_mismatch, duplicate
"""
from __future__ import annotations

import json
import sys
import time

import paho.mqtt.client as mqtt

from common import connect, db_path, load_config, mqtt_credentials, topics, utc_now_iso


def good_payload(device="zone-01", metric="soil_moisture", value=30.0, unit="%"):
    return {"event_id": f"fault-{time.time_ns()}", "device_id": device, "metric": metric,
            "value": value, "unit": unit, "measured_at": utc_now_iso(), "seq": -1}


def build_faults(config: dict) -> dict[str, tuple[str, bytes]]:
    data = topics(config)["data"]
    t = f"{data}/zone-01/soil_moisture"
    faults = {
        "malformed": (t, b'{"device_id": "zone-01", "value": 31.2,'),
        "missing_field": (t, json.dumps({k: v for k, v in good_payload().items() if k != "measured_at"}).encode()),
        "wrong_type": (t, json.dumps(good_payload(value="thirty")).encode()),
        "wrong_unit": (t, json.dumps(good_payload(unit="C")).encode()),
        "out_of_range": (t, json.dumps(good_payload(value=-12.0)).encode()),
        "unknown_device": (f"{data}/zone-99/soil_moisture", json.dumps(good_payload(device="zone-99")).encode()),
        "topic_mismatch": (f"{data}/zone-02/soil_moisture", json.dumps(good_payload()).encode()),
    }
    # duplicate: resend the most recently stored real reading exactly as it was
    try:
        conn = connect(db_path(config, "received"), read_only=True)
        row = conn.execute("SELECT * FROM received_readings ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
    except Exception:
        row = None
    if row:
        payload = {k: row[k] for k in ("event_id", "device_id", "metric", "value", "unit", "measured_at")}
        faults["duplicate"] = (row["topic"], json.dumps(payload).encode())
    return faults


def main() -> None:
    config = load_config()
    faults = build_faults(config)
    wanted = sys.argv[1:] or list(faults)
    user, password = mqtt_credentials("simulator")
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="farm-fault-injector")
    client.username_pw_set(user, password)
    client.connect(config["broker"]["host"], config["broker"]["port"])
    client.loop_start()
    for name in wanted:
        if name not in faults:
            print(f"skip {name!r} (unknown, or no stored reading yet for 'duplicate')")
            continue
        topic, payload = faults[name]
        client.publish(topic, payload, qos=1).wait_for_publish(5)
        print(f"sent {name:<15} -> {topic}")
    client.disconnect()
    client.loop_stop()


if __name__ == "__main__":
    main()

"""Validation of incoming MQTT messages (pure functions, unit-tested)."""
from __future__ import annotations

import json
import math
import re
from datetime import datetime

REQUIRED_FIELDS = {
    "event_id": str,
    "device_id": str,
    "metric": str,
    "value": (int, float),
    "unit": str,
    "measured_at": str,
}
MAX_PAYLOAD_BYTES = 1024
EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_\-:.]{1,64}$")


class ValidationError(ValueError):
    """Raised with a human-readable reason when a message is rejected."""


def parse_timestamp(text: str) -> datetime:
    try:
        ts = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValidationError(f"measured_at is not ISO-8601: {text!r}") from exc
    if ts.tzinfo is None:
        raise ValidationError("measured_at must include a timezone (use UTC 'Z')")
    return ts


def validate_message(topic: str, payload: bytes, config: dict, data_prefix: str) -> dict:
    """Return a clean reading dict or raise ValidationError explaining why not."""
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise ValidationError(f"payload too large ({len(payload)} bytes)")
    try:
        msg = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError(f"malformed JSON: {exc}") from exc
    if not isinstance(msg, dict):
        raise ValidationError("payload must be a JSON object")

    for field, expected in REQUIRED_FIELDS.items():
        if field not in msg:
            raise ValidationError(f"missing field '{field}'")
        if msg[field] is None:
            raise ValidationError(f"field '{field}' is null")
        # bool is a subclass of int in Python - reject it explicitly
        if not isinstance(msg[field], expected) or isinstance(msg[field], bool):
            raise ValidationError(f"field '{field}' has wrong type {type(msg[field]).__name__}")

    if not EVENT_ID_RE.match(msg["event_id"]):
        raise ValidationError("event_id has invalid characters or length")

    device, metric = msg["device_id"], msg["metric"]
    devices = config["devices"]
    if device not in devices:
        raise ValidationError(f"unknown device '{device}'")
    if metric not in devices[device]["metrics"]:
        raise ValidationError(f"device '{device}' is not allowed to send '{metric}'")

    expected_topic = f"{data_prefix}/{device}/{metric}"
    if topic != expected_topic:
        raise ValidationError(f"topic '{topic}' does not match payload (expected '{expected_topic}')")

    spec = config["metrics"][metric]
    if msg["unit"] != spec["unit"]:
        raise ValidationError(f"unit '{msg['unit']}' should be '{spec['unit']}' for {metric}")

    value = float(msg["value"])
    if math.isnan(value) or math.isinf(value):
        raise ValidationError("value is NaN or infinite")
    if not spec["min"] <= value <= spec["max"]:
        raise ValidationError(f"value {value} outside physical range [{spec['min']}, {spec['max']}] for {metric}")

    parse_timestamp(msg["measured_at"])

    seq = msg.get("seq")  # optional replay step number, used for gap detection
    if seq is not None and (not isinstance(seq, int) or isinstance(seq, bool)):
        raise ValidationError("field 'seq' must be an integer")

    return {
        "seq": seq,
        "event_id": msg["event_id"],
        "device_id": device,
        "metric": metric,
        "value": value,
        "unit": msg["unit"],
        "measured_at": msg["measured_at"],
    }

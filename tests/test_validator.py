import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common import load_config  # noqa: E402
from validator import ValidationError, validate_message  # noqa: E402

CONFIG = load_config()
PREFIX = "iot/farm/data"
TOPIC = f"{PREFIX}/zone-01/soil_moisture"


def payload(**overrides):
    msg = {"event_id": "evt-000001", "device_id": "zone-01", "metric": "soil_moisture",
           "value": 31.5, "unit": "%", "measured_at": "2026-04-14T10:00:00Z", "seq": 1}
    msg.update(overrides)
    return json.dumps({k: v for k, v in msg.items() if v is not ...}).encode()


def test_valid_message_is_accepted():
    reading = validate_message(TOPIC, payload(), CONFIG, PREFIX)
    assert reading["value"] == 31.5
    assert reading["device_id"] == "zone-01"


def test_integer_value_is_accepted():
    assert validate_message(TOPIC, payload(value=30), CONFIG, PREFIX)["value"] == 30.0


@pytest.mark.parametrize("raw, reason", [
    (b'{"device_id": "zone-01", ', "malformed JSON"),
    (b'[1, 2, 3]', "JSON object"),
    (b'\xff\xfe', "malformed JSON"),
])
def test_malformed_payloads(raw, reason):
    with pytest.raises(ValidationError, match=reason):
        validate_message(TOPIC, raw, CONFIG, PREFIX)


@pytest.mark.parametrize("overrides, reason", [
    ({"measured_at": ...}, "missing field 'measured_at'"),
    ({"value": None}, "is null"),
    ({"value": "31.5"}, "wrong type"),
    ({"value": True}, "wrong type"),
    ({"unit": "C"}, "unit"),
    ({"value": 150.0}, "outside physical range"),
    ({"value": -0.1}, "outside physical range"),
    ({"measured_at": "yesterday"}, "ISO-8601"),
    ({"measured_at": "2026-04-14T10:00:00"}, "timezone"),
    ({"event_id": "bad id with spaces"}, "event_id"),
    ({"metric": "air_temp", "unit": "C"}, "not allowed"),
    ({"seq": "7"}, "seq"),
])
def test_invalid_fields(overrides, reason):
    with pytest.raises(ValidationError, match=reason):
        validate_message(TOPIC, payload(**overrides), CONFIG, PREFIX)


def test_unknown_device():
    with pytest.raises(ValidationError, match="unknown device"):
        validate_message(f"{PREFIX}/zone-99/soil_moisture", payload(device_id="zone-99"), CONFIG, PREFIX)


def test_topic_must_match_payload():
    with pytest.raises(ValidationError, match="does not match"):
        validate_message(f"{PREFIX}/zone-02/soil_moisture", payload(), CONFIG, PREFIX)


def test_oversized_payload():
    with pytest.raises(ValidationError, match="too large"):
        validate_message(TOPIC, b"x" * 5000, CONFIG, PREFIX)

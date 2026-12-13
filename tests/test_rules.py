import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rules import RuleEngine  # noqa: E402

LOW = {"id": "low_soil_moisture", "metric": "soil_moisture", "operator": "<", "threshold": 25.0,
       "clear_at": 27.0, "consecutive": 3, "severity": "warning", "message": "dry"}
HEAT = {"id": "heat_stress", "metric": "air_temp", "operator": ">", "threshold": 32.0,
        "clear_at": 30.0, "consecutive": 1, "severity": "warning", "message": "hot"}


def r(value, device="zone-03", metric="soil_moisture"):
    return {"device_id": device, "metric": metric, "value": value, "measured_at": "2026-04-14T10:00:00Z"}


def feed(engine, values, **kw):
    return [ev for v in values for ev in engine.evaluate(r(v, **kw))]


def test_normal_values_raise_nothing():
    assert feed(RuleEngine([LOW]), [30, 29, 28, 31]) == []


def test_alert_needs_consecutive_breaches():
    engine = RuleEngine([LOW])
    assert feed(engine, [24, 24]) == []          # only 2 in a row
    events = feed(engine, [24])                  # 3rd in a row
    assert [e.action for e in events] == ["raise"]


def test_streak_resets_on_normal_value():
    engine = RuleEngine([LOW])
    assert feed(engine, [24, 24, 26, 24, 24]) == []


def test_alert_raised_only_once_while_active():
    engine = RuleEngine([LOW])
    events = feed(engine, [24, 24, 24, 23, 22, 21])
    assert [e.action for e in events] == ["raise"]


def test_hysteresis_prevents_flapping():
    engine = RuleEngine([LOW])
    feed(engine, [24, 24, 24])
    assert feed(engine, [25.5, 26.9]) == []      # above threshold but below clear_at: still active
    assert [e.action for e in feed(engine, [27.0])] == ["resolve"]


def test_greater_than_rule():
    engine = RuleEngine([HEAT])
    events = feed(engine, [31, 33], metric="air_temp", device="weather-01")
    assert [e.action for e in events] == ["raise"]
    events = feed(engine, [31, 30], metric="air_temp", device="weather-01")
    assert [e.action for e in events] == ["resolve"]


def test_devices_are_tracked_separately():
    engine = RuleEngine([LOW])
    feed(engine, [24, 24], device="zone-01")
    assert feed(engine, [24], device="zone-02") == []


def test_no_data_watchdog():
    engine = RuleEngine([])
    assert engine.check_silence({"zone-02": 100.0}, now=105.0, timeout=10) == []
    raised = engine.check_silence({"zone-02": 100.0}, now=111.0, timeout=10)
    assert [(e.action, e.rule_id) for e in raised] == [("raise", "no_data")]
    assert engine.check_silence({"zone-02": 100.0}, now=120.0, timeout=10) == []   # not repeated
    resolved = engine.check_silence({"zone-02": 119.0}, now=120.0, timeout=10)
    assert [e.action for e in resolved] == ["resolve"]


def test_rule_reload_keeps_active_alerts():
    engine = RuleEngine([LOW])
    feed(engine, [24, 24, 24])
    engine.update_rules([{**LOW, "threshold": 20.0, "clear_at": 22.0}])
    assert [e.action for e in feed(engine, [23])] == ["resolve"]


def test_misplaced_clear_at_does_not_flap():
    # threshold raised to 70 but clear_at left at 27: alert must stay on while moisture is ~30
    rule = {**LOW, "threshold": 70.0, "clear_at": 27.0}
    engine = RuleEngine([rule])
    events = feed(engine, [30, 31, 30, 32, 31, 30, 33, 30])
    assert [e.action for e in events] == ["raise"]
    assert [e.action for e in feed(engine, [70.5])] == ["resolve"]


def test_misplaced_clear_levels_reported():
    from rules import misplaced_clear_levels
    assert misplaced_clear_levels([LOW, HEAT]) == []
    assert misplaced_clear_levels([{**LOW, "threshold": 70.0}, {**HEAT, "clear_at": 35.0}]) == \
        ["low_soil_moisture", "heat_stress"]

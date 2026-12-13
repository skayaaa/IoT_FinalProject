"""Alert rule engine (pure logic, no I/O - unit-tested).

Threshold rules use two safeguards against noisy sensors:
  * consecutive: the threshold must be broken N readings in a row to raise
  * clear_at:    the value must come back past a second level to resolve (hysteresis)
The no-data rule is time based and is checked by a watchdog, not per message.
"""
from __future__ import annotations

import operator
from dataclasses import dataclass, field

OPS = {"<": operator.lt, ">": operator.gt}
NO_DATA_RULE = "no_data"


def clear_level(rule: dict) -> float:
    """Level a reading must return past to resolve the alert.

    clear_at must lie on the 'normal' side of the threshold (above it for '<' rules,
    below it for '>' rules). If it does not - e.g. threshold raised to 70 but clear_at
    left at 27 - the alert would resolve on the very next reading and flap, so the
    threshold itself is used instead.
    """
    threshold = rule["threshold"]
    clear = rule.get("clear_at", threshold)
    if rule["operator"] == "<" and clear < threshold:
        return threshold
    if rule["operator"] == ">" and clear > threshold:
        return threshold
    return clear


def misplaced_clear_levels(rules: list[dict]) -> list[str]:
    """Rule ids whose clear_at is on the wrong side of the threshold (for a config warning)."""
    return [r["id"] for r in rules if clear_level(r) != r.get("clear_at", r["threshold"])]


@dataclass
class AlertEvent:
    action: str          # "raise" or "resolve"
    rule_id: str
    device_id: str
    metric: str | None
    severity: str
    message: str
    value: float | None = None
    threshold: float | None = None
    measured_at: str | None = None


@dataclass
class RuleEngine:
    rules: list[dict]
    active: set[tuple[str, str]] = field(default_factory=set)     # (rule_id, device_id)
    _streak: dict[tuple[str, str], int] = field(default_factory=dict)

    def update_rules(self, rules: list[dict]) -> None:
        """Hot-reload thresholds; keep which alerts are currently active."""
        self.rules = rules
        self._streak.clear()

    def evaluate(self, reading: dict) -> list[AlertEvent]:
        events = []
        for rule in self.rules:
            if rule["metric"] != reading["metric"]:
                continue
            key = (rule["id"], reading["device_id"])
            breach = OPS[rule["operator"]](reading["value"], rule["threshold"])
            if key in self.active:
                # resolve only once the value is clearly back to normal
                back_to_normal = not OPS[rule["operator"]](reading["value"], clear_level(rule))
                if back_to_normal:
                    self.active.discard(key)
                    self._streak[key] = 0
                    events.append(self._event("resolve", rule, reading))
                continue
            self._streak[key] = self._streak.get(key, 0) + 1 if breach else 0
            if self._streak[key] >= rule.get("consecutive", 1):
                self.active.add(key)
                events.append(self._event("raise", rule, reading))
        return events

    def check_silence(self, last_seen: dict[str, float], now: float, timeout: float) -> list[AlertEvent]:
        """Raise no-data alerts for devices silent longer than `timeout` seconds."""
        events = []
        for device, seen in last_seen.items():
            key = (NO_DATA_RULE, device)
            silent = now - seen > timeout
            if silent and key not in self.active:
                self.active.add(key)
                events.append(AlertEvent("raise", NO_DATA_RULE, device, None, "critical",
                                         f"No reading received for more than {timeout:.0f} s",
                                         value=round(now - seen, 1), threshold=timeout))
            elif not silent and key in self.active:
                self.active.discard(key)
                events.append(AlertEvent("resolve", NO_DATA_RULE, device, None, "critical",
                                         "Device is reporting again"))
        return events

    @staticmethod
    def _event(action: str, rule: dict, reading: dict) -> AlertEvent:
        return AlertEvent(action, rule["id"], reading["device_id"], reading["metric"], rule["severity"],
                          rule["message"], reading["value"], rule["threshold"], reading.get("measured_at"))

"""Generate a reproducible synthetic field dataset and load it into source.db.

Scenario: two spring days (10-minute resolution) on a farm with three soil
zones and one weather mast. Day 1 has a cold night (frost alert), day 2 has a
hot afternoon (heat-stress alert). Sandy zone-03 dries out fastest and is
irrigated late (low-moisture alert). A few anomalies are injected on purpose
so the validation and reliability features can be demonstrated.

Usage:  python generate_data.py            (overwrites data/source.db)
        python generate_data.py --csv      (also writes data/source_readings.csv)
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from common import connect, db_path, init_schema, load_config

SEED = 42
# The farm's day/night cycle is built in local time (config [site] timezone);
# timestamps are stored in UTC.
SITE_TZ = ZoneInfo(load_config().get("site", {}).get("timezone", "UTC"))
START = datetime(2026, 4, 14, 0, 0, tzinfo=SITE_TZ)  # local midnight
STEP = timedelta(minutes=10)
DAYS = 2
STEPS = DAYS * 24 * 6  # 288

# Per-zone soil behaviour: starting moisture, drying rate (%/h at 25 C, daylight),
# irrigation events (step index, % added) and a fixed soil-temperature offset.
ZONES = {
    "zone-01": {"start": 34.0, "k": 0.45, "irrigation": [(6 * 6, 6.0), (30 * 6, 8.0)], "t_off": 0.0},
    "zone-02": {"start": 31.0, "k": 0.50, "irrigation": [(42 * 6, 9.0)], "t_off": -0.6},
    "zone-03": {"start": 31.0, "k": 1.20, "irrigation": [(34 * 6, 18.0)], "t_off": 0.8},
}


def utc_iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def air_temperature(rng: np.random.Generator) -> np.ndarray:
    hours = np.arange(STEPS) / 6.0
    frac = hours / (DAYS * 24)
    mean = 8.0 + 16.0 * frac          # warming trend over the two days
    amp = 8.0 + 5.0 * frac            # bigger day/night swing on day 2
    daily = np.sin(2 * np.pi * (hours - 9) / 24)  # minimum ~03:00, maximum ~15:00 local time
    return mean + amp * daily + rng.normal(0, 0.3, STEPS)


def build_dataset() -> pd.DataFrame:
    rng = np.random.default_rng(SEED)
    times = [START + i * STEP for i in range(STEPS)]
    hour_of_day = np.array([t.hour + t.minute / 60 for t in times])  # local wall-clock hour
    daylight = np.where((hour_of_day >= 7) & (hour_of_day < 19), 1.0, 0.2)

    air_t = air_temperature(rng)
    humidity = np.clip(88 - 1.7 * (air_t - 8) + rng.normal(0, 2.0, STEPS), 15, 98)

    rows: list[dict] = []

    def add(device, i, metric, value, unit, note=None):
        rows.append({
            "device_id": device,
            "measured_at": utc_iso(times[i]),
            "metric": metric,
            "value": None if value is None else round(float(value), 1),
            "unit": unit,
            "note": note,
        })

    for i in range(STEPS):
        add("weather-01", i, "air_temp", air_t[i], "C")
        add("weather-01", i, "air_humidity", humidity[i], "%")

    for zone, p in ZONES.items():
        moisture = p["start"]
        soil_t = 9.0
        irrigation = {step: amount for step, amount in p["irrigation"]}
        pending_water = 0.0
        for i in range(STEPS):
            # evaporation: faster when warm and during daylight
            loss = p["k"] * max(0.0, air_t[i] - 5) / 20 * daylight[i] / 6
            if i in irrigation:
                pending_water += irrigation[i]
            infiltration = min(pending_water, 4.0)  # water soaks in over a few steps
            pending_water -= infiltration
            moisture = min(48.0, moisture - loss + infiltration)
            soil_t += 0.06 * (air_t[i] - soil_t)  # soil lags and damps air temperature
            add(zone, i, "soil_moisture", moisture + rng.normal(0, 0.25), "%")
            add(zone, i, "soil_temp", soil_t + p["t_off"] + rng.normal(0, 0.1), "C")

    df = pd.DataFrame(rows)
    df = inject_anomalies(df)
    df = df.sort_values(["measured_at", "device_id", "metric"], kind="stable").reset_index(drop=True)
    df.insert(0, "event_id", [f"evt-{i + 1:06d}" for i in range(len(df))])
    return df


def inject_anomalies(df: pd.DataFrame) -> pd.DataFrame:
    def at(step):
        return utc_iso(START + step * STEP)

    # 1) sensor glitch: impossible moisture value -> must be rejected (out of range)
    m = (df.device_id == "zone-01") & (df.metric == "soil_moisture") & (df.measured_at == at(100))
    df.loc[m, ["value", "note"]] = [150.0, "injected: out-of-range value"]

    # 2) missing value: sensor answered with nothing -> must be rejected (null value)
    m = (df.device_id == "zone-02") & (df.metric == "soil_temp") & (df.measured_at == at(60))
    df.loc[m, ["value", "note"]] = [None, "injected: missing value"]

    # 3) communication gap: zone-02 silent for 8 steps -> no-data alert
    gap = [at(s) for s in range(170, 178)]
    df = df[~((df.device_id == "zone-02") & df.measured_at.isin(gap))]

    # 4) duplicate measurement: same reading sent twice -> must be ignored once
    dup = df[(df.device_id == "zone-03") & (df.metric == "soil_moisture") & (df.measured_at == at(120))].copy()
    dup["note"] = "injected: duplicate measurement"
    return pd.concat([df, dup], ignore_index=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--csv", action="store_true", help="also export data/source_readings.csv")
    args = parser.parse_args()

    config = load_config()
    path = db_path(config, "source")
    if path.exists():
        path.unlink()
    conn = connect(path)
    init_schema(conn, "source_schema.sql")

    conn.executemany(
        "INSERT INTO devices (device_id, device_type, location) VALUES (?, ?, ?)",
        [(d, c["type"], c["location"]) for d, c in config["devices"].items()],
    )
    df = build_dataset()
    conn.executemany(
        "INSERT INTO source_readings (event_id, device_id, measured_at, metric, value, unit, note) "
        "VALUES (:event_id, :device_id, :measured_at, :metric, :value, :unit, :note)",
        df.astype(object).where(df.notna(), None).to_dict("records"),
    )
    conn.commit()

    if args.csv:
        df.to_csv(path.with_name("source_readings.csv"), index=False)

    steps = df.measured_at.nunique()
    print(f"Wrote {len(df)} readings ({steps} time steps, {df.device_id.nunique()} devices) to {path}")
    print("Injected anomalies:")
    for _, r in df[df.note.notna()].iterrows():
        print(f"  {r.event_id}  {r.device_id:<10} {r.metric:<14} {r.measured_at}  {r.note}")
    summary = df[df.metric.isin(["soil_moisture", "air_temp"])].groupby(["device_id", "metric"]).value.agg(["min", "max"])
    print(summary.round(1).to_string())


if __name__ == "__main__":
    main()

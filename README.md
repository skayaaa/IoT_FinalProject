# Smart Farm Monitor - Local IoT System with Simulated Sensor Streams

Fundamentals of IoT - Semester Group Project  
Team: `<team id>` - Members: `<name 1>`, `<name 2>`, `<name 3>`, `<name 4>`

## 1. Use case

A small farm has **three soil zones** with different soil types and **one weather mast**.
The farmer wants to know, live, **which zone needs irrigation** and to be warned about
**frost**, **heat stress** and **sensors that stop reporting**.

| Device | Type | Location | Metrics (unit) |
|---|---|---|---|
| `zone-01` | soil probe | Field A - loam | `soil_moisture` (%), `soil_temp` (C) |
| `zone-02` | soil probe | Field B - clay | `soil_moisture` (%), `soil_temp` (C) |
| `zone-03` | soil probe | Field C - sandy | `soil_moisture` (%), `soil_temp` (C) |
| `weather-01` | weather mast | mast | `air_temp` (C), `air_humidity` (%) |

Field data resolution is **10 minutes**; the replay sends one 10-minute step every
`interval_seconds` (default 2 s), so two days of field time play in about 10 minutes.

**Users:** farmer / farm manager (dashboard), maintenance staff (sensor offline alerts).

## 2. Architecture

```mermaid
flowchart LR
    A[(source.db<br/>source_readings)] -->|SELECT ordered by time| B[simulator.py<br/>sensor simulator]
    B -->|MQTT publish QoS 1<br/>iot/farm/data/device/metric| C{{Mosquitto broker<br/>localhost, auth + ACL}}
    D[inject_faults.py<br/>test faults] -.-> C
    C -->|subscribe QoS 1<br/>persistent session| E[subscriber.py<br/>validator + rule engine + watchdog]
    E -->|valid readings| F[(received.db<br/>received_readings)]
    E -->|invalid / duplicate| F2[(rejected_messages)]
    E -->|raise / resolve| F3[(alerts)]
    E --> F4[(event_log + logs/*.log)]
    F --> G[dashboard.py<br/>Streamlit + Plotly]
    F2 --> G
    F3 --> G
    G -->|pause / resume / interval<br/>iot/farm/control/simulator| C
```

| Component | File | Role |
|---|---|---|
| Data generator | `generate_data.py` | Builds the reproducible synthetic dataset and loads `data/source.db` |
| Simulator | `simulator.py` | Reads `source_readings` in timestamp order and publishes them as MQTT messages |
| Broker | `mosquitto/` | Local Eclipse Mosquitto, bound to 127.0.0.1, password + ACL protected |
| Subscriber | `subscriber.py` | Independent consumer: validates, de-duplicates, stores, evaluates alert rules |
| Validator | `validator.py` | Pure validation logic (unit-tested) |
| Rule engine | `rules.py` | Threshold rules with consecutive count + hysteresis, no-data watchdog |
| Dashboard | `dashboard.py` | Reads only `received.db`; live values, device status, charts, alerts |
| Fault injector | `inject_faults.py` | Sends malformed / invalid / duplicate messages for testing |

The **source** (`data/source.db`) and the **received** data (`data/received.db`) are separate
databases, so the input and the ingested stream are always distinguishable.

## 3. Data

The dataset is **synthetic and fully reproducible** (`generate_data.py`, fixed random seed 42).
No real or personal data is used. It models two spring days (14-15 April 2026, 288 steps x 8 readings) on a farm in Turkey.

**Time handling:** the day/night cycle is built in the farm's local time (`[site] timezone =
"Europe/Istanbul"` in `config.toml`). Every timestamp is **stored in UTC** (ISO-8601 with `Z`) in
both databases and in MQTT messages - the usual IoT practice, independent of daylight-saving or
server location - and the **dashboard converts all times to Turkey time** for display.
Log files use the computer's local clock.

* Air temperature follows a day/night sine cycle with a warming trend: night 1 drops below 2 C
  (frost), the afternoon of day 2 rises above 32 C (heat stress). Humidity moves opposite to temperature.
* Soil moisture falls through evaporation (faster when warm and in daylight) and rises after
  irrigation events. The sandy `zone-03` dries 2-3x faster than the others and is irrigated late,
  so it falls below 25 %.
* Soil temperature follows air temperature with a lag.

Deliberately injected anomalies (column `note` in `source_readings`):

| Anomaly | Where (Turkey time) | Expected system behaviour |
|---|---|---|
| Out-of-range value (150 %) | `zone-01` soil_moisture, 14 Apr 16:40 | rejected - "outside physical range" |
| Missing value (null) | `zone-02` soil_temp, 14 Apr 10:00 | rejected - "field 'value' is null" |
| Duplicate measurement | `zone-03` soil_moisture, 14 Apr 20:00 | second copy ignored - "duplicate" |
| 80-minute silence | `zone-02`, 15 Apr 04:20-05:30 | `no_data` alert raised, resolved when data returns |

`python generate_data.py --csv` also exports `data/source_readings.csv` for inspection.

## 4. Message format

Topic: `iot/farm/data/<device_id>/<metric>`, QoS 1, JSON payload:

```json
{
  "event_id": "evt-000123",
  "device_id": "zone-03",
  "metric": "soil_moisture",
  "value": 24.6,
  "unit": "%",
  "measured_at": "2026-04-14T19:30:00Z",
  "seq": 117
}
```

Other topics: `iot/farm/status/simulator` (retained `online`/`offline`, also the Last Will),
`iot/farm/control/simulator` (`pause`, `resume`, `interval=<seconds>`).

## 5. Database schema

Full DDL: [`db/source_schema.sql`](db/source_schema.sql), [`db/received_schema.sql`](db/received_schema.sql).

* `source.db`: `devices`, `source_readings(id, event_id, device_id, measured_at, metric, value, unit, note)`
* `received.db`:
  * `received_readings(id, event_id UNIQUE, device_id, metric, value, unit, measured_at, received_at, topic, UNIQUE(device_id, metric, measured_at))`
  * `rejected_messages(id, received_at, topic, payload, reason)`
  * `alerts(id, rule_id, device_id, metric, severity, message, trigger_value, threshold, measured_at, status, raised_at, resolved_at)`
  * `event_log(id, ts, level, component, event, detail)`

## 6. Installation (Windows)

0. Extract the ZIP to a normal folder (e.g. Desktop) first - do not run anything from inside the ZIP.
1. Install **Python 3.11+** (tick "Add python.exe to PATH") and **Eclipse Mosquitto**
   (https://mosquitto.org/download/, default path `C:\Program Files\mosquitto`).
   The installer starts a Mosquitto Windows service that occupies port 1883 with its default
   configuration. Stop it and keep it from starting again after a reboot
   (PowerShell **as administrator**):
   ```powershell
   Stop-Service mosquitto
   Set-Service mosquitto -StartupType Manual
   ```
2. In the project folder (`.env.example` lists the three broker accounts; set any passwords you like,
   each team member uses their own `.env`):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   copy .env.example .env        # then edit the passwords in .env
   powershell -ExecutionPolicy Bypass -File scripts\setup_broker.ps1
   python generate_data.py
   ```

`python generate_data.py` is optional: the ZIP already contains `data/source.db`, and the script
rebuilds exactly the same data (seed 42). Check the installation with `python -m pytest`
(31 tests should pass).

If `Activate.ps1` fails with "running scripts is disabled on this system", run once
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` and open a new terminal.
Every new terminal needs `.\.venv\Scripts\Activate.ps1` again before `python ...` commands.

On macOS/Linux the steps are the same; create the password file with
`mosquitto_passwd -b -c mosquitto/passwords.txt <user> <password>` for the three accounts in `.env`.

## 7. Startup order (four terminals, project folder, venv active)

The simulator alone is not enough: it only publishes to the broker. All four components are
needed, in this order. In every new terminal, first run `.\.venv\Scripts\Activate.ps1`.

| # | Terminal | Command | What it does |
|---|---|---|---|
| 1 | Broker | `powershell -ExecutionPolicy Bypass -File scripts\start_broker.ps1` | Starts Mosquitto; without it nothing can connect |
| 2 | Subscriber | `python subscriber.py` | Receives, validates and stores messages in `received.db`, raises alerts |
| 3 | Dashboard | `streamlit run dashboard.py` (opens http://localhost:8501) | Shows `received.db` live |
| 4 | Simulator | `python simulator.py --reset` | Starts publishing the dataset |

**Why this order:**

* **Broker first** - otherwise the subscriber and the simulator only keep retrying to connect.
* **Subscriber before simulator** - on a fresh setup the broker does not know the subscriber yet,
  so messages sent before its first connection are not queued for it and are lost. After the
  subscriber has connected once, the broker queues messages for it (persistent session).
* **Dashboard** can be opened at any time; it only reads `received.db`.

**Only viewing a finished run:** broker, subscriber and simulator are not needed -
`streamlit run dashboard.py` alone shows all charts and alerts already stored in `received.db`.

**Fresh demo / replay the scenario again** (run this *before* the four terminals whenever
`received.db` already holds a previous run):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\reset_demo.ps1
```

This stops the simulator and the subscriber, deletes the ingested data (`data/received.db*`), the
simulator position and the logs, and keeps the dataset, the broker and the dashboard. Then start
`python subscriber.py` and `python simulator.py --reset` again. Add `-Regenerate` to also rebuild
`source.db` after changing `generate_data.py`.

Restarting only the simulator with `--reset` while `received.db` still holds the previous run makes
every message a duplicate (devices look offline; the dashboard shows a warning) - always reset first.

## 8. Alert rules (configurable in `config.toml`)

| Rule | Condition | Raise after | Resolve when |
|---|---|---|---|
| `low_soil_moisture` | soil_moisture < 25 % | 3 readings in a row | >= 27 % |
| `frost_risk` | air_temp < 2 C | 2 readings in a row | >= 3 C |
| `heat_stress` | air_temp > 32 C | 2 readings in a row | <= 30 C |
| `no_data` | no valid reading from a device for 10 s (real time) | watchdog, every 2 s | next reading arrives |

`consecutive` filters out single noisy readings; `clear_at` (hysteresis) stops an alert from
flapping on and off around the threshold. The subscriber re-reads `config.toml` when it changes,
so thresholds can be changed during the demo without restarting.

## 9. Reliability - disconnection and reconnection

| Situation | Behaviour |
|---|---|
| Malformed / invalid message | Never stored as a reading; saved in `rejected_messages` with the reason and logged. The subscriber keeps running. |
| Duplicate message | `INSERT OR IGNORE` on two unique keys: `event_id` (same message delivered twice by QoS 1) and `(device_id, metric, measured_at)` (device resent the same measurement). Logged as duplicate. |
| Missing measurements | Watchdog raises a `no_data` alert per device; the device card turns red; the chart shows a gap. Each message carries the replay step `seq`; when a stream jumps (e.g. 41 -> 45) the subscriber logs a `GAP` event naming how many steps are missing. |
| **Subscriber stopped** | Its session is persistent (`client_id=farm-ingestor`, `clean_session=False`, QoS 1), so the broker queues every message. When the subscriber restarts it receives the backlog and nothing is lost. Open alerts are reloaded from the database so they are not raised twice. |
| **Broker stopped** | Simulator: the current step is not acknowledged, so it is held and resent after reconnecting (duplicates are filtered by the subscriber). Subscriber: reconnects automatically with back-off (1-15 s). Broker persistence keeps queued messages across a restart. |
| **Simulator stopped** | The broker publishes its Last Will `offline`; the subscriber logs it; `no_data` alerts fire for all devices. Restarting continues from `data/simulator_state.json`. |

## 10. Security and traceability

* Broker listens on `127.0.0.1` only; anonymous access disabled.
* Three accounts with least-privilege ACLs (`mosquitto/acl.txt`): the simulator can only publish data,
  the subscriber can only read, the dashboard can only send control commands.
* Credentials live in `.env` (git-ignored, not in the ZIP); the broker stores only hashed passwords.
* Every message is validated: JSON structure, required fields and types, allowed device/metric,
  topic-payload consistency, unit, physical range, timestamp format, size limit (also enforced by the broker).
* Logs: `logs/simulator.log`, `logs/subscriber.log` (rotating) and the `event_log` table
  (connects, disconnects, rejected messages, duplicates, alerts, config reloads).

## 11. Tests

```powershell
python -m pytest -v
```

* `tests/test_validator.py` - accepted and rejected messages (malformed JSON, missing/null fields, wrong type, unit, range, timestamp, device, topic, size).
* `tests/test_rules.py` - consecutive count, hysteresis, per-device state, no-data watchdog, rule reload.

Live test scenarios (for the demo and the report):

| # | Scenario | Steps | Expected evidence |
|---|---|---|---|
| 1 | Normal stream | start all components | readings count rises, charts move, all devices online |
| 2 | Threshold alert | let the replay reach the night of 14 Apr / evening for zone-03 | `frost_risk` and `low_soil_moisture` appear as active alerts, later resolved |
| 3a | Invalid messages | `python inject_faults.py` | 7 rejections + 1 duplicate in "Rejected messages", subscriber keeps running |
| 3b | Consumer interruption | stop `subscriber.py` for ~15 s, start it again | log shows "resumed persistent session"; no gap in `received_readings` |
| 3c | Device silence | built into data (zone-02, 15 Apr 04:20) | `no_data` alert for zone-02, card turns red, then resolves |
| 3d | Broker restart | stop Mosquitto (Ctrl+C in the broker terminal) for ~15 s while data flows, start it again | simulator logs "holding position, will retry" then "Connected"; subscriber logs DISCONNECTED then "resumed persistent session"; replay still ends with 2,286 stored + 3 rejected and no extra GAP lines |

The four `GAP` lines in `logs/subscriber.log` of a normal run are expected: they come from the
injected null value, the 150 % value and the 80-minute zone-02 silence.

**Viewing the databases in VS Code:** install the extension *SQLite Viewer* (Florian Klampfer) to
open `data/received.db` / `data/source.db` as tables with a click, or *SQLite* (alexcvzz) to run
the prepared queries in `db/demo_queries.sql` (right-click -> "Run Query"). Both only read the
files, so they are safe while the system runs.

## 12. Limitations of the simulation

* Replayed data do not reproduce real hardware effects: sensor drift, calibration error, battery
  levels, soil heterogeneity or the physics of water movement.
* The network is a local broker on one machine: no radio loss, latency or jitter as in LoRaWAN/Wi-Fi fields.
* The replay clock compresses time (10 min -> 2 s), so the `no_data` timeout is in real seconds, not field minutes.
* Irrigation advice is a simple estimate (deficit x root depth) and is not fed back to the simulated
  soil, because the replayed data are fixed in advance.

## 13. Troubleshooting

| Problem | Fix |
|---|---|
| `Only one usage of each socket address` when starting Mosquitto | the Mosquitto service is already running: `Stop-Service mosquitto` and `Set-Service mosquitto -StartupType Manual` (admin) |
| `running scripts is disabled on this system` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then a new terminal |
| `No module named paho` / `streamlit` not found | the venv is not active in this terminal: `.\.venv\Scripts\Activate.ps1` |
| Devices all offline, nothing new stored | the simulator was restarted with `--reset` on an old `received.db` (all duplicates): run `scripts\reset_demo.ps1` first |
| Subscriber log says `Not authorized` | re-run `scripts\setup_broker.ps1` after editing `.env`, restart the broker |
| Dashboard says "No data received yet" | check the start order; is the subscriber connected? |
| Simulator immediately says "Replay finished" | it resumed from the saved position - use `python simulator.py --reset` |
| `database is locked` | should not happen (WAL mode); close SQLite Browser if it has the file open for writing |

## 14. Team and task distribution

| Member | Responsibility |
|---|---|
| `<name 1>` | Dataset generation, source database |
| `<name 2>` | Simulator, Mosquitto configuration and security |
| `<name 3>` | Subscriber, validation, alert rules, tests |
| `<name 4>` | Dashboard, documentation, presentation |

## 15. Credits and AI disclosure

Libraries: Eclipse Mosquitto (EPL/EDL), paho-mqtt (EPL/EDL), Streamlit (Apache 2.0),
Plotly (MIT), pandas (BSD), NumPy (BSD), pytest (MIT).

AI assistance: `<describe which parts were drafted with an AI assistant and how the team reviewed and tested them>`.

"""Live dashboard. Reads ONLY the ingested data (received.db), never the source.

Usage:  streamlit run dashboard.py
"""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from common import connect, db_path, load_config, mqtt_credentials, topics

st.set_page_config(page_title="Smart Farm Monitor", page_icon="🌱", layout="wide")

ZONE_COLORS = {"zone-01": "#2a9d8f", "zone-02": "#e9c46a", "zone-03": "#e76f51"}
SEVERITY_ICON = {"critical": "🔴", "warning": "🟠"}


# ---------------------------------------------------------------------------
# data access
# ---------------------------------------------------------------------------
def query(sql: str, params: tuple = ()) -> pd.DataFrame:
    path = db_path(load_config(), "received")
    if not path.exists():
        return pd.DataFrame()
    conn = connect(path, read_only=True)
    try:
        return pd.read_sql_query(sql, conn, params=params)
    except Exception:
        return pd.DataFrame()   # table not created yet
    finally:
        conn.close()


def send_control(command: str) -> str | None:
    """Publish a control command to the simulator; return an error text or None."""
    import paho.mqtt.publish as publish
    cfg = load_config()
    try:
        user, password = mqtt_credentials("dashboard")
        publish.single(topics(cfg)["control"], command, qos=1, hostname=cfg["broker"]["host"],
                       port=cfg["broker"]["port"], auth={"username": user, "password": password},
                       client_id="farm-dashboard-control")
        return None
    except BaseException as exc:  # SystemExit from missing credentials included
        return str(exc)


def site_tz(cfg: dict) -> str:
    return cfg.get("site", {}).get("timezone", "UTC")


def to_local(series: pd.Series, tz: str) -> pd.Series:
    """UTC ISO strings from the database -> naive local wall-clock times for display."""
    return pd.to_datetime(series, utc=True, format="ISO8601").dt.tz_convert(tz).dt.tz_localize(None)


def local_text(series: pd.Series, tz: str) -> pd.Series:
    """Same as to_local, formatted as text; empty values stay empty."""
    return to_local(series, tz).dt.strftime("%d.%m.%Y %H:%M:%S").fillna("")


def rule(cfg: dict, rule_id: str) -> dict | None:
    return next((r for r in cfg["rules"] if r["id"] == rule_id), None)


# ---------------------------------------------------------------------------
# sidebar: simulator control and configuration overview
# ---------------------------------------------------------------------------
cfg = load_config()
with st.sidebar:
    st.header("Simulator control")
    c1, c2 = st.columns(2)
    if c1.button("⏸ Pause", use_container_width=True):
        err = send_control("pause")
        st.toast(err or "Pause sent")
    if c2.button("▶ Resume", use_container_width=True):
        err = send_control("resume")
        st.toast(err or "Resume sent")
    interval = st.slider("Replay interval (s per 10-min step)", 0.5, 10.0,
                         float(cfg["simulator"]["interval_seconds"]), 0.5)
    if st.button("Apply interval", use_container_width=True):
        err = send_control(f"interval={interval}")
        st.toast(err or f"Interval set to {interval} s")

    st.divider()
    hours = st.slider("Chart window (hours of field time)", 6, 48, 48, 6)

    st.divider()
    st.subheader("Alert rules")
    st.caption("Edit config.toml - the subscriber reloads it automatically.")
    for r in cfg["rules"]:
        st.markdown(f"**{r['id']}**: {r['metric']} {r['operator']} {r['threshold']} "
                    f"({r['consecutive']}× in a row, clears at {r['clear_at']})")
    st.markdown(f"**no_data**: silent > {cfg['watchdog']['no_data_timeout_seconds']} s")

st.title("🌱 Smart Farm Monitor")
st.caption("Soil moisture, soil temperature and weather from simulated field sensors - "
           f"live over MQTT, refreshed every 2 seconds. All times are local time ({site_tz(cfg)}).")


# ---------------------------------------------------------------------------
# live part (re-runs every 2 s)
# ---------------------------------------------------------------------------
@st.fragment(run_every="2s")
def live_view() -> None:
    cfg = load_config()
    readings = query("SELECT device_id, metric, value, unit, measured_at, received_at FROM received_readings")
    if readings.empty:
        st.info("No data received yet. Start the broker, the subscriber and then the simulator.")
        return
    tz = site_tz(cfg)
    readings["measured_at"] = to_local(readings["measured_at"], tz)          # field time, local
    readings["received_at"] = pd.to_datetime(readings["received_at"], utc=True)  # UTC, for online checks
    alerts = query("SELECT * FROM alerts ORDER BY id DESC")
    rejected = query("SELECT received_at, topic, reason, payload FROM rejected_messages ORDER BY id DESC LIMIT 50")
    events = query("SELECT ts, level, event, detail FROM event_log ORDER BY id DESC LIMIT 50")

    now = datetime.now(timezone.utc)
    timeout = cfg["watchdog"]["no_data_timeout_seconds"]
    last_rx = readings.groupby("device_id")["received_at"].max()
    online = {d: (now - last_rx[d]).total_seconds() <= timeout for d in last_rx.index}
    active = alerts[alerts["status"] == "active"] if not alerts.empty else alerts
    n_dupes = int((rejected["reason"].str.startswith("duplicate")).sum()) if not rejected.empty else 0
    n_rej_total = len(query("SELECT id FROM rejected_messages"))

    # Simulator restarted with --reset while received.db still holds the old run:
    # every message is a duplicate, nothing new is stored, devices look offline.
    recent_dupes = (pd.to_datetime(rejected["received_at"], utc=True) > now - pd.Timedelta(seconds=timeout)) \
        & rejected["reason"].str.startswith("duplicate") if not rejected.empty else pd.Series(dtype=bool)
    if recent_dupes.sum() >= 8 and (now - readings["received_at"].max()).total_seconds() > timeout:
        st.warning("The simulator is replaying data that is already stored, so every message is ignored as a "
                   "duplicate and devices look offline. For a fresh run: stop the subscriber, delete "
                   "data\\received.db*, start the subscriber, then `python simulator.py --reset`.")

    # --- KPIs -------------------------------------------------------------
    k = st.columns(5)
    k[0].metric("Readings stored", f"{len(readings):,}")
    k[1].metric("Rejected / duplicates", n_rej_total, help=f"{n_dupes} duplicates among the last 50")
    k[2].metric("Active alerts", len(active))
    k[3].metric("Devices online", f"{sum(online.values())} / {len(cfg['devices'])}")
    k[4].metric("Field time", readings["measured_at"].max().strftime("%d/%m %H:%M"),
                help="Timestamp of the newest replayed measurement")

    # --- device cards -----------------------------------------------------
    latest = (readings.sort_values("measured_at").groupby(["device_id", "metric"]).tail(1)
              .set_index(["device_id", "metric"]))
    cards = st.columns(len(cfg["devices"]))
    for col, (dev, spec) in zip(cards, cfg["devices"].items()):
        with col.container(border=True):
            if dev not in online:
                badge = "⚪ waiting"
            elif online[dev]:
                badge = "🟢 online"
            else:
                badge = "🔴 offline"
            st.markdown(f"**{dev}** · {badge}  \n<small>{spec['location']}</small>", unsafe_allow_html=True)
            for metric in spec["metrics"]:
                if (dev, metric) in latest.index:
                    row = latest.loc[(dev, metric)]
                    st.markdown(f"{metric.replace('_', ' ')}: **{row['value']:.1f} {row['unit']}**")
            dev_alerts = active[active["device_id"] == dev] if not active.empty else active
            for _, a in dev_alerts.iterrows():
                st.markdown(f"{SEVERITY_ICON.get(a['severity'], '⚠️')} {a['rule_id']}")

    window = readings[readings["measured_at"] >= readings["measured_at"].max() - pd.Timedelta(hours=hours)]

    # --- chart 1: soil moisture --------------------------------------------
    left, right = st.columns([3, 2])
    with left:
        st.subheader("Soil moisture by zone")
        low = rule(cfg, "low_soil_moisture")
        target = cfg["irrigation"]["target_moisture"]
        fig = go.Figure()
        sm = window[window["metric"] == "soil_moisture"]
        for dev, g in sm.groupby("device_id"):
            fig.add_scatter(x=g["measured_at"], y=g["value"], mode="lines", name=dev,
                            line=dict(color=ZONE_COLORS.get(dev), width=2))
        if low:
            fig.add_hrect(y0=0, y1=low["threshold"], fillcolor="red", opacity=0.07, line_width=0)
            fig.add_hline(y=low["threshold"], line_dash="dot", line_color="#d62828",
                          annotation_text=f"alert < {low['threshold']}%", annotation_position="bottom left")
        fig.add_hline(y=target, line_dash="dash", line_color="#2a9d8f",
                      annotation_text=f"target {target}%", annotation_position="top left")
        fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), yaxis_title="%",
                          yaxis_range=[10, 50], legend=dict(orientation="h", y=1.08))
        st.plotly_chart(fig, use_container_width=True, key="moisture")

    # --- chart 2: irrigation recommendation ---------------------------------
    with right:
        st.subheader("Irrigation advice (now)")
        depth = cfg["irrigation"]["root_zone_depth_mm"]
        zones = [d for d, s in cfg["devices"].items() if s["type"] == "soil"]
        current = [latest.loc[(z, "soil_moisture"), "value"] if (z, "soil_moisture") in latest.index else None
                   for z in zones]
        need_mm = [max(0.0, (target - c) / 100 * depth) if c is not None else 0 for c in current]
        fig = go.Figure(go.Bar(
            x=zones, y=[c or 0 for c in current],
            marker_color=[ZONE_COLORS.get(z) for z in zones],
            text=[f"{c:.1f}%<br>{'+%.0f mm' % n if n > 0.5 else 'OK'}" if c is not None else "-"
                  for c, n in zip(current, need_mm)],
            textposition="inside", insidetextanchor="end", textfont=dict(color="white")))
        fig.add_hline(y=target, line_dash="dash", line_color="#2a9d8f")
        if low:
            fig.add_hline(y=low["threshold"], line_dash="dot", line_color="#d62828")
        fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), yaxis_title="current moisture %",
                          yaxis_range=[0, 55], showlegend=False)
        st.plotly_chart(fig, use_container_width=True, key="irrigation")
        st.caption(f"Water needed = (target − current) × root depth {depth} mm. A simple estimate.")

    # --- chart 3: weather --------------------------------------------------
    left, right = st.columns([3, 2])
    with left:
        st.subheader("Weather mast")
        w = window[window["device_id"] == "weather-01"]
        fig = make_subplots(specs=[[{"secondary_y": True}]])
        t = w[w["metric"] == "air_temp"]
        h = w[w["metric"] == "air_humidity"]
        fig.add_scatter(x=t["measured_at"], y=t["value"], name="air temp (C)", line=dict(color="#e63946"))
        fig.add_scatter(x=h["measured_at"], y=h["value"], name="humidity (%)",
                        line=dict(color="#457b9d", dash="dot"), secondary_y=True)
        for rid, color in (("frost_risk", "#1d3557"), ("heat_stress", "#e76f51")):
            r = rule(cfg, rid)
            if r:
                fig.add_hline(y=r["threshold"], line_dash="dot", line_color=color,
                              annotation_text=rid.replace("_", " "), annotation_position="top left")
        fig.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10), legend=dict(orientation="h", y=1.1))
        fig.update_yaxes(title_text="C", secondary_y=False)
        fig.update_yaxes(title_text="%", secondary_y=True, range=[0, 100], showgrid=False)
        st.plotly_chart(fig, use_container_width=True, key="weather")

    with right:
        st.subheader("Soil temperature")
        fig = go.Figure()
        for dev, g in window[window["metric"] == "soil_temp"].groupby("device_id"):
            fig.add_scatter(x=g["measured_at"], y=g["value"], mode="lines", name=dev,
                            line=dict(color=ZONE_COLORS.get(dev)))
        fig.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10), yaxis_title="C",
                          legend=dict(orientation="h", y=1.1))
        st.plotly_chart(fig, use_container_width=True, key="soiltemp")

    # --- tables (all times converted from UTC to local time) -----------------
    if not alerts.empty:
        alerts = alerts.copy()
        for col in ("measured_at", "raised_at", "resolved_at"):
            alerts[col] = local_text(alerts[col], tz)
    if not rejected.empty:
        rejected = rejected.assign(received_at=local_text(rejected["received_at"], tz))
    if not events.empty:
        events = events.assign(ts=local_text(events["ts"], tz))

    tab_alerts, tab_rejected, tab_log = st.tabs(
        [f"Alerts ({len(active)} active)", f"Rejected messages ({n_rej_total})", "Event log"])
    with tab_alerts:
        if alerts.empty:
            st.write("No alerts yet.")
        else:
            show = alerts[["status", "severity", "rule_id", "device_id", "trigger_value", "threshold",
                           "measured_at", "raised_at", "resolved_at", "message"]].copy()
            show.insert(0, "", show["severity"].map(SEVERITY_ICON).where(show["status"] == "active", "✅"))
            st.dataframe(show, use_container_width=True, hide_index=True, height=260)
    with tab_rejected:
        st.dataframe(rejected, use_container_width=True, hide_index=True, height=260)
    with tab_log:
        st.dataframe(events, use_container_width=True, hide_index=True, height=260)


live_view()

"""Shared helpers: configuration, credentials, database access and logging."""
from __future__ import annotations

import logging
import os
import sqlite3
import tomllib
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.toml"
LOG_DIR = ROOT / "logs"


def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def load_env(path: Path = ROOT / ".env") -> None:
    """Minimal .env reader so credentials never live in the source code."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def mqtt_credentials(role: str) -> tuple[str, str]:
    """Return (username, password) for 'simulator', 'ingestor' or 'dashboard'."""
    load_env()
    user = os.environ.get(f"MQTT_{role.upper()}_USER")
    password = os.environ.get(f"MQTT_{role.upper()}_PASSWORD")
    if not user or not password:
        raise SystemExit(
            f"Missing MQTT_{role.upper()}_USER / MQTT_{role.upper()}_PASSWORD. "
            "Copy .env.example to .env and fill it in."
        )
    return user, password


def db_path(config: dict, which: str) -> Path:
    return ROOT / config["database"][which]


def connect(path: Path, read_only: bool = False) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    if read_only:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False, timeout=5)
    else:
        conn = sqlite3.connect(path, check_same_thread=False, timeout=5)
        # WAL lets the dashboard read while the subscriber writes.
        conn.execute("PRAGMA journal_mode=WAL")
    conn.row_factory = sqlite3.Row
    return conn


def init_schema(conn: sqlite3.Connection, schema_file: str) -> None:
    conn.executescript((ROOT / "db" / schema_file).read_text(encoding="utf-8"))
    conn.commit()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat(timespec="milliseconds").replace("+00:00", "Z")


def setup_logging(component: str) -> logging.Logger:
    LOG_DIR.mkdir(exist_ok=True)
    logger = logging.getLogger(component)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
    file_handler = RotatingFileHandler(LOG_DIR / f"{component}.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    logger.addHandler(file_handler)
    logger.addHandler(console)
    return logger


def topics(config: dict) -> dict:
    prefix = config["broker"]["topic_prefix"]
    return {
        "data": f"{prefix}/data",
        "status": f"{prefix}/status",
        "control": f"{prefix}/control/simulator",
    }

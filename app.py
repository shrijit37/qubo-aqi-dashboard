"""Qubo air-purifier live feed, SQLite recorder, React PWA dashboard + insights.

Environment variables:
    QUBO_ACCESS_TOKEN    JWT access token from ~/.qubopy_session.json
    QUBO_REFRESH_TOKEN   Long-lived refresh token
    QUBO_USER_UUID       Qubo account UUID
    QUBO_DEVICE_UUID     Air purifier device UUID (optional, auto-detected)
    DB_PATH              SQLite database path (default: /data/aqi.sqlite3)
    PORT                 HTTP port (default: 3000)
    REFRESH_INTERVAL     Seconds between aqiRefresh MQTT commands (default: 30)
    AQI_USERNAME         Username for HTTP Basic auth (optional)
    AQI_PASSWORD         Password for HTTP Basic auth (optional)
    LOG_LEVEL            Python log level (default: INFO)
"""

from __future__ import annotations

import asyncio
import csv
import io
import ipaddress
import json
import logging
import os
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientTimeout, web
from qubopy import QuboAuth, QuboClient, QuboMqttEvent, QuboMqttListener
from qubopy.devices import QuboAirPurifier

import forecast as forecast_model
import night_air
import push as push_service
from control import Controller, read_device_state
from control_store import CONTROL_SCHEMA, ControlStoreMixin
from forecast_store import FORECAST_SCHEMA, ForecastStoreMixin
from freshness import FreshnessTracker
from aqi_auth import (
    SESSION_COOKIE,
    auth_enabled,
    basic_auth_username,
    basic_token_matches,
    create_session_token,
    credentials_match,
    session_days,
    verify_session_token,
)

LOG = logging.getLogger("aqi")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)

DEVICE_UUID = os.getenv("QUBO_DEVICE_UUID", "af6e6d02-403e-4548-8750-98db24069f9e")
DB_PATH = Path(os.getenv("DB_PATH", "/data/aqi.sqlite3"))
STATIC_DIR = Path(os.getenv("STATIC_DIR", str(Path(__file__).parent / "dist")))
PORT = int(os.getenv("PORT", "3000"))
REFRESH_INTERVAL = max(10, int(os.getenv("REFRESH_INTERVAL", "30")))
OPENMETEO_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"

CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "worker-src 'self'; "
    "manifest-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "object-src 'none'"
)
LOGIN_WINDOW_SECONDS = 300
LOGIN_MAX_FAILURES = 10
LOGIN_MAX_KEYS = 4096

ALLOWED_ORIGINS = tuple(
    value.strip().lower()
    for value in os.getenv("AQI_ALLOWED_ORIGINS", "").split(",")
    if value.strip()
)
OVERFLOW_FAILURE_KEY = "addr|__overflow__"

def _trusted_proxy_networks() -> tuple[ipaddress._BaseNetwork, ...]:
    """CIDRs whose X-Forwarded-For may be trusted (never inferred from privacy)."""
    networks = []
    for entry in os.getenv("AQI_TRUSTED_PROXIES", "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            LOG.warning("Ignoring invalid AQI_TRUSTED_PROXIES entry: %s", entry)
    return tuple(networks)


TRUSTED_PROXIES = _trusted_proxy_networks()
if not TRUSTED_PROXIES:
    LOG.warning(
        "AQI_TRUSTED_PROXIES is unset; forwarded address/proto headers are ignored. "
        "Set it to your reverse proxy CIDR when it terminates TLS."
    )
_LOGIN_FAILURES: dict[str, list[float]] = {}

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    minute      INTEGER PRIMARY KEY,
    recorded_at TEXT NOT NULL,
    pm25        REAL NOT NULL,
    avg_pm25    REAL NOT NULL,
    min_pm25    REAL NOT NULL,
    max_pm25    REAL NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 1,
    source      TEXT NOT NULL DEFAULT 'mqtt',
    is_on       INTEGER,
    fan_speed   INTEGER,
    mode        TEXT,
    child_lock  INTEGER,
    filter_life INTEGER
);
CREATE INDEX IF NOT EXISTS idx_readings_recorded_at ON readings(recorded_at);

CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outdoor (
    hour        INTEGER PRIMARY KEY,
    pm25        REAL,
    us_aqi      REAL,
    pm10        REAL,
    fetched_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_outdoor_hour ON outdoor(hour);

CREATE TABLE IF NOT EXISTS weather (
    hour        INTEGER PRIMARY KEY,
    temp        REAL,
    rh          REAL,
    pressure    REAL,
    wind_speed  REAL,
    wind_dir    REAL,
    fetched_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_weather_hour ON weather(hour);

""" + FORECAST_SCHEMA + CONTROL_SCHEMA + push_service.PUSH_SCHEMA


def utc_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).isoformat()


def minute_key(ts: float | None = None) -> int:
    return int((ts if ts is not None else time.time()) // 60) * 60


def parse_pm25(params: Any) -> int | None:
    if not isinstance(params, dict):
        return None
    for key in ("PM25", "pm25", "pm2_5", "aqiStatus_PM25", "aqi"):
        if key in params and params[key] is not None:
            try:
                return int(float(params[key]))
            except (TypeError, ValueError):
                pass
    for value in params.values():
        if isinstance(value, dict):
            found = parse_pm25(value)
            if found is not None:
                return found
    return None


class Store(ControlStoreMixin, ForecastStoreMixin, push_service.PushStoreMixin):
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=10000")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self.ensure_forecast_columns()
        self.ensure_control_columns()

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        data = dict(row)
        data["time"] = datetime.fromtimestamp(data["minute"], timezone.utc).isoformat()
        for key in ("is_on", "child_lock"):
            if data.get(key) is not None:
                data[key] = bool(data[key])
        return data

    def record(self, pm25: int, source: str, state: dict[str, Any], ts: float | None = None) -> dict[str, Any]:
        minute = minute_key(ts)
        self.conn.execute(
            """
            INSERT INTO readings (
                minute, recorded_at, pm25, avg_pm25, min_pm25, max_pm25,
                sample_count, source, is_on, fan_speed, mode, child_lock, filter_life,
                aqi_state, occupancy, filter_time_remaining, error_state, signal_strength
            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(minute) DO UPDATE SET
                recorded_at = excluded.recorded_at,
                pm25 = excluded.pm25,
                avg_pm25 = ((readings.avg_pm25 * readings.sample_count) + excluded.pm25)
                           / (readings.sample_count + 1),
                min_pm25 = MIN(readings.min_pm25, excluded.pm25),
                max_pm25 = MAX(readings.max_pm25, excluded.pm25),
                sample_count = readings.sample_count + 1,
                source = excluded.source,
                is_on = COALESCE(excluded.is_on, readings.is_on),
                fan_speed = COALESCE(excluded.fan_speed, readings.fan_speed),
                mode = COALESCE(excluded.mode, readings.mode),
                child_lock = COALESCE(excluded.child_lock, readings.child_lock),
                filter_life = COALESCE(excluded.filter_life, readings.filter_life),
                aqi_state = COALESCE(excluded.aqi_state, readings.aqi_state),
                occupancy = COALESCE(excluded.occupancy, readings.occupancy),
                filter_time_remaining = COALESCE(excluded.filter_time_remaining, readings.filter_time_remaining),
                error_state = COALESCE(excluded.error_state, readings.error_state),
                signal_strength = COALESCE(excluded.signal_strength, readings.signal_strength)
            """,
            (
                minute, utc_iso(ts), pm25, pm25, pm25, pm25, source,
                self._flag(state.get("is_on")), state.get("fan_speed"), state.get("mode"),
                self._flag(state.get("child_lock")), state.get("filter_life"),
                state.get("aqi_state"), state.get("occupancy"),
                state.get("filter_time_remaining"), state.get("error_state"),
                state.get("signal_strength"),
            ),
        )
        self.conn.commit()
        return self._row(self.conn.execute("SELECT * FROM readings WHERE minute = ?", (minute,)).fetchone())  # type: ignore[return-value]

    @staticmethod
    def _flag(value: Any) -> int | None:
        if value is None:
            return None
        return 1 if value else 0

    def has_minute(self, ts: float | None = None) -> bool:
        return self.conn.execute("SELECT 1 FROM readings WHERE minute = ?", (minute_key(ts),)).fetchone() is not None

    def update_state(self, state: dict[str, Any], ts: float | None = None) -> None:
        # recorded_at is the sample time, not the device-state poll time.
        # Overwriting it on every REST shadow poll would make a stale PM2.5
        # reading look freshly measured to the cached-age UI.
        self.conn.execute(
            """
            UPDATE readings SET source = ?,
                is_on = COALESCE(?, is_on), fan_speed = COALESCE(?, fan_speed),
                mode = COALESCE(?, mode), child_lock = COALESCE(?, child_lock),
                filter_life = COALESCE(?, filter_life),
                aqi_state = COALESCE(?, aqi_state), occupancy = COALESCE(?, occupancy),
                filter_time_remaining = COALESCE(?, filter_time_remaining),
                error_state = COALESCE(?, error_state),
                signal_strength = COALESCE(?, signal_strength)
            WHERE minute = ?
            """,
            (
                state.get("source", "rest"),
                self._flag(state.get("is_on")), state.get("fan_speed"), state.get("mode"),
                self._flag(state.get("child_lock")), state.get("filter_life"),
                state.get("aqi_state"), state.get("occupancy"),
                state.get("filter_time_remaining"), state.get("error_state"),
                state.get("signal_strength"), minute_key(ts),
            ),
        )
        self.conn.commit()

    def latest(self) -> dict[str, Any] | None:
        return self._row(self.conn.execute("SELECT * FROM readings ORDER BY minute DESC LIMIT 1").fetchone())

    def history(self, hours: float, limit: int = 10000) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM readings WHERE minute >= ? ORDER BY minute ASC LIMIT ?",
            (int(time.time() - hours * 3600), limit),
        ).fetchall()
        return [self._row(row) for row in rows]  # type: ignore[misc]

    def summary(self, hours: float = 24) -> dict[str, Any]:
        row = self.conn.execute(
            """SELECT COUNT(*) AS total, AVG(pm25) AS avg_pm25,
                      MIN(pm25) AS min_pm25, MAX(pm25) AS max_pm25
               FROM readings WHERE minute >= ?""",
            (int(time.time() - hours * 3600),),
        ).fetchone()
        return {
            "total": row["total"],
            "avg_pm25": round(row["avg_pm25"], 1) if row["avg_pm25"] is not None else None,
            "min_pm25": row["min_pm25"],
            "max_pm25": row["max_pm25"],
        }

    def total_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM readings").fetchone()[0])

    def first_timestamp(self) -> int | None:
        row = self.conn.execute("SELECT MIN(minute) FROM readings").fetchone()
        return row[0]

    def peak(self, hours: float = 24) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT minute, pm25 FROM readings WHERE minute >= ? ORDER BY pm25 DESC LIMIT 1",
            (int(time.time() - hours * 3600),),
        ).fetchone()
        return {"minute": row[0], "pm25": row[1], "time": utc_iso(row[0])} if row else None

    def hourly_pattern(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT CAST(strftime('%H', minute, 'unixepoch') AS INTEGER) AS hour_of_day,
                   AVG(pm25) AS avg_pm25, COUNT(*) AS samples
            FROM readings GROUP BY hour_of_day ORDER BY hour_of_day
            """
        ).fetchall()
        return [{"hour": r[0], "avg_pm25": round(r[1], 1), "samples": r[2]} for r in rows]

    # -- settings / location ------------------------------------------------- #
    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row[0])
        except (json.JSONDecodeError, TypeError):
            return row[0]

    def set_setting(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, json.dumps(value), utc_iso()),
        )
        self.conn.commit()

    def increment_setting_int(self, key: str, amount: int = 1) -> int:
        """Atomically bump an integer setting and return the committed value."""
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            row = self.conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            try:
                current = int(json.loads(row[0])) if row is not None else 0
            except (json.JSONDecodeError, TypeError, ValueError):
                current = 0
            value = current + amount
            self.conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, json.dumps(value), utc_iso()),
            )
        return value

    def location(self) -> dict[str, Any] | None:
        return self.get_setting("location")

    def set_location(self, name: str, lat: float, lon: float) -> dict[str, Any]:
        loc = {"name": name, "latitude": round(lat, 6), "longitude": round(lon, 6)}
        self.set_setting("location", loc)
        self.conn.execute("DELETE FROM outdoor")
        self.conn.execute("DELETE FROM weather")
        # Only outdoor data is location-specific; the forecast is fitted and
        # scored from indoor readings, which this change does not touch.
        self.set_setting("outdoor_current", None)
        self.set_setting("outdoor_wind", None)
        self.conn.commit()
        return loc

    def upsert_outdoor(self, hour: int, pm25: float | None, us_aqi: float | None, pm10: float | None) -> None:
        self.upsert_outdoor_batch([(hour, pm25, us_aqi, pm10)])

    def upsert_outdoor_batch(self, rows: list[tuple]) -> None:
        """One transaction per refresh instead of one fsync per hour."""
        if not rows:
            return
        fetched_at = utc_iso()
        self.conn.executemany(
            "INSERT INTO outdoor(hour, pm25, us_aqi, pm10, fetched_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(hour) DO UPDATE SET pm25 = excluded.pm25, us_aqi = excluded.us_aqi, "
            "pm10 = excluded.pm10, fetched_at = excluded.fetched_at",
            [(*row, fetched_at) for row in rows],
        )
        self.conn.commit()

    def outdoor_history(self, hours: float) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM outdoor WHERE hour >= ? ORDER BY hour ASC",
            (int(time.time() - hours * 3600),),
        ).fetchall()
        return [
            {
                "hour": r["hour"],
                "time": utc_iso(r["hour"]),
                "pm25": r["pm25"],
                "us_aqi": r["us_aqi"],
                "pm10": r["pm10"],
                "fetched_at": r["fetched_at"],
            }
            for r in rows
        ]

    def upsert_weather(
        self, hour: int, temp: float | None, rh: float | None,
        pressure: float | None, wind_speed: float | None, wind_dir: float | None,
    ) -> None:
        self.upsert_weather_batch([(hour, temp, rh, pressure, wind_speed, wind_dir)])

    def upsert_weather_batch(self, rows: list[tuple]) -> None:
        """Write a whole refresh in one transaction instead of one fsync per hour."""
        if not rows:
            return
        fetched_at = utc_iso()
        self.conn.executemany(
            "INSERT INTO weather(hour, temp, rh, pressure, wind_speed, wind_dir, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(hour) DO UPDATE SET temp = excluded.temp, rh = excluded.rh, "
            "pressure = excluded.pressure, wind_speed = excluded.wind_speed, "
            "wind_dir = excluded.wind_dir, fetched_at = excluded.fetched_at",
            [(*row, fetched_at) for row in rows],
        )
        self.conn.commit()

    def weather_history(self, hours: float) -> list[dict[str, Any]]:
        now = int(time.time())
        rows = self.conn.execute(
            # Exclude future forecast hours: only elapsed sunsets may be scored.
            "SELECT * FROM weather WHERE hour >= ? AND hour <= ? ORDER BY hour ASC",
            (int(now - hours * 3600), now),
        ).fetchall()
        return [dict(r) for r in rows]

    def outdoor_summary(self, hours: float = 24) -> dict[str, Any]:
        row = self.conn.execute(
            """SELECT COUNT(*) AS total, AVG(pm25) AS avg_pm25,
                      MIN(pm25) AS min_pm25, MAX(pm25) AS max_pm25, AVG(us_aqi) AS avg_aqi
               FROM outdoor WHERE hour >= ?""",
            (int(time.time() - hours * 3600),),
        ).fetchone()
        return {
            "total": row["total"],
            "avg_pm25": round(row["avg_pm25"], 1) if row["avg_pm25"] is not None else None,
            "min_pm25": row["min_pm25"],
            "max_pm25": row["max_pm25"],
            "avg_us_aqi": round(row["avg_aqi"], 1) if row["avg_aqi"] is not None else None,
        }

    def export_rows(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT r.minute, r.recorded_at, r.pm25 AS indoor_pm25, r.avg_pm25,
                   r.sample_count, r.source, r.is_on, r.fan_speed, r.mode,
                   r.child_lock, r.filter_life, o.pm25 AS outdoor_pm25, o.us_aqi AS outdoor_us_aqi
            FROM readings r LEFT JOIN outdoor o ON o.hour = CAST(r.minute / 3600 AS INTEGER) * 3600
            ORDER BY r.minute ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]


class Hub:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        # Shadow forecast: restored on restart, recomputed only on a new minute.
        self.forecast: dict[str, Any] | None = store.latest_forecast()
        # A restart must not make a silent sensor look fresh.
        self.freshness = FreshnessTracker(latest_row=store.latest())
        self.controller: Any = None
        self.status: dict[str, Any] = {
            "mqtt": "connecting", "subscribed": False, "last_event_at": None,
            "last_refresh_at": None, "last_error": None, "started_at": utc_iso(),
        }

    def freshness_status(self, now: float | None = None) -> dict[str, Any]:
        return self.freshness.status(now)

    def publish(self, message: dict[str, Any]) -> None:
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    def refresh_forecast(self, minute: int | None = None) -> dict[str, Any] | None:
        """Recompute the shadow forecast once per minute, never per MQTT sample."""
        # An early sample in a minute can legitimately be unavailable (not
        # enough contiguous points yet); later samples must get a fresh try.
        if (minute is not None and self.forecast
                and self.forecast.get("at_minute") == minute
                and self.forecast.get("available")):
            return self.forecast
        # Use the reading's minute as the model clock: predict() stamps the
        # result from the same value, so the guard above and the logged
        # forecast cannot disagree across a minute boundary.
        result = forecast_model.predict(
            self.store.history(2, 500), minute if minute is not None else None
        )
        if result.get("available"):
            self.store.log_forecast(result)
        self.forecast = result
        return result

    def add_reading(self, pm25: int, source: str, state: dict[str, Any]) -> dict[str, Any]:
        row = self.store.record(pm25, source, state)
        if source == "mqtt":
            self.freshness.note_mqtt(pm25)
        current = self.refresh_forecast(row["minute"])
        self.status["last_event_at"] = utc_iso()
        self.publish({
            "type": "reading", "data": row,
            "forecast": current, "status": self.snapshot(),
        })
        return row

    def update_state(self, state: dict[str, Any], ts: float | None = None) -> None:
        self.store.update_state(state, ts=ts)
        self.publish({"type": "state", "data": self.store.latest(), "status": self.snapshot()})

    def snapshot(self) -> dict[str, Any]:
        return {
            **self.status,
            "latest": self.store.latest(),
            "summary_24h": self.store.summary(24),
            "location": self.store.location(),
            "outdoor_current": self.store.get_setting("outdoor_current"),
            "outdoor_wind": self.store.get_setting("outdoor_wind"),
            "forecast": self.forecast,
            "freshness": self.freshness.status(),
        }

    def health(self) -> dict[str, Any]:
        freshness = self.freshness.status()
        return {
            "ok": self.status["mqtt"] == "connected" and bool(freshness["fresh"]),
            "mqtt": self.status["mqtt"],
            "subscribed": self.status["subscribed"],
            "last_event_at": self.status["last_event_at"],
            "last_error": self.status["last_error"],
            "readings": self.store.summary(24)["total"],
            "fresh": freshness["fresh"],
            "stale": freshness["stale"],
            "stale_reason": freshness["reason"],
            "data_age_seconds": freshness["age_seconds"],
            "stale_after_seconds": freshness["stale_after_seconds"],
        }


def make_auth() -> QuboAuth:
    token = os.getenv("QUBO_ACCESS_TOKEN")
    refresh = os.getenv("QUBO_REFRESH_TOKEN")
    user_uuid = os.getenv("QUBO_USER_UUID")
    if not token or not user_uuid:
        raise RuntimeError("QUBO_ACCESS_TOKEN and QUBO_USER_UUID must be configured")
    auth = QuboAuth()
    auth.set_tokens(access_token=token, refresh_token=refresh, user_uuid=user_uuid)
    return auth


def device_state(purifier: QuboAirPurifier) -> dict[str, Any]:
    return read_device_state(purifier)


async def refresh_loop(hub: Hub, listener: QuboMqttListener, purifier: QuboAirPurifier, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await listener.publish_service_command(
                device_uuid=purifier.device_id, service="aqiRefresh", command="refresh",
                unit_uuid=purifier.unit_id,
            )
            hub.status["last_refresh_at"] = utc_iso()
        except Exception as exc:  # noqa: BLE001
            LOG.warning("aqiRefresh failed: %s", exc)
        try:
            await asyncio.wait_for(stop.wait(), timeout=REFRESH_INTERVAL)
        except TimeoutError:
            pass


def _record_rest_fallback(hub: Hub, purifier: QuboAirPurifier, source: str = "rest") -> dict[str, Any] | None:
    """Record a shadow-poll sample only if it proves the feed is alive.

    Returns the new reading row, or None when the value is a frozen repeat
    outside the stale grace window (or no value is available).
    """
    pm25 = getattr(purifier, "pm25", None)
    if pm25 is None:
        return None
    now = time.time()
    if hub.store.has_minute(now):
        return None
    record, _fresh_signal, reason = hub.freshness.accept_rest(pm25, now)
    if not record:
        LOG.debug("Skipping frozen shadow PM2.5 (%s)", reason)
        return None
    return hub.add_reading(pm25, source, device_state(purifier))


async def minute_loop(hub: Hub, purifier: QuboAirPurifier, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=60 - (time.time() % 60) + 0.5)
        except TimeoutError:
            pass
        if stop.is_set():
            break
        try:
            await purifier.refresh()
            state = device_state(purifier)
            try:
                hub.store.save_telemetry(minute_key(), getattr(purifier, "reported_state", None))
            except Exception:  # noqa: BLE001 - telemetry must not break sampling
                LOG.warning("Could not persist shadow telemetry", exc_info=True)
            if _record_rest_fallback(hub, purifier) is None:
                hub.update_state(state)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Minute state refresh failed: %s", exc)
            hub.status["last_error"] = str(exc)


async def watchdog_loop(
    hub: Hub, started_at: float, stop: asyncio.Event, interval: float = 30.0
) -> None:
    """Force a collector reconnect when MQTT has gone silent for too long."""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            return
        except TimeoutError:
            pass
        if hub.freshness.restart_due(started_at):
            LOG.warning(
                "MQTT silent for >= %ss; restarting collector",
                hub.freshness.restart_after_seconds,
            )
            raise RuntimeError("mqtt_silent")


async def _run_collector_tasks(
    hub: Hub,
    started_at: float,
    listener: QuboMqttListener,
    purifier: QuboAirPurifier,
    stop: asyncio.Event,
) -> None:
    tasks = [
        asyncio.create_task(refresh_loop(hub, listener, purifier, stop)),
        asyncio.create_task(minute_loop(hub, purifier, stop)),
        asyncio.create_task(watchdog_loop(hub, started_at, stop)),
    ]
    stop_wait = asyncio.create_task(stop.wait())
    try:
        done, _pending = await asyncio.wait(
            [*tasks, stop_wait], return_when=asyncio.FIRST_COMPLETED
        )
        if stop.is_set():
            return
        for task in done:
            if task is stop_wait:
                continue
            exc = task.exception()
            if exc is not None:
                raise exc
        raise RuntimeError("collector loop stopped unexpectedly")
    finally:
        for task in [*tasks, stop_wait]:
            task.cancel()
        await asyncio.gather(*tasks, stop_wait, return_exceptions=True)


async def run_collector(hub: Hub, stop: asyncio.Event) -> None:
    auth = make_auth()
    controller = getattr(hub, "controller", None)
    async with QuboClient(auth) as client:
        devices = await client.get_all_devices()
        purifier = next((d for d in devices if isinstance(d, QuboAirPurifier) and d.device_id == DEVICE_UUID), None)
        if purifier is None:
            purifier = next((d for d in devices if isinstance(d, QuboAirPurifier)), None)
        if purifier is None:
            raise RuntimeError("No Qubo air purifier found on this account")
        await purifier.refresh()
        LOG.info("Tracking %s (%s), unit=%s", purifier.name, purifier.device_id, purifier.unit_id)
        try:
            hub.store.save_telemetry(minute_key(), getattr(purifier, "reported_state", None))
        except Exception:  # noqa: BLE001 - telemetry is best effort
            LOG.warning("Could not persist startup telemetry", exc_info=True)
        _record_rest_fallback(hub, purifier, source="startup")

        async def on_event(event: QuboMqttEvent) -> None:
            pm25 = parse_pm25(event.parameters) or parse_pm25(event.raw_payload)
            if pm25 is None:
                # The listener is alive even if this event had no PM2.5.
                hub.freshness.note_mqtt(None)
                return
            state = device_state(purifier)
            state["source"] = "mqtt"
            hub.add_reading(pm25, "mqtt", state)

        listener = QuboMqttListener(
            client, unit_uuid=purifier.unit_id,
            on_auth_failure=lambda: hub.status.update({"mqtt": "auth_failed", "last_error": "MQTT credentials rejected"}),
        )
        listener.add_event_listener(on_event, device_uuid=purifier.device_id, service="aqiStatus")
        if controller is not None:
            controller.attach(purifier, listener)
        try:
            async with listener:
                subscribed = await listener.wait_subscribed(timeout=10)
                hub.status.update({"mqtt": "connected", "subscribed": subscribed, "last_error": None})
                LOG.info("MQTT connected (subscribed=%s)", subscribed)
                await _run_collector_tasks(
                    hub, time.time(), listener, purifier, stop
                )
        finally:
            if controller is not None:
                controller.detach()


async def supervisor(hub: Hub, stop: asyncio.Event) -> None:
    delay = 5
    while not stop.is_set():
        try:
            await run_collector(hub, stop)
            reason = "collector exited cleanly"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            reason = f"{type(exc).__name__}: {exc}"
        if stop.is_set():
            return
        hub.status.update({"mqtt": "reconnecting", "subscribed": False, "last_error": reason})
        LOG.warning("Collector stopped (%s); reconnecting in %ss", reason, delay)
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
        delay = min(delay * 2, 60)


async def control_loop(controller: Controller, stop: asyncio.Event) -> None:
    """Run the policy tick once per minute, a few seconds after the minute boundary."""
    while not stop.is_set():
        try:
            await asyncio.wait_for(
                stop.wait(), timeout=60 - (time.time() % 60) + 10.0
            )
        except TimeoutError:
            pass
        if stop.is_set():
            break
        try:
            await controller.tick()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            LOG.exception("Policy tick failed")


async def _refresh_cams(hub: Hub, session: web.ClientSession, loc: dict[str, Any]) -> None:
    params = {
        "latitude": loc["latitude"], "longitude": loc["longitude"],
        "current": "pm2_5,us_aqi,pm10", "hourly": "pm2_5,us_aqi",
        "past_hours": "168", "forecast_hours": "1", "timeformat": "unixtime", "timezone": "UTC",
    }
    async with session.get(OPENMETEO_URL, params=params, timeout=ClientTimeout(total=25)) as resp:
        resp.raise_for_status()
        data = await resp.json()
    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    rows = []
    for i, ts in enumerate(times):
        hour = int(ts) // 3600 * 3600
        if hour < time.time() - 169 * 3600:
            continue
        rows.append((
            hour,
            (hourly.get("pm2_5") or [None] * len(times))[i],
            (hourly.get("us_aqi") or [None] * len(times))[i],
            (hourly.get("pm10") or [None] * len(times))[i],
        ))
    hub.store.upsert_outdoor_batch(rows)
    current = data.get("current")
    if current:
        hub.store.set_setting("outdoor_current", {
            "pm25": current.get("pm2_5"), "us_aqi": current.get("us_aqi"),
            "pm10": current.get("pm10"), "time": current.get("time"), "fetched_at": utc_iso(),
        })
    hub.status["outdoor_last_fetch"] = utc_iso()
    hub.status.pop("outdoor_error", None)  # a later success clears a past failure
    LOG.info("Outdoor data refreshed for %s", loc.get("name"))


async def fetch_outdoor(hub: Hub, session: web.ClientSession, loc: dict[str, Any]) -> bool:
    # The two Open-Meteo calls are independent; run them together so saving a
    # location never waits 25 s + 25 s. fetch_weather handles its own errors.
    try:
        outdoor_result, _ = await asyncio.gather(
            _refresh_cams(hub, session, loc),
            fetch_weather(hub, session, loc),
            return_exceptions=True,
        )
        if isinstance(outdoor_result, BaseException):
            hub.status["outdoor_error"] = str(outdoor_result)
            LOG.warning("Open-Meteo fetch failed: %s", outdoor_result)
            return False
        return True
    finally:
        # Publish after both calls finish, so weather state changes are never
        # left unseen even if one of the requests failed.
        hub.publish({"type": "outdoor", "status": hub.snapshot()})


async def fetch_weather(hub: Hub, session: web.ClientSession, loc: dict[str, Any]) -> bool:
    """Hourly outside temperature/humidity/wind, used by the Night Air Lab."""
    params = {
        "latitude": loc["latitude"], "longitude": loc["longitude"],
        "hourly": "temperature_2m,relative_humidity_2m,pressure_msl,wind_speed_10m,wind_direction_10m",
        "current": "wind_speed_10m,wind_direction_10m",
        "past_days": "7", "forecast_days": "1",
        "timeformat": "unixtime", "timezone": "UTC",
    }
    try:
        async with session.get(WEATHER_URL, params=params, timeout=ClientTimeout(total=25)) as resp:
            resp.raise_for_status()
            data = await resp.json()
        hourly = data.get("hourly") or {}
        times = hourly.get("time") or []
        rows = []
        for i, ts in enumerate(times):
            hour = int(ts) // 3600 * 3600
            if hour < time.time() - 169 * 3600:
                continue
            def value(key: str) -> float | None:
                values = hourly.get(key) or [None] * len(times)
                v = values[i] if i < len(values) else None
                return float(v) if v is not None else None
            rows.append((
                hour, value("temperature_2m"), value("relative_humidity_2m"),
                value("pressure_msl"), value("wind_speed_10m"), value("wind_direction_10m"),
            ))
        hub.store.upsert_weather_batch(rows)
        current = data.get("current") or {}
        wind_speed = current.get("wind_speed_10m")
        wind_dir = current.get("wind_direction_10m")
        if wind_dir is None and rows:
            # Older responses without a `current` block: fall back to the
            # hourly wind row covering the current hour.
            now_hour = int(time.time()) // 3600 * 3600
            for row in rows:
                if row[0] == now_hour:
                    wind_speed, wind_dir = row[4], row[5]
                    break
        if wind_speed is not None or wind_dir is not None:
            hub.store.set_setting("outdoor_wind", {
                "speed": wind_speed, "direction": wind_dir,
                "time": current.get("time"), "fetched_at": utc_iso(),
            })
        hub.status["weather_last_fetch"] = utc_iso()
        hub.status.pop("weather_error", None)
        return True
    except Exception as exc:  # noqa: BLE001
        hub.status["weather_error"] = str(exc)
        LOG.warning("Open-Meteo weather fetch failed: %s", exc)
        return False


async def outdoor_loop(hub: Hub, session: web.ClientSession, stop: asyncio.Event) -> None:
    await asyncio.sleep(2)
    while not stop.is_set():
        loc = hub.store.location()
        if loc:
            await fetch_outdoor(hub, session, loc)
        try:
            await asyncio.wait_for(stop.wait(), timeout=600)
        except TimeoutError:
            pass


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #


def trusted_peer(request: web.Request) -> bool:
    """True only when the immediate peer is a configured reverse proxy."""
    try:
        peer_ip = ipaddress.ip_address(request.remote or "")
    except ValueError:
        return False
    return any(peer_ip in network for network in TRUSTED_PROXIES)


def request_is_https(request: web.Request) -> bool:
    if request.secure:
        return True
    # X-Forwarded-Proto is as spoofable as X-Forwarded-For: only honor it from
    # the same explicitly configured proxy allowlist.
    if not trusted_peer(request):
        return False
    # Take the rightmost hop: that is the value appended by the trusted edge
    # proxy. A client-supplied leftmost value could otherwise claim https.
    forwarded = request.headers.get("X-Forwarded-Proto", "").split(",")[-1].strip().lower()
    return forwarded == "https"


def same_origin_request(request: web.Request) -> bool:
    """Require an explicit ``Origin`` that matches this deployment.

    Browsers send ``Origin`` on every same-origin POST, so in-app writes keep
    working. A missing ``Origin`` is rejected rather than failing open. Both
    sides are normalized (hostname, effective port, no userinfo) so spelling
    tricks cannot bypass the check, and modern browsers' ``Sec-Fetch-Site`` is
    honoured when present. A TLS-terminating proxy is supported through the
    trusted ``X-Forwarded-Proto`` value used by ``request_is_https``.
    """
    origin = request.headers.get("Origin")
    if not origin:
        return False
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return False
    fetch_site = request.headers.get("Sec-Fetch-Site")
    if fetch_site is not None and fetch_site != "same-origin":
        return False
    # urllib validates ports lazily: reading .port on "http://host:99999"
    # raises ValueError. Treat any malformed Origin as a clean 403.
    try:
        origin_port = str(parsed.port) if parsed.port is not None else None
    except ValueError:
        return False
    # An explicit canonical origin list wins when configured (TLS proxy,
    # custom public hostname); otherwise compare against the normalized Host.
    allowed = ALLOWED_ORIGINS
    def effective_port(value: str, scheme: str) -> str:
        try:
            port = urlsplit(value).port
        except ValueError:
            return ""
        return str(port) if port is not None else ("443" if scheme == "https" else "80")

    if allowed:
        return any(
            urlsplit(value).scheme == parsed.scheme
            and (urlsplit(value).hostname or "").lower() == parsed.hostname.lower()
            and effective_port(value, parsed.scheme)
            == (origin_port if origin_port is not None else effective_port(origin, parsed.scheme))
            for value in allowed
        )
    internal_scheme = "https" if request_is_https(request) else "http"
    # A TLS-terminating proxy is the only case where the internal request is
    # plain HTTP while the browser legitimately sends https://. Otherwise the
    # Origin's scheme must match the request's own effective scheme.
    public_scheme = "https" if trusted_tls_proxy(request) else internal_scheme
    if parsed.scheme != public_scheme:
        return False
    expected_port = "443" if public_scheme == "https" else "80"
    host_name, host_port = _split_host_port(request.host)
    return (
        parsed.hostname.lower() == host_name
        and (origin_port or expected_port) == (host_port or expected_port)
    )


def client_address(request: web.Request) -> str:
    """Rate-limit key that can only be overridden by a configured proxy.

    Private/loopback peers are *not* automatically trusted: any container or
    local tunnel can present one and forge X-Forwarded-For. Deployments behind
    a reverse proxy must list its CIDR in ``AQI_TRUSTED_PROXIES``; everyone else
    is keyed on the real TCP peer.
    """
    peer = request.remote or "unknown"
    if not trusted_peer(request):
        return peer
    forwarded = request.headers.get("X-Forwarded-For", "")
    hops = [hop.strip()[:64] for hop in forwarded.split(",") if hop.strip()]
    # The trusted edge appends the client it actually saw. Walk from the right
    # and ignore infrastructure hops (other proxies in the chain) so the key
    # is the real client, not a shared proxy address. Walking from the right
    # also ignores client-supplied XFF prefixes, which a spoofing client can
    # inject; only entries added by the trusted edge are considered.
    for hop in reversed(hops):
        if not is_infrastructure_address(hop):
            return hop
    return peer


def session_version(request: web.Request) -> int:
    """Return the authoritative revocation generation for signed sessions.

    Read through the store on every check so a revocation persisted by another
    request/process is honoured immediately, not just the in-memory copy.
    """
    hub = request.app.get("hub")
    store = getattr(hub, "store", None) if hub is not None else None
    if store is not None:
        try:
            return int(store.get_setting("session_version", 0) or 0)
        except (TypeError, ValueError):
            pass
    try:
        return int(request.app.get("session_version", 0))
    except (TypeError, ValueError):
        return 0


def current_session(request: web.Request) -> dict[str, Any] | None:
    """Accept either the persistent session cookie or legacy Basic auth."""
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Basic "):
        # Scripts use Basic auth, so it needs the same brute-force accounting
        # as the JSON login instead of being an unlimited guessing oracle.
        # Keying by account as well means failures for one login cannot lock
        # out every user behind a shared reverse-proxy peer.
        address = client_address(request)
        key = failure_key(address, basic_auth_username(authorization))
        if login_rate_limited(key, address):
            return None
        if basic_token_matches(authorization):
            _LOGIN_FAILURES.pop(key, None)
            return {"sub": os.getenv("AQI_USERNAME"), "basic": True}
        note_login_failure(key, address)
        return None
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Bearer "):
        payload = verify_session_token(
            authorization[7:].strip(), min_version=session_version(request)
        )
        if (
            payload
            and payload.get("kind") == "mobile"
            and payload.get("sub") == os.getenv("AQI_USERNAME")
        ):
            return payload
        return None
    payload = verify_session_token(
        request.cookies.get(SESSION_COOKIE),
        min_version=session_version(request),
    )
    if payload and payload.get("sub") == os.getenv("AQI_USERNAME") and payload.get("kind") != "mobile":
        return payload
    return None


def _split_host_port(host: str) -> tuple[str, str | None]:
    """Split a Host header into hostname and explicit port (IPv6-aware)."""
    host = (host or "").strip().lower()
    if host.startswith("["):
        end = host.find("]")
        if end < 0:
            return host, None
        remainder = host[end + 1:]
        port = remainder[1:] if remainder.startswith(":") else None
        return host[1:end], port or None
    if ":" in host:
        name, port = host.rsplit(":", 1)
        return name, port or None
    return host, None

def trusted_tls_proxy(request: web.Request) -> bool:
    """True when a configured proxy terminated TLS for a plain-HTTP request."""
    return not request.secure and request_is_https(request) and trusted_peer(request)

def is_infrastructure_address(value: str) -> bool:
    """True only when an XFF entry is an explicitly configured proxy hop.

    Private ranges are *not* skipped. A real client can itself be on a private
    network; treating all RFC1918 addresses as infrastructure would discard the
    client the trusted edge appended and fall back to a spoofable prefix.
    """
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return True
    return any(ip in network for network in TRUSTED_PROXIES)

def session_active(request: web.Request) -> bool:
    """Side-effect-free session check for long-lived stream revalidation.

    ``current_session`` throttles and clears failure buckets for Basic clients.
    Revalidating an open stream must not mutate that state, or the stream would
    keep cancelling its own lockout.
    """
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Basic "):
        return basic_token_matches(authorization)
    if authorization.startswith("Bearer "):
        payload = verify_session_token(
            authorization[7:].strip(), min_version=session_version(request)
        )
        return bool(
            payload
            and payload.get("kind") == "mobile"
            and payload.get("sub") == os.getenv("AQI_USERNAME")
        )
    payload = verify_session_token(
        request.cookies.get(SESSION_COOKIE),
        min_version=session_version(request),
    )
    return bool(
        payload
        and payload.get("sub") == os.getenv("AQI_USERNAME")
        and payload.get("kind") != "mobile"
    )

def address_failure_key(address: str) -> str:
    """Bucket that also bounds password spraying across many usernames."""
    return f"addr|{address}"

def _throttle_keys(key: str, address: str | None) -> tuple[str, ...]:
    return (key,) if address is None else (key, address_failure_key(address))

def stream_session_active(request: web.Request) -> bool:
    """Long-lived streams must not outlive their session or its revocation."""
    return not auth_enabled() or session_active(request)


def failure_key(address: str, username: str | None) -> str:
    """Per-address, per-account throttle key (unknown accounts share a bucket)."""
    return f"{address}|{username or '*'}"


def _prune_login_failures(now: float) -> None:
    for address, attempts in list(_LOGIN_FAILURES.items()):
        recent = [stamp for stamp in attempts if now - stamp < LOGIN_WINDOW_SECONDS]
        if recent:
            _LOGIN_FAILURES[address] = recent
        else:
            _LOGIN_FAILURES.pop(address, None)


def login_rate_limited(key: str, address: str | None = None) -> bool:
    now = time.time()
    _prune_login_failures(now)
    for bucket in (*_throttle_keys(key, address), OVERFLOW_FAILURE_KEY):
        # A slightly higher address limit avoids locking a second legitimate
        # account on the same connection while still bounding spraying.
        limit = LOGIN_MAX_FAILURES * 3 if bucket.startswith("addr|") else LOGIN_MAX_FAILURES
        if len(_LOGIN_FAILURES.get(bucket, [])) >= limit:
            return True
    return False


def note_login_failure(key: str, address: str | None = None) -> None:
    now = time.time()
    _prune_login_failures(now)
    for bucket in _throttle_keys(key, address):
        # Bound the map, but never evict an active lockout: a rotating attacker
        # must not be able to clear a throttled account by filling the map.
        if len(_LOGIN_FAILURES) >= LOGIN_MAX_KEYS and bucket not in _LOGIN_FAILURES:
            # _prune_login_failures() already removed expired buckets, so any
            # remaining bucket is an active lockout and must not be evicted.
            # Fail closed instead: account for the attempt in a shared overflow
            # bucket so a saturated map cannot turn the limiter off.
            LOG.warning("Login failure map is full; recording failure in overflow bucket")
            _LOGIN_FAILURES.setdefault(OVERFLOW_FAILURE_KEY, []).append(now)
            return
        _LOGIN_FAILURES.setdefault(bucket, []).append(now)


def set_session_cookie(response: web.Response, request: web.Request, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=session_days() * 86_400,
        httponly=True,
        samesite="Lax",
        # Secure by default: the public site is HTTPS even behind a proxy that
        # forwards plain HTTP. Local HTTP development can opt out explicitly.
        secure=os.getenv("AQI_COOKIE_INSECURE_LOCAL") != "1",
        path="/",
    )


@web.middleware
async def auth_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Protect the API while letting the public app shell render the login UI.

    Static files and the SPA shell contain no private data. All ``/api/*``
    routes except the auth handshake and ``/healthz`` require a valid session
    cookie (or the legacy Basic-auth header for scripts and monitoring).
    """
    if not auth_enabled():
        return await handler(request)
    path = request.path
    # Mobile endpoints authenticate with their own signed bearer token; the
    # browser cookie check does not apply to native clients.
    if path.startswith("/api/mobile/"):
        return await handler(request)
    if path.startswith("/api/auth/"):
        return await handler(request)
    # Public surface is an explicit allowlist: the SPA shell and its hashed
    # assets. Any other path (including future files placed in dist/) requires
    # a session rather than being public by default.
    public_shell = path in {
        "/", "/login", "/insights", "/index.html", "/offline.html",
        "/manifest.webmanifest", "/sw.js", "/favicon.svg",
        "/icon-192.png", "/icon-512.png",
        "/icon-maskable.svg", "/icon-maskable-512.png",
    } or path.startswith("/assets/")
    if public_shell:
        return await handler(request)
    protected = path.startswith("/api/") or path == "/healthz"
    if not protected:
        return web.json_response(
            {"error": "auth_required", "message": "Sign in to continue."},
            status=401,
            headers={"Cache-Control": "no-store"},
        )
    session = current_session(request)
    if not session:
        return web.json_response(
            {"error": "auth_required", "message": "Sign in to continue."},
            status=401,
            headers={"Cache-Control": "no-store"},
        )
    # Browsers attach the session cookie automatically, so every cookie-authenticated
    # write needs an explicit same-origin check (SameSite alone is not enough).
    # Browsers cache Basic credentials and attach them automatically, so a
    # Basic-authenticated write is just as CSRF-exposed as a cookie write.
    # Scripted clients can send a normal same-origin Origin header too.
    if (
        request.method in {"POST", "PUT", "PATCH", "DELETE"}
        and not same_origin_request(request)
    ):
        return web.json_response(
            {"error": "invalid_origin", "message": "Cross-site requests are not allowed."},
            status=403,
            headers={"Cache-Control": "no-store"},
        )
    return await handler(request)


async def handle_auth_status(request: web.Request) -> web.Response:
    if not auth_enabled():
        return web.json_response({
            "auth_enabled": False,
            "authenticated": True,
            "user": None,
            "expires_at": None,
            "session_days": 0,
        })
    session = current_session(request)
    return web.json_response({
        "auth_enabled": True,
        "authenticated": bool(session),
        "user": session.get("sub") if session else None,
        "expires_at": None if not session or session.get("basic") else session.get("exp"),
        "session_days": session_days(),
    })


async def handle_auth_login(request: web.Request) -> web.Response:
    if not same_origin_request(request):
        return web.json_response(
            {"error": "invalid_origin", "message": "Cross-site login is not allowed."},
            status=403,
            headers={"Cache-Control": "no-store"},
        )
    if not auth_enabled():
        return web.json_response({"ok": True, "authenticated": True, "user": None})
    try:
        body = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise web.HTTPBadRequest(reason="Invalid JSON")
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(reason="Invalid JSON")
    # Check and record the attempt without yielding to the event loop, so
    # concurrent wrong-password posts cannot all slip past the limiter.
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    address = client_address(request)
    key = failure_key(address, username)
    if login_rate_limited(key, address):
        return web.json_response(
            {"error": "rate_limited", "message": "Too many attempts. Try again in a few minutes."},
            status=429,
            headers={"Retry-After": str(LOGIN_WINDOW_SECONDS)},
        )
    if not credentials_match(username, password):
        note_login_failure(key, address)
        await asyncio.sleep(0.2)
        return web.json_response(
            {"error": "invalid_credentials", "message": "Incorrect username or password."},
            status=401,
            headers={"Cache-Control": "no-store"},
        )
    _LOGIN_FAILURES.pop(key, None)
    token, expires_at = create_session_token(
        username, version=session_version(request)
    )
    response = web.json_response({
        "ok": True,
        "authenticated": True,
        "user": username,
        "expires_at": expires_at,
        "session_days": session_days(),
    })
    set_session_cookie(response, request, token)
    return response


async def handle_auth_logout(request: web.Request) -> web.Response:
    # Logout is state-changing, so require a same-origin caller and a real
    # session. This stops a cross-site form from clearing the cookie.
    if not same_origin_request(request):
        return web.json_response(
            {"error": "invalid_origin", "message": "Cross-site logout is not allowed."},
            status=403,
            headers={"Cache-Control": "no-store"},
        )
    if auth_enabled() and not current_session(request):
        return web.json_response(
            {"error": "auth_required", "message": "Sign in to continue."},
            status=401,
            headers={"Cache-Control": "no-store"},
        )
    session = current_session(request)
    if session and session.get("basic"):
        return web.json_response(
            {"error": "basic_auth_cached", "message": "Saved browser sign-in details must be removed to sign out."},
            status=409,
            headers={"Cache-Control": "no-store"},
        )
    # Advance the revocation generation so the signed token is useless even if
    # it was copied before the browser dropped the cookie. The increment is
    # atomic so two concurrent sign-outs cannot roll each other back.
    hub = request.app.get("hub")
    store = getattr(hub, "store", None) if hub is not None else None
    if store is None:
        return web.json_response(
            {"error": "storage_unavailable", "message": "Sign-out could not be saved; try again."},
            status=503,
            headers={"Cache-Control": "no-store"},
        )
    try:
        version = store.increment_setting_int("session_version", 1)
    except Exception:  # noqa: BLE001 - never claim success on a failed revocation
        LOG.warning("Could not persist session revocation", exc_info=True)
        return web.json_response(
            {"error": "storage_unavailable", "message": "Sign-out could not be saved; try again."},
            status=503,
            headers={"Cache-Control": "no-store"},
        )
    request.app["session_version"] = version
    response = web.json_response({"ok": True, "authenticated": False})
    response.del_cookie(SESSION_COOKIE, path="/")
    return response


async def add_security_headers(request: web.Request, response: web.StreamResponse) -> None:
    headers = response.headers
    headers.setdefault("Content-Security-Policy", CSP)
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Referrer-Policy", "no-referrer")
    headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    headers.setdefault(
        "Permissions-Policy", "geolocation=(self), camera=(), microphone=()"
    )
    # Direct TLS or a trusted TLS-terminating proxy means the browser is on
    # HTTPS. Plain-HTTP local/dev responses must not force clients to HTTPS.
    if request_is_https(request):
        headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )

    path = request.path
    if path.startswith("/api/") and path != "/api/stream":
        headers["Cache-Control"] = "private, no-store"
    elif path.startswith("/assets/"):
        headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif path == "/sw.js":
        headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    elif path in ("/", "/index.html", "/insights", "/login", "/offline.html"):
        headers["Cache-Control"] = "no-cache"


async def write_sse(resp: web.StreamResponse, payload: dict[str, Any]) -> None:
    await resp.write(f"data: {json.dumps(payload, default=str)}\n\n".encode())


async def handle_index(request: web.Request) -> web.Response:
    return web.FileResponse(STATIC_DIR / "index.html")


async def handle_insights(request: web.Request) -> web.Response:
    # /insights is a client-side route in the React app.
    return web.FileResponse(STATIC_DIR / "index.html")


async def handle_service_worker(request: web.Request) -> web.Response:
    return web.FileResponse(
        STATIC_DIR / "sw.js",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Service-Worker-Allowed": "/",
        },
    )


async def handle_manifest(request: web.Request) -> web.Response:
    return web.FileResponse(
        STATIC_DIR / "manifest.webmanifest",
        headers={"Content-Type": "application/manifest+json"},
    )


async def handle_spa(request: web.Request) -> web.StreamResponse:
    """Serve built assets, falling back to the SPA shell for client-side routes."""
    tail = request.match_info["tail"].lstrip("/")
    if tail == "healthz" or tail.startswith("api/"):
        raise web.HTTPNotFound()
    root = STATIC_DIR.resolve()
    candidate = (root / tail).resolve() if tail else root / "index.html"
    try:
        candidate.relative_to(root)
    except ValueError:
        raise web.HTTPForbidden()
    if candidate.is_file():
        return web.FileResponse(candidate)
    return web.FileResponse(root / "index.html")


async def handle_latest(request: web.Request) -> web.Response:
    return web.json_response(request.app["hub"].snapshot())


async def handle_history(request: web.Request) -> web.Response:
    hub: Hub = request.app["hub"]
    try:
        hours = min(max(float(request.query.get("hours", "24")), 0.02), 720)
        # 168 hours of one-minute readings is ~10,080 rows; allow a small
        # margin so a 7-day fetch is not silently truncated at the newest end.
        limit = min(max(int(request.query.get("limit", "10100")), 1), 10100)
        if not 0.02 <= hours <= 720:  # NaN passes min/max but breaks history()
            raise web.HTTPBadRequest(reason="Invalid hours or limit")
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(reason="Invalid hours or limit")
    rows = hub.store.history(hours, limit)
    return web.json_response({"hours": hours, "count": len(rows), "readings": rows})


async def handle_outdoor(request: web.Request) -> web.Response:
    hub: Hub = request.app["hub"]
    try:
        hours = min(max(float(request.query.get("hours", "24")), 0.5), 168)
        if not 0.5 <= hours <= 168:  # NaN passes min/max but breaks history()
            raise web.HTTPBadRequest(reason="Invalid hours")
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(reason="Invalid hours")
    return web.json_response({
        "location": hub.store.location(),
        "current": hub.store.get_setting("outdoor_current"),
        "wind": hub.store.get_setting("outdoor_wind"),
        "summary_24h": hub.store.outdoor_summary(24),
        "rows": hub.store.outdoor_history(hours),
        "last_fetch": hub.status.get("outdoor_last_fetch"),
        "error": hub.status.get("outdoor_error"),
    })


async def handle_insights_api(request: web.Request) -> web.Response:
    hub: Hub = request.app["hub"]
    return web.json_response({
        "indoor_summary_24h": hub.store.summary(24),
        "indoor_summary_7d": hub.store.summary(168),
        "outdoor_summary_24h": hub.store.outdoor_summary(24),
        "peak_24h": hub.store.peak(24),
        "hourly_pattern": hub.store.hourly_pattern(),
        "total_readings": hub.store.total_count(),
        "first_reading_at": utc_iso(hub.store.first_timestamp()) if hub.store.first_timestamp() else None,
        "latest": hub.store.latest(),
        "location": hub.store.location(),
    })


async def handle_forecast(request: web.Request) -> web.Response:
    """Shadow forecast + its live error scores. Never influences the device."""
    hub: Hub = request.app["hub"]
    return web.json_response({
        "current": hub.forecast,
        "accuracy": hub.store.forecast_accuracy(24),
        "recent": hub.store.recent_forecasts(24),
    })


CONTROL_RATE_WINDOW_SECONDS = 60.0
CONTROL_RATE_MAX = 10
_CONTROL_CALLS: dict[str, list[float]] = {}
_CONTROL_VALIDATION_ERRORS = frozenset({
    "invalid_speed", "invalid_mode", "invalid_power", "invalid_action",
    "invalid_target", "invalid_max_fan_speed", "invalid_policy_version",
    "confirm_required", "auto_power_off_forbidden",
})


def control_rate_limited(address: str, now: float | None = None) -> bool:
    at = time.time() if now is None else float(now)
    cutoff = at - CONTROL_RATE_WINDOW_SECONDS
    calls = [stamp for stamp in _CONTROL_CALLS.get(address, ()) if stamp > cutoff]
    if len(calls) >= CONTROL_RATE_MAX:
        _CONTROL_CALLS[address] = calls
        return True
    calls.append(at)
    _CONTROL_CALLS[address] = calls
    if len(_CONTROL_CALLS) > 4096:
        stale = [
            key for key, stamps in _CONTROL_CALLS.items()
            if not stamps or stamps[-1] <= cutoff
        ]
        for key in stale[:2048]:
            _CONTROL_CALLS.pop(key, None)
    return False


def reset_control_rate_limit() -> None:
    _CONTROL_CALLS.clear()


PUSH_TOKEN_RATE_WINDOW_SECONDS = 60.0
PUSH_TOKEN_RATE_MAX = 20
_PUSH_TOKEN_CALLS: dict[str, list[float]] = {}


def push_token_rate_limited(address: str, now: float | None = None) -> bool:
    """Bound push-token registration churn (e.g. filling MAX_TOKENS)."""
    at = time.time() if now is None else float(now)
    cutoff = at - PUSH_TOKEN_RATE_WINDOW_SECONDS
    calls = [stamp for stamp in _PUSH_TOKEN_CALLS.get(address, ()) if stamp > cutoff]
    if len(calls) >= PUSH_TOKEN_RATE_MAX:
        _PUSH_TOKEN_CALLS[address] = calls
        return True
    calls.append(at)
    _PUSH_TOKEN_CALLS[address] = calls
    if len(_PUSH_TOKEN_CALLS) > 4096:
        stale = [
            key for key, stamps in _PUSH_TOKEN_CALLS.items()
            if not stamps or stamps[-1] <= cutoff
        ]
        for key in stale[:2048]:
            _PUSH_TOKEN_CALLS.pop(key, None)
    return False


def reset_push_token_rate_limit() -> None:
    _PUSH_TOKEN_CALLS.clear()


def control_result_response(result: dict[str, Any]) -> web.Response:
    if result.get("ok"):
        status = 200
    else:
        error = str(result.get("error") or "")
        if error in ("cooldown", "rate_limit"):
            status = 429
        elif error in _CONTROL_VALIDATION_ERRORS:
            status = 400
        elif result.get("result") == "error":
            status = 502
        else:
            status = 409
    headers = {"Retry-After": str(int(CONTROL_RATE_WINDOW_SECONDS))} if status == 429 else None
    return web.json_response(result, status=status, headers=headers)


def _control_controller(request: web.Request) -> Controller | None:
    hub = request.app.get("hub")
    controller = getattr(hub, "controller", None) if hub is not None else None
    return controller if isinstance(controller, Controller) or hasattr(controller, "snapshot") else None


async def _control_post(request: web.Request) -> tuple[Any, dict[str, Any] | None, web.Response | None]:
    if not same_origin_request(request):
        return None, None, web.json_response(
            {"ok": False, "result": "rejected", "error": "invalid_origin"},
            status=403,
        )
    if control_rate_limited(client_address(request)):
        return None, None, web.json_response(
            {"ok": False, "result": "rejected", "error": "rate_limited"},
            status=429,
            headers={"Retry-After": str(int(CONTROL_RATE_WINDOW_SECONDS))},
        )
    try:
        content_type = request.content_type
    except ValueError:
        content_type = ""
    if content_type != "application/json":
        return None, None, web.json_response(
            {"ok": False, "result": "rejected", "error": "invalid_content_type"},
            status=415,
        )
    try:
        body = await request.json()
    except (ValueError, json.JSONDecodeError):
        return None, None, web.json_response(
            {"ok": False, "result": "rejected", "error": "invalid_json"},
            status=400,
        )
    if not isinstance(body, dict):
        return None, None, web.json_response(
            {"ok": False, "result": "rejected", "error": "invalid_json"},
            status=400,
        )
    controller = _control_controller(request)
    if controller is None:
        return None, None, web.json_response(
            {"ok": False, "result": "rejected", "error": "control_unavailable"},
            status=503,
        )
    return controller, body, None


async def handle_control_get(request: web.Request) -> web.Response:
    controller = _control_controller(request)
    if controller is None:
        return web.json_response({"error": "control_unavailable"}, status=503)
    return web.json_response(controller.snapshot())


async def handle_control_log(request: web.Request) -> web.Response:
    hub: Hub = request.app["hub"]
    try:
        hours = min(max(float(request.query.get("hours", "24")), 0.1), 720.0)
        limit = min(max(int(request.query.get("limit", "500")), 1), 5000)
        if not 0.1 <= hours <= 720.0:
            raise web.HTTPBadRequest(reason="Invalid hours or limit")
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(reason="Invalid hours or limit")
    rows = hub.store.recent_control_log(hours, limit)
    return web.json_response({"hours": hours, "count": len(rows), "rows": rows})


async def handle_control_fan(request: web.Request) -> web.Response:
    controller, body, error = await _control_post(request)
    if error is not None:
        return error
    result = await controller.command(
        "fan", body.get("speed"), actor="user", reason="api_fan"
    )
    return control_result_response(result)


async def handle_control_mode(request: web.Request) -> web.Response:
    controller, body, error = await _control_post(request)
    if error is not None:
        return error
    result = await controller.set_control_mode(body.get("mode"))
    return control_result_response(result)


async def handle_control_target(request: web.Request) -> web.Response:
    controller, body, error = await _control_post(request)
    if error is not None:
        return error
    result = await controller.set_target(
        body.get("target_pm25"),
        max_fan_speed=body.get("max_fan_speed"),
        policy_version=body.get("policy_version"),
    )
    return control_result_response(result)


async def handle_control_policy(request: web.Request) -> web.Response:
    controller, body, error = await _control_post(request)
    if error is not None:
        return error
    result = await controller.set_policy(body.get("policy_version"))
    return control_result_response(result)


async def handle_control_power(request: web.Request) -> web.Response:
    controller, body, error = await _control_post(request)
    if error is not None:
        return error
    result = await controller.command(
        "power",
        body.get("on"),
        actor="user",
        reason="api_power",
        confirm=body.get("confirm") is True,
    )
    return control_result_response(result)


async def handle_hypothesis(request: web.Request) -> web.Response:
    """Night Air Lab: timing evidence for the post-sunset infiltration theory."""
    hub: Hub = request.app["hub"]
    try:
        hours = min(max(float(request.query.get("hours", "48")), 6), 168)
        if not 6 <= hours <= 168:  # rejects NaN, which slips past min/max
            raise web.HTTPBadRequest(reason="Invalid hours")
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(reason="Invalid hours")
    return web.json_response(night_air.analyze(
        hub.store.history(hours, 10100),
        hub.store.outdoor_history(hours),
        hub.store.weather_history(hours),
        hub.store.location(),
        hours,
    ))


async def handle_location_get(request: web.Request) -> web.Response:
    return web.json_response({"location": request.app["hub"].store.location()})


async def handle_geocode(request: web.Request) -> web.Response:
    query = request.query.get("q", "").strip()
    if not query:
        raise web.HTTPBadRequest(reason="q is required")
    params = {"name": query, "count": 8, "language": "en", "format": "json"}
    try:
        async with request.app["outdoor_session"].get(
            GEOCODING_URL, params=params, timeout=ClientTimeout(total=15)
        ) as resp:
            resp.raise_for_status()
            data = await resp.json()
        results = [
            {
                "name": r.get("name"), "admin1": r.get("admin1"), "country": r.get("country"),
                "latitude": r.get("latitude"), "longitude": r.get("longitude"),
            }
            for r in data.get("results", [])
        ]
        return web.json_response({"results": results})
    except Exception as exc:  # noqa: BLE001
        return web.json_response({"results": [], "error": str(exc)}, status=502)


async def handle_location_post(request: web.Request) -> web.Response:
    hub: Hub = request.app["hub"]
    try:
        body = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise web.HTTPBadRequest(reason="Invalid JSON")
    try:
        name = str(body.get("name") or "My location").strip()[:120]
        lat = float(body["latitude"])
        lon = float(body["longitude"])
    except (KeyError, TypeError, ValueError):
        raise web.HTTPBadRequest(reason="latitude and longitude are required")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise web.HTTPBadRequest(reason="Coordinates out of range")
    loc = hub.store.set_location(name, lat, lon)
    # The shadow forecast is fitted and scored from indoor readings only, so
    # changing the outdoor data location does not invalidate it.
    await fetch_outdoor(hub, request.app["outdoor_session"], loc)
    return web.json_response({"ok": True, "location": loc})


async def handle_export(request: web.Request) -> web.Response:
    rows = request.app["hub"].store.export_rows()
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=[
        "time", "indoor_pm25", "outdoor_pm25", "outdoor_us_aqi", "avg_pm25",
        "sample_count", "source", "is_on", "fan_speed", "mode", "child_lock", "filter_life",
    ], extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        row["time"] = utc_iso(row["minute"])
        writer.writerow(row)
    return web.Response(
        text=out.getvalue(), content_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="aqi-readings.csv"'},
    )


async def handle_stream(request: web.Request) -> web.StreamResponse:
    hub: Hub = request.app["hub"]
    resp = web.StreamResponse(headers={
        "Content-Type": "text/event-stream", "Cache-Control": "no-cache, no-transform",
        "Connection": "keep-alive", "X-Accel-Buffering": "no",
    })
    await resp.prepare(request)
    # Sign-out may happen between middleware auth and this first snapshot.
    if not stream_session_active(request):
        await write_sse(resp, {"type": "session_expired"})
        return resp
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
    hub.subscribers.add(queue)
    try:
        # Hub.snapshot() already has a top-level `latest` row, which is the
        # shape useLive.absorb reads to compute readingAt and clear stale
        # markers. Keep the snapshot fields at the top level.
        await write_sse(resp, {"type": "snapshot", **hub.snapshot()})
        while True:
            # auth_middleware authenticates only when the stream is opened.
            # Revalidate on every iteration (at least every 15 s) so sign-out
            # revocation and token expiry also close streams already open.
            if not stream_session_active(request):
                await write_sse(resp, {"type": "session_expired"})
                break
            try:
                message = await asyncio.wait_for(queue.get(), timeout=15)
            except TimeoutError:
                message = {"type": "ping", "ts": utc_iso()}
            # The session may have been revoked while we waited on the queue;
            # never deliver another private reading after that point.
            if not stream_session_active(request):
                await write_sse(resp, {"type": "session_expired"})
                break
            await write_sse(resp, message)
    except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError, OSError):
        pass
    finally:
        hub.subscribers.discard(queue)
    return resp


async def handle_health(request: web.Request) -> web.Response:
    health = request.app["hub"].health()
    return web.json_response(health, status=200 if health["readings"] > 0 else 503)


# --------------------------------------------------------------------------- #
# Native mobile API (bearer token, compact snapshot, Expo push registration)
# --------------------------------------------------------------------------- #


def mobile_auth(request: web.Request) -> dict[str, Any] | None:
    """Authenticate a native client using a signed mobile bearer token.

    Sign-out advances ``session_version``, which invalidates every issued mobile
    token immediately, just as it does for browser cookie sessions.
    """
    if not auth_enabled():
        return {"sub": None, "mobile": True}
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Bearer "):
        payload = verify_session_token(
            authorization[7:].strip(), min_version=session_version(request)
        )
        if (
            payload
            and payload.get("kind") == "mobile"
            and payload.get("sub") == os.getenv("AQI_USERNAME")
        ):
            return payload
        return None
    if authorization.startswith("Basic "):
        return current_session(request)
    return None


def require_mobile_auth(request: web.Request) -> tuple[dict[str, Any] | None, web.Response | None]:
    session = mobile_auth(request)
    if session is None:
        return None, web.json_response(
            {"error": "auth_required", "message": "Sign in again to continue."},
            status=401,
            headers={"Cache-Control": "no-store"},
        )
    # Native clients are not browsers; a missing Origin is expected. Explicitly
    # reject a browser-style cross-site Origin so a mobile endpoint cannot be
    # used as a CSRF target from a web page.
    origin = request.headers.get("Origin")
    if origin and not same_origin_request(request):
        return None, web.json_response(
            {"error": "invalid_origin", "message": "Cross-site requests are not allowed."},
            status=403,
            headers={"Cache-Control": "no-store"},
        )
    return session, None


async def _mobile_json_body(request: web.Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except (ValueError, json.JSONDecodeError):
        return None
    return body if isinstance(body, dict) else None


async def handle_mobile_login(request: web.Request) -> web.Response:
    if auth_enabled() and not same_origin_request(request):
        return web.json_response(
            {"error": "invalid_origin", "message": "Cross-site login is not allowed."},
            status=403,
            headers={"Cache-Control": "no-store"},
        )
    if not auth_enabled():
        return web.json_response({
            "ok": True, "authenticated": True, "user": None,
        })
    body = await _mobile_json_body(request)
    if body is None:
        raise web.HTTPBadRequest(reason="Invalid JSON")
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    address = client_address(request)
    key = failure_key(address, username)
    if login_rate_limited(key, address):
        return web.json_response(
            {"error": "rate_limited", "message": "Too many attempts. Try again in a few minutes."},
            status=429,
            headers={"Retry-After": str(LOGIN_WINDOW_SECONDS)},
        )
    if not credentials_match(username, password):
        note_login_failure(key, address)
        await asyncio.sleep(0.2)
        return web.json_response(
            {"error": "invalid_credentials", "message": "Incorrect username or password."},
            status=401,
            headers={"Cache-Control": "no-store"},
        )
    _LOGIN_FAILURES.pop(key, None)
    token, expires_at = create_session_token(
        username, version=session_version(request), kind="mobile"
    )
    return web.json_response({
        "ok": True, "authenticated": True, "user": username,
        "token": token, "expires_at": expires_at, "session_days": session_days(),
    }, headers={"Cache-Control": "no-store"})


async def handle_mobile_logout(request: web.Request) -> web.Response:
    _session, error = require_mobile_auth(request)
    if error is not None:
        return error
    if auth_enabled():
        hub: Hub = request.app["hub"]
        # session_version() reads through the store on every check, so advancing
        # it here revokes all mobile bearer tokens immediately.
        hub.store.increment_setting_int("session_version", 1)
    return web.json_response({"ok": True, "authenticated": False})


async def handle_mobile_snapshot(request: web.Request) -> web.Response:
    _session, error = require_mobile_auth(request)
    if error is not None:
        return error
    return web.json_response(
        push_service.build_snapshot(request.app["hub"]),
        headers={"Cache-Control": "no-store"},
    )


def _valid_push_token(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    token = value.strip()
    if len(token) < 20 or len(token) > 256 or not token.startswith("ExponentPushToken["):
        return None
    return token


async def handle_mobile_push_register(request: web.Request) -> web.Response:
    _session, error = require_mobile_auth(request)
    if error is not None:
        return error
    if push_token_rate_limited(client_address(request)):
        return web.json_response(
            {"error": "rate_limited", "message": "Too many requests. Try again shortly."},
            status=429,
            headers={"Retry-After": str(int(PUSH_TOKEN_RATE_WINDOW_SECONDS))},
        )
    body = await _mobile_json_body(request)
    token = _valid_push_token((body or {}).get("token"))
    if token is None:
        return web.json_response({"error": "invalid_token"}, status=400)
    store: Store = request.app["hub"].store
    if store.push_token_count() >= push_service.MAX_TOKENS and not store.conn.execute(
        "SELECT 1 FROM push_tokens WHERE token = ?", (token,)
    ).fetchone():
        return web.json_response({"error": "token_limit_reached"}, status=429)
    platform = str((body or {}).get("platform") or "android").lower()
    if platform not in ("android", "ios"):
        platform = "android"
    count = store.register_push_token(
        token,
        platform=platform,
        device_name=(body or {}).get("device_name"),
        live_notification=(body or {}).get("live_notification") is True,
        widget_enabled=(body or {}).get("widget_enabled") is True,
    )
    # A freshly registered device should not receive the current band as an
    # immediate alert; start its baseline at the latest reading.
    if store.get_setting("push_state") is None and request.app["hub"].store.latest():
        snapshot = push_service.build_snapshot(request.app["hub"])
        store.set_setting("push_state", {
            "aqi": snapshot["aqi"], "band": snapshot["band"], "at": time.time()
        })
    return web.json_response({"ok": True, "tokens": count})


async def handle_mobile_push_unregister(request: web.Request) -> web.Response:
    _session, error = require_mobile_auth(request)
    if error is not None:
        return error
    if push_token_rate_limited(client_address(request)):
        return web.json_response(
            {"error": "rate_limited", "message": "Too many requests. Try again shortly."},
            status=429,
            headers={"Retry-After": str(int(PUSH_TOKEN_RATE_WINDOW_SECONDS))},
        )
    body = await _mobile_json_body(request)
    token = _valid_push_token((body or {}).get("token") or request.query.get("token"))
    if token is None:
        return web.json_response({"error": "invalid_token"}, status=400)
    count = request.app["hub"].store.unregister_push_token(token)
    return web.json_response({"ok": True, "tokens": count})


async def handle_mobile_push_status(request: web.Request) -> web.Response:
    _session, error = require_mobile_auth(request)
    if error is not None:
        return error
    store: Store = request.app["hub"].store
    return web.json_response({
        "thresholds": push_service.push_thresholds(store),
        "cooldown_seconds": push_service.ALERT_COOLDOWN_SECONDS,
        "refresh_interval_seconds": push_service.REFRESH_MIN_INTERVAL_SECONDS,
        "registered_tokens": store.push_token_count(),
    })


async def handle_mobile_push_thresholds(request: web.Request) -> web.Response:
    _session, error = require_mobile_auth(request)
    if error is not None:
        return error
    body = await _mobile_json_body(request)
    try:
        values = push_service.set_push_thresholds(
            request.app["hub"].store, (body or {}).get("thresholds")
        )
    except ValueError as exc:
        return web.json_response({"error": "invalid_thresholds", "message": str(exc)}, status=400)
    return web.json_response({"ok": True, "thresholds": values})


def ensure_session_secret(store: Store) -> None:
    """Resolve a stable, high-entropy cookie signing key.

    An explicit ``AQI_SESSION_SECRET`` wins. Otherwise a random key is created
    once and stored in the database, so sessions survive container restarts
    without ever deriving the key from the login password.
    """
    if os.getenv("AQI_SESSION_SECRET"):
        return
    secret = store.get_setting("session_secret")
    if not isinstance(secret, str) or len(secret) < 32:
        # Two workers starting against the same volume must agree on one key:
        # claim it under a write lock and re-read before generating a new one.
        with store.conn:
            store.conn.execute("BEGIN IMMEDIATE")
            row = store.conn.execute(
                "SELECT value FROM settings WHERE key = 'session_secret'"
            ).fetchone()
            if row is not None:
                try:
                    candidate = json.loads(row[0])
                except (json.JSONDecodeError, TypeError):
                    candidate = None
                if isinstance(candidate, str) and len(candidate) >= 32:
                    secret = candidate
            if not isinstance(secret, str) or len(secret) < 32:
                secret = secrets.token_urlsafe(48)
                store.set_setting("session_secret", secret)
                LOG.info("Generated a persistent session signing key")
    os.environ["AQI_SESSION_SECRET"] = secret


async def on_startup(app: web.Application) -> None:
    store = Store(DB_PATH)
    hub = Hub(store)
    controller = Controller(hub, store)
    hub.controller = controller
    app["hub"] = hub
    app["controller"] = controller
    try:
        app["session_version"] = int(store.get_setting("session_version", 0) or 0)
    except (TypeError, ValueError):
        app["session_version"] = 0
    ensure_session_secret(store)
    stop = asyncio.Event()
    app["stop"] = stop
    app["outdoor_session"] = ClientSession(trust_env=True)
    app["collector"] = asyncio.create_task(supervisor(hub, stop))
    app["outdoor_task"] = asyncio.create_task(outdoor_loop(hub, app["outdoor_session"], stop))
    app["control_task"] = asyncio.create_task(control_loop(controller, stop))
    app["push_task"] = asyncio.create_task(
        push_service.push_loop(hub, app["outdoor_session"], stop)
    )
    LOG.info("Store ready at %s; dashboard on port %s", DB_PATH, PORT)


async def on_cleanup(app: web.Application) -> None:
    app["stop"].set()
    for key in ("collector", "outdoor_task", "control_task", "push_task"):
        task: asyncio.Task[Any] | None = app.get(key)
        if task is None:
            continue
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    await app["outdoor_session"].close()
    app["hub"].store.close()


def build_app() -> web.Application:
    app = web.Application(middlewares=[auth_middleware])
    app.on_response_prepare.append(add_security_headers)
    app.router.add_get("/", handle_index)
    app.router.add_get("/insights", handle_insights)
    app.router.add_get("/sw.js", handle_service_worker)
    app.router.add_get("/manifest.webmanifest", handle_manifest)
    app.router.add_get("/api/auth/status", handle_auth_status)
    app.router.add_post("/api/auth/login", handle_auth_login)
    app.router.add_post("/api/auth/logout", handle_auth_logout)
    app.router.add_get("/api/latest", handle_latest)
    app.router.add_get("/api/history", handle_history)
    app.router.add_get("/api/outdoor", handle_outdoor)
    app.router.add_get("/api/insights", handle_insights_api)
    app.router.add_get("/api/forecast", handle_forecast)
    app.router.add_get("/api/control", handle_control_get)
    app.router.add_get("/api/control/log", handle_control_log)
    app.router.add_post("/api/control/fan", handle_control_fan)
    app.router.add_post("/api/control/mode", handle_control_mode)
    app.router.add_post("/api/control/target", handle_control_target)
    app.router.add_post("/api/control/policy", handle_control_policy)
    app.router.add_post("/api/control/power", handle_control_power)
    app.router.add_get("/api/hypothesis", handle_hypothesis)
    app.router.add_get("/api/location", handle_location_get)
    app.router.add_post("/api/location", handle_location_post)
    app.router.add_get("/api/geocode", handle_geocode)
    app.router.add_get("/api/export.csv", handle_export)
    app.router.add_get("/api/stream", handle_stream)
    app.router.add_post("/api/mobile/login", handle_mobile_login)
    app.router.add_post("/api/mobile/logout", handle_mobile_logout)
    app.router.add_get("/api/mobile/snapshot", handle_mobile_snapshot)
    app.router.add_post("/api/mobile/push-token", handle_mobile_push_register)
    app.router.add_delete("/api/mobile/push-token", handle_mobile_push_unregister)
    app.router.add_get("/api/mobile/push/status", handle_mobile_push_status)
    app.router.add_post("/api/mobile/push/thresholds", handle_mobile_push_thresholds)
    app.router.add_get("/healthz", handle_health)
    app.router.add_get("/{tail:.*}", handle_spa)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


if __name__ == "__main__":
    web.run_app(build_app(), host="0.0.0.0", port=PORT, print=None)

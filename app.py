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
import base64
import csv
import hmac
import io
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import ClientSession, ClientTimeout, web
from qubopy import QuboAuth, QuboClient, QuboMqttEvent, QuboMqttListener
from qubopy.devices import QuboAirPurifier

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
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"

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
"""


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


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=10000")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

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
                sample_count, source, is_on, fan_speed, mode, child_lock, filter_life
            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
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
                filter_life = COALESCE(excluded.filter_life, readings.filter_life)
            """,
            (
                minute, utc_iso(ts), pm25, pm25, pm25, pm25, source,
                self._flag(state.get("is_on")), state.get("fan_speed"), state.get("mode"),
                self._flag(state.get("child_lock")), state.get("filter_life"),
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
        self.conn.execute(
            """
            UPDATE readings SET recorded_at = ?, source = ?,
                is_on = COALESCE(?, is_on), fan_speed = COALESCE(?, fan_speed),
                mode = COALESCE(?, mode), child_lock = COALESCE(?, child_lock),
                filter_life = COALESCE(?, filter_life)
            WHERE minute = ?
            """,
            (
                utc_iso(ts), state.get("source", "rest"),
                self._flag(state.get("is_on")), state.get("fan_speed"), state.get("mode"),
                self._flag(state.get("child_lock")), state.get("filter_life"), minute_key(ts),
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

    def location(self) -> dict[str, Any] | None:
        return self.get_setting("location")

    def set_location(self, name: str, lat: float, lon: float) -> dict[str, Any]:
        loc = {"name": name, "latitude": round(lat, 6), "longitude": round(lon, 6)}
        self.set_setting("location", loc)
        self.conn.execute("DELETE FROM outdoor")
        self.set_setting("outdoor_current", None)
        self.conn.commit()
        return loc

    def upsert_outdoor(self, hour: int, pm25: float | None, us_aqi: float | None, pm10: float | None) -> None:
        self.conn.execute(
            "INSERT INTO outdoor(hour, pm25, us_aqi, pm10, fetched_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(hour) DO UPDATE SET pm25 = excluded.pm25, us_aqi = excluded.us_aqi, "
            "pm10 = excluded.pm10, fetched_at = excluded.fetched_at",
            (hour, pm25, us_aqi, pm10, utc_iso()),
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
        self.status: dict[str, Any] = {
            "mqtt": "connecting", "subscribed": False, "last_event_at": None,
            "last_refresh_at": None, "last_error": None, "started_at": utc_iso(),
        }

    def publish(self, message: dict[str, Any]) -> None:
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    def add_reading(self, pm25: int, source: str, state: dict[str, Any]) -> dict[str, Any]:
        row = self.store.record(pm25, source, state)
        self.status["last_event_at"] = utc_iso()
        self.publish({"type": "reading", "data": row, "status": self.snapshot()})
        return row

    def update_state(self, state: dict[str, Any]) -> None:
        self.store.update_state(state)
        self.publish({"type": "state", "data": self.store.latest(), "status": self.snapshot()})

    def snapshot(self) -> dict[str, Any]:
        return {
            **self.status,
            "latest": self.store.latest(),
            "summary_24h": self.store.summary(24),
            "location": self.store.location(),
            "outdoor_current": self.store.get_setting("outdoor_current"),
        }

    def health(self) -> dict[str, Any]:
        return {
            "ok": self.status["mqtt"] == "connected",
            "mqtt": self.status["mqtt"],
            "subscribed": self.status["subscribed"],
            "last_event_at": self.status["last_event_at"],
            "last_error": self.status["last_error"],
            "readings": self.store.summary(24)["total"],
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
    return {
        "is_on": purifier.is_on, "fan_speed": purifier.fan_speed, "mode": purifier.mode,
        "child_lock": purifier.is_child_lock_on, "filter_life": purifier.filter_life_percent,
    }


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
            pm25 = purifier.pm25
            if pm25 is not None and not hub.store.has_minute():
                hub.add_reading(pm25, "rest", state)
            else:
                hub.update_state(state)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Minute state refresh failed: %s", exc)
            hub.status["last_error"] = str(exc)


async def run_collector(hub: Hub, stop: asyncio.Event) -> None:
    auth = make_auth()
    async with QuboClient(auth) as client:
        devices = await client.get_all_devices()
        purifier = next((d for d in devices if isinstance(d, QuboAirPurifier) and d.device_id == DEVICE_UUID), None)
        if purifier is None:
            purifier = next((d for d in devices if isinstance(d, QuboAirPurifier)), None)
        if purifier is None:
            raise RuntimeError("No Qubo air purifier found on this account")
        await purifier.refresh()
        LOG.info("Tracking %s (%s), unit=%s", purifier.name, purifier.device_id, purifier.unit_id)
        initial = purifier.pm25
        if initial is not None and not hub.store.has_minute():
            hub.add_reading(initial, "startup", device_state(purifier))

        async def on_event(event: QuboMqttEvent) -> None:
            pm25 = parse_pm25(event.parameters) or parse_pm25(event.raw_payload)
            if pm25 is not None:
                hub.add_reading(pm25, "mqtt", {"source": "mqtt"})

        listener = QuboMqttListener(
            client, unit_uuid=purifier.unit_id,
            on_auth_failure=lambda: hub.status.update({"mqtt": "auth_failed", "last_error": "MQTT credentials rejected"}),
        )
        listener.add_event_listener(on_event, device_uuid=purifier.device_id, service="aqiStatus")
        async with listener:
            subscribed = await listener.wait_subscribed(timeout=10)
            hub.status.update({"mqtt": "connected", "subscribed": subscribed, "last_error": None})
            LOG.info("MQTT connected (subscribed=%s)", subscribed)
            await asyncio.gather(
                refresh_loop(hub, listener, purifier, stop),
                minute_loop(hub, purifier, stop),
                stop.wait(),
            )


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


async def fetch_outdoor(hub: Hub, session: web.ClientSession, loc: dict[str, Any]) -> bool:
    params = {
        "latitude": loc["latitude"], "longitude": loc["longitude"],
        "current": "pm2_5,us_aqi,pm10", "hourly": "pm2_5,us_aqi",
        "past_hours": "48", "forecast_hours": "1", "timeformat": "unixtime", "timezone": "UTC",
    }
    try:
        async with session.get(OPENMETEO_URL, params=params, timeout=ClientTimeout(total=25)) as resp:
            resp.raise_for_status()
            data = await resp.json()
        hourly = data.get("hourly") or {}
        times = hourly.get("time") or []
        for i, ts in enumerate(times):
            hour = int(ts) // 3600 * 3600
            if hour < time.time() - 49 * 3600:
                continue
            hub.store.upsert_outdoor(
                hour,
                (hourly.get("pm2_5") or [None] * len(times))[i],
                (hourly.get("us_aqi") or [None] * len(times))[i],
                (hourly.get("pm10") or [None] * len(times))[i],
            )
        current = data.get("current")
        if current:
            hub.store.set_setting("outdoor_current", {
                "pm25": current.get("pm2_5"), "us_aqi": current.get("us_aqi"),
                "pm10": current.get("pm10"), "time": current.get("time"), "fetched_at": utc_iso(),
            })
        hub.status["outdoor_last_fetch"] = utc_iso()
        LOG.info("Outdoor data refreshed for %s", loc.get("name"))
        hub.publish({"type": "outdoor", "status": hub.snapshot()})
        return True
    except Exception as exc:  # noqa: BLE001
        hub.status["outdoor_error"] = str(exc)
        LOG.warning("Open-Meteo fetch failed: %s", exc)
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


@web.middleware
async def basic_auth(request: web.Request, handler: Any) -> web.StreamResponse:
    user = os.getenv("AQI_USERNAME")
    password = os.getenv("AQI_PASSWORD")
    if not user or not password:
        return await handler(request)
    header = request.headers.get("Authorization", "")
    if header.startswith("Basic "):
        try:
            decoded = base64.b64decode(header[6:]).decode("utf-8")
            supplied_user, _, supplied_pass = decoded.partition(":")
            if hmac.compare_digest(supplied_user, user) and hmac.compare_digest(supplied_pass, password):
                return await handler(request)
        except (ValueError, UnicodeDecodeError):
            pass
    raise web.HTTPUnauthorized(
        headers={"WWW-Authenticate": 'Basic realm="AQI Insights", charset="UTF-8"'},
        text="Authentication required",
    )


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
        limit = min(max(int(request.query.get("limit", "10000")), 1), 10000)
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(reason="Invalid hours or limit")
    rows = hub.store.history(hours, limit)
    return web.json_response({"hours": hours, "count": len(rows), "readings": rows})


async def handle_outdoor(request: web.Request) -> web.Response:
    hub: Hub = request.app["hub"]
    try:
        hours = min(max(float(request.query.get("hours", "24")), 0.5), 168)
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(reason="Invalid hours")
    return web.json_response({
        "location": hub.store.location(),
        "current": hub.store.get_setting("outdoor_current"),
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
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
    hub.subscribers.add(queue)
    try:
        await write_sse(resp, {"type": "snapshot", **hub.snapshot()})
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), timeout=15)
            except TimeoutError:
                message = {"type": "ping", "ts": utc_iso()}
            await write_sse(resp, message)
    except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError, OSError):
        pass
    finally:
        hub.subscribers.discard(queue)
    return resp


async def handle_health(request: web.Request) -> web.Response:
    health = request.app["hub"].health()
    return web.json_response(health, status=200 if health["readings"] > 0 else 503)


async def on_startup(app: web.Application) -> None:
    store = Store(DB_PATH)
    hub = Hub(store)
    app["hub"] = hub
    stop = asyncio.Event()
    app["stop"] = stop
    app["outdoor_session"] = ClientSession(trust_env=True)
    app["collector"] = asyncio.create_task(supervisor(hub, stop))
    app["outdoor_task"] = asyncio.create_task(outdoor_loop(hub, app["outdoor_session"], stop))
    LOG.info("Store ready at %s; dashboard on port %s", DB_PATH, PORT)


async def on_cleanup(app: web.Application) -> None:
    app["stop"].set()
    for key in ("collector", "outdoor_task"):
        task: asyncio.Task[Any] = app[key]
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    await app["outdoor_session"].close()
    app["hub"].store.close()


def build_app() -> web.Application:
    app = web.Application(middlewares=[basic_auth])
    app.router.add_get("/", handle_index)
    app.router.add_get("/insights", handle_insights)
    app.router.add_get("/sw.js", handle_service_worker)
    app.router.add_get("/manifest.webmanifest", handle_manifest)
    app.router.add_get("/api/latest", handle_latest)
    app.router.add_get("/api/history", handle_history)
    app.router.add_get("/api/outdoor", handle_outdoor)
    app.router.add_get("/api/insights", handle_insights_api)
    app.router.add_get("/api/location", handle_location_get)
    app.router.add_post("/api/location", handle_location_post)
    app.router.add_get("/api/geocode", handle_geocode)
    app.router.add_get("/api/export.csv", handle_export)
    app.router.add_get("/api/stream", handle_stream)
    app.router.add_get("/healthz", handle_health)
    app.router.add_get("/{tail:.*}", handle_spa)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


if __name__ == "__main__":
    web.run_app(build_app(), host="0.0.0.0", port=PORT, print=None)

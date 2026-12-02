"""Live Qubo air-purifier feed, per-minute SQLite recorder, and web dashboard.

Environment variables:
    QUBO_ACCESS_TOKEN    JWT access token from ~/.qubopy_session.json
    QUBO_REFRESH_TOKEN   Long-lived refresh token
    QUBO_USER_UUID       Qubo account UUID
    QUBO_DEVICE_UUID     Air purifier device UUID (optional, auto-detected)
    DB_PATH              SQLite database path (default: /data/aqi.sqlite3)
    PORT                 HTTP port (default: 3000)
    REFRESH_INTERVAL     Seconds between aqiRefresh MQTT commands (default: 30)
    LOG_LEVEL            Python log level (default: INFO)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import web
from qubopy import QuboAuth, QuboClient, QuboMqttEvent, QuboMqttListener
from qubopy.devices import QuboAirPurifier

LOG = logging.getLogger("aqi")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)

DEVICE_UUID = os.getenv("QUBO_DEVICE_UUID", "af6e6d02-403e-4548-8750-98db24069f9e")
DB_PATH = Path(os.getenv("DB_PATH", "/data/aqi.sqlite3"))
STATIC_DIR = Path(__file__).parent / "static"
PORT = int(os.getenv("PORT", "3000"))
REFRESH_INTERVAL = max(10, int(os.getenv("REFRESH_INTERVAL", "30")))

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
"""


def utc_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).isoformat()


def minute_key(ts: float | None = None) -> int:
    return int((ts if ts is not None else time.time()) // 60) * 60


def parse_pm25(params: Any) -> int | None:
    """Extract PM2.5 from an aqiStatus event payload."""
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
    """Thread-confined (event-loop thread) SQLite store for minute readings."""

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

    def record(
        self,
        pm25: int,
        source: str,
        state: dict[str, Any],
        ts: float | None = None,
    ) -> dict[str, Any]:
        minute = minute_key(ts)
        now = utc_iso(ts)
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
                minute,
                now,
                pm25,
                pm25,
                pm25,
                pm25,
                source,
                self._flag(state.get("is_on")),
                state.get("fan_speed"),
                state.get("mode"),
                self._flag(state.get("child_lock")),
                state.get("filter_life"),
            ),
        )
        self.conn.commit()
        return self._row(
            self.conn.execute("SELECT * FROM readings WHERE minute = ?", (minute,)).fetchone()
        )  # type: ignore[return-value]

    @staticmethod
    def _flag(value: Any) -> int | None:
        if value is None:
            return None
        return 1 if value else 0

    def has_minute(self, ts: float | None = None) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM readings WHERE minute = ?", (minute_key(ts),)
            ).fetchone()
            is not None
        )

    def update_state(self, state: dict[str, Any], ts: float | None = None) -> None:
        self.conn.execute(
            """
            UPDATE readings SET
                recorded_at = ?, source = ?,
                is_on = COALESCE(?, is_on),
                fan_speed = COALESCE(?, fan_speed),
                mode = COALESCE(?, mode),
                child_lock = COALESCE(?, child_lock),
                filter_life = COALESCE(?, filter_life)
            WHERE minute = ?
            """,
            (
                utc_iso(ts),
                state.get("source", "rest"),
                self._flag(state.get("is_on")),
                state.get("fan_speed"),
                state.get("mode"),
                self._flag(state.get("child_lock")),
                state.get("filter_life"),
                minute_key(ts),
            ),
        )
        self.conn.commit()

    def latest(self) -> dict[str, Any] | None:
        return self._row(
            self.conn.execute("SELECT * FROM readings ORDER BY minute DESC LIMIT 1").fetchone()
        )

    def history(self, hours: float, limit: int = 5000) -> list[dict[str, Any]]:
        since = int(time.time() - hours * 3600)
        rows = self.conn.execute(
            "SELECT * FROM readings WHERE minute >= ? ORDER BY minute ASC LIMIT ?",
            (since, limit),
        ).fetchall()
        return [self._row(row) for row in rows]  # type: ignore[misc]

    def summary(self, hours: float = 24) -> dict[str, Any]:
        since = int(time.time() - hours * 3600)
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total, AVG(pm25) AS avg_pm25,
                   MIN(pm25) AS min_pm25, MAX(pm25) AS max_pm25
            FROM readings WHERE minute >= ?
            """,
            (since,),
        ).fetchone()
        return {
            "total": row["total"],
            "avg_pm25": round(row["avg_pm25"], 1) if row["avg_pm25"] is not None else None,
            "min_pm25": row["min_pm25"],
            "max_pm25": row["max_pm25"],
        }


class Hub:
    """Shared state between the MQTT collector and the HTTP layer."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self.status: dict[str, Any] = {
            "mqtt": "connecting",
            "subscribed": False,
            "last_event_at": None,
            "last_refresh_at": None,
            "last_error": None,
            "started_at": utc_iso(),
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
        latest = self.store.latest()
        self.publish({"type": "state", "data": latest, "status": self.snapshot()})

    def snapshot(self) -> dict[str, Any]:
        return {
            **self.status,
            "latest": self.store.latest(),
            "summary_24h": self.store.summary(24),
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
        "is_on": purifier.is_on,
        "fan_speed": purifier.fan_speed,
        "mode": purifier.mode,
        "child_lock": purifier.is_child_lock_on,
        "filter_life": purifier.filter_life_percent,
    }


async def refresh_loop(
    hub: Hub,
    listener: QuboMqttListener,
    purifier: QuboAirPurifier,
    stop: asyncio.Event,
) -> None:
    """Prompt the purifier for a fresh AQI sample on a fixed interval."""
    while not stop.is_set():
        try:
            await listener.publish_service_command(
                device_uuid=purifier.device_id,
                service="aqiRefresh",
                command="refresh",
                unit_uuid=purifier.unit_id,
            )
            hub.status["last_refresh_at"] = utc_iso()
        except Exception as exc:  # noqa: BLE001 - keep the feed alive
            LOG.warning("aqiRefresh failed: %s", exc)
        try:
            await asyncio.wait_for(stop.wait(), timeout=REFRESH_INTERVAL)
        except TimeoutError:
            pass


async def minute_loop(
    hub: Hub,
    purifier: QuboAirPurifier,
    stop: asyncio.Event,
) -> None:
    """Guarantee one persisted reading per minute, with device shadow state."""
    while not stop.is_set():
        delay = 60 - (time.time() % 60) + 0.5
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
        if stop.is_set():
            break
        try:
            await purifier.refresh()
            state = device_state(purifier)
            pm25 = purifier.pm25
            if pm25 is not None and not hub.store.has_minute():
                row = hub.add_reading(pm25, "rest", state)
                LOG.info("Persisted REST reading: %s ug/m3 (minute=%s)", row["pm25"], row["minute"])
            else:
                hub.update_state(state)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Minute state refresh failed: %s", exc)
            hub.status["last_error"] = str(exc)


async def run_collector(hub: Hub, stop: asyncio.Event) -> None:
    """Connect to Qubo cloud + MQTT and stream purifier telemetry into the store."""
    auth = make_auth()
    async with QuboClient(auth) as client:
        devices = await client.get_all_devices()
        purifier = next(
            (
                d
                for d in devices
                if isinstance(d, QuboAirPurifier) and d.device_id == DEVICE_UUID
            ),
            None,
        )
        if purifier is None:
            purifier = next((d for d in devices if isinstance(d, QuboAirPurifier)), None)
        if purifier is None:
            raise RuntimeError("No Qubo air purifier found on this account")

        await purifier.refresh()
        LOG.info(
            "Tracking %s (%s), unit=%s", purifier.name, purifier.device_id, purifier.unit_id
        )
        initial_pm25 = purifier.pm25
        if initial_pm25 is not None and not hub.store.has_minute():
            hub.add_reading(initial_pm25, "startup", device_state(purifier))

        async def on_event(event: QuboMqttEvent) -> None:
            pm25 = parse_pm25(event.parameters)
            if pm25 is None:
                pm25 = parse_pm25(event.raw_payload)
            if pm25 is None:
                return
            hub.add_reading(pm25, "mqtt", {"source": "mqtt"})

        listener = QuboMqttListener(
            client,
            unit_uuid=purifier.unit_id,
            on_auth_failure=lambda: hub.status.update(
                {"mqtt": "auth_failed", "last_error": "MQTT credentials rejected"}
            ),
        )
        listener.add_event_listener(
            on_event, device_uuid=purifier.device_id, service="aqiStatus"
        )

        async with listener:
            subscribed = await listener.wait_subscribed(timeout=10)
            hub.status["mqtt"] = "connected"
            hub.status["subscribed"] = subscribed
            hub.status["last_error"] = None
            LOG.info("MQTT connected (subscribed=%s)", subscribed)
            await asyncio.gather(
                refresh_loop(hub, listener, purifier, stop),
                minute_loop(hub, purifier, stop),
                stop.wait(),
            )


async def supervisor(hub: Hub, stop: asyncio.Event) -> None:
    """Restart the collector with backoff if the connection dies."""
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
        hub.status["mqtt"] = "reconnecting"
        hub.status["subscribed"] = False
        hub.status["last_error"] = reason
        LOG.warning("Collector stopped (%s); reconnecting in %ss", reason, delay)
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
        delay = min(delay * 2, 60)


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #


async def write_sse(resp: web.StreamResponse, payload: dict[str, Any]) -> None:
    await resp.write(f"data: {json.dumps(payload, default=str)}\n\n".encode())


async def handle_index(request: web.Request) -> web.Response:
    return web.FileResponse(STATIC_DIR / "index.html")


async def handle_latest(request: web.Request) -> web.Response:
    hub: Hub = request.app["hub"]
    return web.json_response(hub.snapshot())


async def handle_history(request: web.Request) -> web.Response:
    hub: Hub = request.app["hub"]
    try:
        hours = min(max(float(request.query.get("hours", "24")), 0.02), 720)
        limit = min(max(int(request.query.get("limit", "5000")), 1), 10000)
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(reason="Invalid hours or limit")
    return web.json_response(
        {"hours": hours, "count": len(hub.store.history(hours, limit)), "readings": hub.store.history(hours, limit)}
    )


async def handle_stream(request: web.Request) -> web.StreamResponse:
    hub: Hub = request.app["hub"]
    resp = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )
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
    hub: Hub = request.app["hub"]
    health = hub.health()
    return web.json_response(health, status=200 if health["readings"] > 0 else 503)


async def on_startup(app: web.Application) -> None:
    store = Store(DB_PATH)
    hub = Hub(store)
    app["hub"] = hub
    stop = asyncio.Event()
    app["stop"] = stop
    app["collector"] = asyncio.create_task(supervisor(hub, stop))
    LOG.info("Store ready at %s; dashboard on port %s", DB_PATH, PORT)


async def on_cleanup(app: web.Application) -> None:
    app["stop"].set()
    task: asyncio.Task[Any] = app["collector"]
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    app["hub"].store.close()


def build_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/latest", handle_latest)
    app.router.add_get("/api/history", handle_history)
    app.router.add_get("/api/stream", handle_stream)
    app.router.add_get("/healthz", handle_health)
    app.router.add_static("/static", STATIC_DIR, show_index=False)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


if __name__ == "__main__":
    web.run_app(build_app(), host="0.0.0.0", port=PORT, print=None)

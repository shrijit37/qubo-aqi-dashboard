"""Mobile snapshot builder and Expo push notifications for the Qubo AQI dashboard.

The native app (Android/iOS) talks to a small, authenticated ``/api/mobile/*``
surface instead of the browser session API:

- a signed bearer token replaces the HttpOnly session cookie,
- ``/api/mobile/snapshot`` returns the compact payload used by the app, the
  Android live notification foreground service, and the home-screen widget,
- registered Expo push tokens receive AQI threshold alerts and silent
  background-refresh pushes so widgets and live notifications stay current.

Everything here uses the stdlib plus the aiohttp session the server already has.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientTimeout

import forecast

LOG = logging.getLogger("aqi")

DEFAULT_EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"


def _validated_expo_push_url(value: str | None) -> str:
    """Only allow Expo's HTTPS push host, so the sender cannot be redirected.

    A misconfigured or attacker-controlled ``AQI_EXPO_PUSH_URL`` must never
    turn the server into an SSRF proxy. Unknown values fall back to the
    official endpoint.
    """
    if not value:
        return DEFAULT_EXPO_PUSH_URL
    candidate = value.strip()
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError:
        port = None
        parsed = None
    if (
        parsed is None
        or parsed.scheme != "https"
        or parsed.hostname != "exp.host"
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
        or not parsed.path.startswith("/--/api/v2/")
    ):
        LOG.warning("Ignoring invalid AQI_EXPO_PUSH_URL; using the official Expo endpoint")
        return DEFAULT_EXPO_PUSH_URL
    return candidate


EXPO_PUSH_URL = _validated_expo_push_url(os.getenv("AQI_EXPO_PUSH_URL"))
EXPO_PUSH_TIMEOUT_SECONDS = max(2.0, float(os.getenv("AQI_EXPO_PUSH_TIMEOUT", "10")))
ALERT_COOLDOWN_SECONDS = max(60, int(os.getenv("AQI_PUSH_ALERT_COOLDOWN_SECONDS", "900")))
REFRESH_MIN_INTERVAL_SECONDS = max(45, int(os.getenv("AQI_PUSH_REFRESH_INTERVAL_SECONDS", "60")))
PUSH_LOOP_INTERVAL_SECONDS = 20.0
MAX_TOKENS = 100

# Mirrors src/lib/format.js LEVELS so the app, notification, widget, and web
# dashboard all agree on labels, colours, and health guidance.
LEVELS: dict[str, dict[str, Any]] = {
    "good": {
        "label": "Good", "color": "#00e400",
        "note": "Air quality is satisfactory, and air pollution poses little or no risk.",
    },
    "moderate": {
        "label": "Moderate", "color": "#ffff00",
        "note": "Air quality is acceptable; there may be a risk for unusually sensitive people.",
    },
    "sensitive": {
        "label": "Unhealthy for sensitive groups", "color": "#ff7e00",
        "note": "Sensitive groups may experience health effects; the general public is less likely to be affected.",
    },
    "unhealthy": {
        "label": "Unhealthy", "color": "#ff0000",
        "note": "Some members of the general public may experience health effects; sensitive groups may experience more serious effects.",
    },
    "very": {
        "label": "Very unhealthy", "color": "#8f3f97",
        "note": "Health alert: the risk of health effects is increased for everyone.",
    },
    "hazardous": {
        "label": "Hazardous", "color": "#7e0023",
        "note": "Health warning of emergency conditions: everyone is more likely to be affected.",
    },
}
BAND_ORDER = tuple(LEVELS)

PUSH_SCHEMA = """
CREATE TABLE IF NOT EXISTS push_tokens (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    token             TEXT NOT NULL UNIQUE,
    platform          TEXT NOT NULL DEFAULT 'android',
    device_name       TEXT,
    live_notification INTEGER NOT NULL DEFAULT 0,
    widget_enabled    INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
"""


class PushStoreMixin:
    """SQLite storage for registered Expo push tokens."""

    def register_push_token(
        self,
        token: str,
        platform: str = "android",
        device_name: str | None = None,
        live_notification: bool = False,
        widget_enabled: bool = False,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            """
            INSERT INTO push_tokens (
                token, platform, device_name, live_notification, widget_enabled,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(token) DO UPDATE SET
                platform = excluded.platform,
                device_name = excluded.device_name,
                live_notification = excluded.live_notification,
                widget_enabled = excluded.widget_enabled,
                updated_at = excluded.updated_at
            """,
            (
                token, platform[:24], (device_name or "")[:80],
                1 if live_notification else 0, 1 if widget_enabled else 0,
                now, now,
            ),
        )
        self.conn.commit()
        return self.push_token_count()

    def unregister_push_token(self, token: str) -> int:
        self.conn.execute("DELETE FROM push_tokens WHERE token = ?", (token,))
        self.conn.commit()
        return self.push_token_count()

    def push_token_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM push_tokens").fetchone()[0])

    def list_push_tokens(self, *, refresh_only: bool = False) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM push_tokens ORDER BY id ASC").fetchall()
        result = [dict(row) for row in rows]
        if refresh_only:
            result = [
                row for row in result
                if row["live_notification"] or row["widget_enabled"]
            ]
        return result


def category_for_aqi(aqi: int | None) -> dict[str, Any]:
    band = forecast.aqi_band(aqi)
    level = LEVELS.get(band or "")
    if not level:
        return {
            "band": "waiting", "label": "Waiting for data", "color": "#94a3b8",
            "note": "Waiting for the first reading from your purifier.",
        }
    return {"band": band, "label": level["label"], "color": level["color"], "note": level["note"]}


def _round(value: Any, digits: int = 1) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    factor = 10 ** digits
    return math.floor(number * factor + 0.5) / factor


def build_snapshot(hub: Any) -> dict[str, Any]:
    """Compact payload for the mobile app, live notification, and widget."""
    latest = hub.store.latest() or {}
    pm25 = latest.get("pm25")
    aqi = forecast.pm25_to_aqi(pm25)
    category = category_for_aqi(aqi)

    outdoor = hub.store.get_setting("outdoor_current") or {}
    outdoor_pm25 = _round(outdoor.get("pm25"))
    # Open-Meteo's us_aqi is already on the 0-500 EPA AQI scale; only convert
    # when it is absent and we have to derive AQI from outdoor PM2.5.
    outdoor_aqi = int(round(float(outdoor["us_aqi"]))) if outdoor.get("us_aqi") is not None else None
    if outdoor_aqi is None:
        outdoor_aqi = forecast.pm25_to_aqi(outdoor_pm25)

    forecast_data = getattr(hub, "forecast", None) or {}
    freshness = hub.freshness.status()
    controller = getattr(hub, "controller", None)
    control_snapshot = controller.snapshot() if controller is not None and hasattr(controller, "snapshot") else {}
    updated_at = latest.get("recorded_at")

    return {
        "aqi": aqi,
        "pm25": _round(pm25),
        "avg_pm25_24h": (hub.store.summary(24) or {}).get("avg_pm25"),
        "category": category["label"],
        "band": category["band"],
        "color": category["color"],
        "note": category["note"],
        "outdoor_aqi": outdoor_aqi,
        "outdoor_pm25": outdoor_pm25,
        "location_name": (hub.store.location() or {}).get("name"),
        "outdoor_wind": hub.store.get_setting("outdoor_wind"),
        "direction": forecast_data.get("direction", "steady"),
        "target_aqi": forecast_data.get("target_aqi"),
        "improvement_min": forecast_data.get("improvement_min"),
        "is_on": latest.get("is_on"),
        "fan_speed": latest.get("fan_speed"),
        "mode": latest.get("mode"),
        "filter_life": latest.get("filter_life"),
        "fresh": bool(freshness.get("fresh")),
        "stale_reason": freshness.get("reason"),
        "age_seconds": freshness.get("age_seconds"),
        "updated_at": updated_at,
        "mqtt": hub.status.get("mqtt"),
        "server_time": time.time(),
        "control_enabled": bool(control_snapshot.get("enabled")),
        "control_mode": control_snapshot.get("mode"),
        "target_pm25": control_snapshot.get("target_pm25"),
    }


def push_thresholds(store: Any) -> list[int]:
    raw = store.get_setting("push_thresholds", [100, 150])
    if not isinstance(raw, list):
        raw = [100, 150]
    values = sorted({int(v) for v in raw if isinstance(v, (int, float)) and 1 <= v <= 500})
    return values[:6] or [100, 150]


def set_push_thresholds(store: Any, values: Any) -> list[int]:
    if not isinstance(values, list) or not values:
        raise ValueError("thresholds must be a non-empty list")
    parsed = sorted({int(v) for v in values if isinstance(v, (int, float)) and 1 <= v <= 500})
    if not parsed or len(parsed) > 6:
        raise ValueError("thresholds must contain 1-6 AQI values in 1..500")
    store.set_setting("push_thresholds", parsed)
    return parsed


def evaluate_alert(hub: Any, snapshot: dict[str, Any], now: float | None = None) -> dict[str, Any] | None:
    """Decide whether a new AQI reading warrants a visible push alert.

    Returns the notification dict or ``None``. Cooldown and band state are
    persisted in ``settings`` so restarts do not repeat the same alert.
    """
    aqi = snapshot.get("aqi")
    if aqi is None:
        return None
    now = time.time() if now is None else now
    last_alert_at = float(hub.store.get_setting("push_last_alert_at", 0) or 0)
    if now - last_alert_at < ALERT_COOLDOWN_SECONDS:
        return None

    state = hub.store.get_setting("push_state") or {}
    last_band = state.get("band")
    thresholds = push_thresholds(hub.store)
    previous = state.get("aqi")

    band = forecast.aqi_band(aqi)
    band_index = BAND_ORDER.index(band) if band in BAND_ORDER else -1
    last_band_index = BAND_ORDER.index(last_band) if last_band in BAND_ORDER else -1

    reasons: list[str] = []
    if previous is not None:
        crossed = [t for t in thresholds if previous < t <= aqi]
        if crossed:
            reasons.append(f"AQI reached {max(crossed)}")
    if last_band is not None and band_index > last_band_index:
        reasons.append(f"AQI rose into {category_for_aqi(aqi)['label']}")

    hub.store.set_setting("push_state", {"aqi": aqi, "band": band, "at": now})
    if not reasons:
        return None

    hub.store.set_setting("push_last_alert_at", now)
    pm25 = snapshot.get("pm25")
    body = f"Indoor AQI {aqi} ({category_for_aqi(aqi)['label']}) · PM2.5 {pm25:.0f} µg/m³" if pm25 is not None else f"Indoor AQI {aqi}"
    if snapshot.get("outdoor_aqi") is not None:
        body += f" · Outdoor AQI {snapshot['outdoor_aqi']}"
    return {
        "title": reasons[0],
        "body": body,
        "data": {
            "type": "aqi_alert",
            "aqi": aqi,
            "pm25": pm25,
            "band": band,
            "url": "/dashboard",
        },
    }


async def send_expo_push(session: ClientSession, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """POST a batch of Expo push messages and return the tickets."""
    if not messages:
        return []
    push_url = _validated_expo_push_url(EXPO_PUSH_URL)
    try:
        async with session.post(
            push_url,
            json=messages,
            timeout=ClientTimeout(total=EXPO_PUSH_TIMEOUT_SECONDS),
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        ) as resp:
            resp.raise_for_status()
            payload = await resp.json()
    except Exception as exc:  # noqa: BLE001 - push must never break the collector
        LOG.warning("Expo push send failed: %s", exc)
        return []
    data = payload.get("data") if isinstance(payload, dict) else None
    return data if isinstance(data, list) else []


async def push_loop(hub: Any, session: ClientSession, stop: asyncio.Event) -> None:
    """Send threshold alerts and silent refresh pushes for live widgets/notifications."""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=PUSH_LOOP_INTERVAL_SECONDS)
            break
        except TimeoutError:
            pass

        try:
            snapshot = build_snapshot(hub)
            tokens = hub.store.list_push_tokens()
            if not tokens:
                evaluate_alert(hub, snapshot)
                continue

            now = time.time()
            alert = evaluate_alert(hub, snapshot)
            messages: list[dict[str, Any]] = []
            if alert:
                for row in tokens:
                    messages.append({
                        "to": row["token"],
                        "title": alert["title"],
                        "body": alert["body"],
                        "data": alert["data"],
                        "sound": "default",
                        "priority": "high",
                        "channelId": "aqi_alerts",
                    })

            # A silent push wakes the app to update the widget and (on iOS) the
            # Live Activity. Only send when a new reading minute exists.
            minute = int(snapshot.get("server_time", now) // 60) * 60
            last_refresh = float(hub.store.get_setting("push_last_refresh_minute", 0) or 0)
            last_refresh_at = float(hub.store.get_setting("push_last_refresh_at", 0) or 0)
            refresh_tokens = hub.store.list_push_tokens(refresh_only=True)
            if (
                refresh_tokens
                and minute > last_refresh
                and now - last_refresh_at >= REFRESH_MIN_INTERVAL_SECONDS
                and snapshot.get("fresh")
            ):
                for row in refresh_tokens:
                    messages.append({
                        "to": row["token"],
                        "contentAvailable": True,
                        "priority": "normal",
                        "data": {"type": "aqi_refresh", "url": "/dashboard"},
                    })
                hub.store.set_setting("push_last_refresh_minute", minute)
                hub.store.set_setting("push_last_refresh_at", now)

            if messages:
                tickets = await send_expo_push(session, messages)
                invalid = [
                    msg["to"]
                    for msg, ticket in zip(messages, tickets)
                    if ticket.get("status") == "error"
                    and (ticket.get("details") or {}).get("error") == "DeviceNotRegistered"
                ]
                for token in invalid:
                    hub.store.unregister_push_token(token)
                    LOG.info("Removed unregistered Expo push token")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - background loop must stay alive
            LOG.exception("Push loop iteration failed")

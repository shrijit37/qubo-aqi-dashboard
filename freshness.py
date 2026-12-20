"""Feed freshness tracking and stale-reading detection.

The collector has two paths for indoor PM2.5:

* MQTT ``aqiStatus`` events: live samples, many per minute.
* REST shadow refresh: a fallback used once per minute when MQTT is quiet.

When the cloud shadow stops updating, REST keeps returning the same frozen
value forever. Recording that value as a new minute looks like perfect data
coverage even though the sensor has gone quiet. This module distinguishes a
changed REST value (fresh evidence) from an unchanged repeat (no new
evidence), exposes a three-minute staleness flag for the UI/controller, and
gives the collector watchdog a restart deadline.
"""

from __future__ import annotations

import math
import os
import time
from typing import Any


def _env_float(name: str, default: float, minimum: float = 1.0) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        return default


DEFAULT_STALE_AFTER_SECONDS = 180.0       # plan.md §1.2: stale data > 3 min
DEFAULT_RESTART_AFTER_SECONDS = 600.0     # force MQTT reconnect after 10 min silent


class FreshnessTracker:
    """Small, clock-injectable freshness state machine."""

    def __init__(
        self,
        *,
        stale_after_seconds: float | None = None,
        restart_after_seconds: float | None = None,
        latest_row: dict[str, Any] | None = None,
    ) -> None:
        self.stale_after_seconds = (
            _env_float("AQI_STALE_AFTER_SECONDS", DEFAULT_STALE_AFTER_SECONDS)
            if stale_after_seconds is None else float(stale_after_seconds)
        )
        self.restart_after_seconds = (
            _env_float("AQI_FEED_RESTART_SECONDS", DEFAULT_RESTART_AFTER_SECONDS, minimum=10.0)
            if restart_after_seconds is None else float(restart_after_seconds)
        )
        self.last_mqtt_at: float | None = None
        self.last_fresh_at: float | None = None
        self.last_fresh_pm25: float | None = None
        self.last_fresh_minute: int | None = None
        self.stale_reason: str | None = None
        if latest_row:
            self.restore(latest_row)

    def restore(self, latest_row: dict[str, Any]) -> None:
        """Seed from the newest DB row so a restart cannot make stale data fresh."""
        try:
            minute = int(latest_row["minute"])
        except (KeyError, TypeError, ValueError):
            return
        value = latest_row.get("avg_pm25")
        if value is None:
            value = latest_row.get("pm25")
        try:
            pm = float(value) if value is not None else None
        except (TypeError, ValueError):
            pm = None
        self.last_fresh_at = float(minute)
        self.last_fresh_minute = minute
        self.last_fresh_pm25 = pm

    def note_mqtt(self, pm25: Any, now: float | None = None) -> None:
        """Record a live MQTT event.

        Every event proves the MQTT listener is alive, but only a parseable
        PM2.5 value counts as fresh reading evidence.
        """
        at = time.time() if now is None else float(now)
        self.last_mqtt_at = at
        if pm25 is None:
            return
        try:
            value = float(pm25)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value):
            return
        self.last_fresh_at = at
        self.last_fresh_pm25 = value
        self.last_fresh_minute = int(at // 60) * 60
        self.stale_reason = None

    def accept_rest(self, pm25: Any, now: float | None = None) -> tuple[bool, bool, str | None]:
        """Decide whether a REST shadow sample should become a new minute row.

        Returns ``(record, fresh_signal, reason)``.

        Only a **changed** value is fresh evidence and extends the freshness
        deadline. An unchanged value within the three-minute grace window may
        still be recorded as a low-quality fallback row (sample_count stays 1),
        but it does not reset the staleness clock. After the grace window an
        unchanged value is treated as a frozen shadow and skipped.
        """
        at = time.time() if now is None else float(now)
        if pm25 is None:
            return False, False, "missing_pm25"
        try:
            pm = float(pm25)
        except (TypeError, ValueError):
            return False, False, "invalid_pm25"
        if not math.isfinite(pm):
            return False, False, "invalid_pm25"
        changed = self.last_fresh_pm25 is None or pm != self.last_fresh_pm25
        if changed:
            self.last_fresh_at = at
            self.last_fresh_pm25 = pm
            self.last_fresh_minute = int(at // 60) * 60
            self.stale_reason = None
            return True, True, None
        age = None if self.last_fresh_at is None else max(0.0, at - self.last_fresh_at)
        if age is None or age <= self.stale_after_seconds:
            return True, False, None
        self.stale_reason = "rest_value_unchanged"
        return False, False, self.stale_reason

    def status(self, now: float | None = None) -> dict[str, Any]:
        at = time.time() if now is None else float(now)
        age = None if self.last_fresh_at is None else max(0.0, at - self.last_fresh_at)
        fresh = age is not None and age <= self.stale_after_seconds
        if fresh:
            reason = None
        else:
            reason = self.stale_reason or ("no_data" if age is None else "no_fresh_samples")
        return {
            "fresh": fresh,
            "stale": not fresh,
            "reason": reason,
            "age_seconds": round(age, 1) if age is not None else None,
            "stale_after_seconds": self.stale_after_seconds,
            "restart_after_seconds": self.restart_after_seconds,
            "last_fresh_at": self.last_fresh_at,
            "last_mqtt_at": self.last_mqtt_at,
            "last_fresh_pm25": self.last_fresh_pm25,
            "last_fresh_minute": self.last_fresh_minute,
        }

    def restart_due(self, started_at: float, now: float | None = None) -> bool:
        """True when MQTT has been silent too long and the collector should reconnect."""
        at = time.time() if now is None else float(now)
        reference = max(self.last_mqtt_at or 0.0, float(started_at))
        return (at - reference) >= self.restart_after_seconds

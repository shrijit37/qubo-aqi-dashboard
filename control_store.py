"""SQLite schema and persistence for control logging, telemetry and learning.

Kept separate from ``app.py`` so the controller/model can be tested without
aiohttp or qubopy. ``Store`` in app.py mixes this into its connection.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

CONTROL_SCHEMA = """
CREATE TABLE IF NOT EXISTS control_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    at                TEXT NOT NULL,
    actor             TEXT NOT NULL,
    action            TEXT NOT NULL,
    value             TEXT,
    reason            TEXT,
    pm25              REAL,
    outdoor_pm25      REAL,
    result            TEXT NOT NULL,
    error             TEXT,
    policy            TEXT,
    exploration       INTEGER NOT NULL DEFAULT 0,
    recommended_speed INTEGER,
    baseline_speed    INTEGER,
    learned_speed     INTEGER,
    predicted_pm25    REAL
);
CREATE INDEX IF NOT EXISTS idx_control_log_at ON control_log(at);

CREATE TABLE IF NOT EXISTS telemetry (
    minute      INTEGER PRIMARY KEY,
    payload     TEXT NOT NULL,
    fetched_at  TEXT NOT NULL
);
"""

# Phase 0 instrumentation from plan.md §2.3.
READING_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("aqi_state", "TEXT"),
    ("occupancy", "TEXT"),
    ("filter_time_remaining", "INTEGER"),
    ("error_state", "TEXT"),
    ("signal_strength", "INTEGER"),
    ("policy", "TEXT"),
    ("exploration", "INTEGER DEFAULT 0"),
)

CONTROL_LOG_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("policy", "TEXT"),
    ("exploration", "INTEGER NOT NULL DEFAULT 0"),
    ("recommended_speed", "INTEGER"),
    ("baseline_speed", "INTEGER"),
    ("learned_speed", "INTEGER"),
    ("predicted_pm25", "REAL"),
)

# Curated subset of the device shadow persisted once per minute. Avoids
# storing Wi-Fi SSID/IP, geofence coordinates, account identifiers, etc.
TELEMETRY_FIELDS: tuple[str, ...] = (
    "aqiStatus_PM25",
    "aqiStatus_state",
    "purifierUsage_date",
    "purifierUsage_avgPM25",
    "purifierUsage_maxPM25",
    "purifierUsage_minPM25",
    "purifierUsage_totalUsages",
    "filterReset_percentage",
    "filterReset_timeRemaining",
    "filterReset_resetTimestamp",
    "filterReset_state",
    "errorReport_state",
    "signal_strength",
    "geoFence_state",
    "fanSpeedControl_speed",
    "fanControlMode_state",
    "lcSwitchControl_power",
    "mcuSWVersion_version",
)


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).isoformat()


class ControlStoreMixin:
    """Requires ``self.conn`` as a sqlite3 connection."""

    conn: sqlite3.Connection

    def ensure_control_columns(self) -> None:
        """Migrate existing databases in place (safe on every startup)."""
        reading_cols = {row[1] for row in self.conn.execute("PRAGMA table_info(readings)")}
        for name, declaration in READING_EXTRA_COLUMNS:
            if name not in reading_cols:
                self.conn.execute(f"ALTER TABLE readings ADD COLUMN {name} {declaration}")
        control_cols = {row[1] for row in self.conn.execute("PRAGMA table_info(control_log)")}
        for name, declaration in CONTROL_LOG_EXTRA_COLUMNS:
            if name not in control_cols:
                self.conn.execute(f"ALTER TABLE control_log ADD COLUMN {name} {declaration}")
        self.conn.commit()

    # -- control log -------------------------------------------------------- #

    def log_control(
        self,
        *,
        actor: str,
        action: str,
        result: str,
        value: Any = None,
        reason: str | None = None,
        pm25: float | None = None,
        outdoor_pm25: float | None = None,
        error: str | None = None,
        policy: str | None = None,
        exploration: int | bool = 0,
        recommended_speed: int | None = None,
        baseline_speed: int | None = None,
        learned_speed: int | None = None,
        predicted_pm25: float | None = None,
        at: float | None = None,
    ) -> int:
        cursor = self.conn.execute(
            """
            INSERT INTO control_log (
                at, actor, action, value, reason, pm25, outdoor_pm25, result,
                error, policy, exploration, recommended_speed, baseline_speed,
                learned_speed, predicted_pm25
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _iso(at),
                actor,
                action,
                None if value is None else str(value),
                reason,
                pm25,
                outdoor_pm25,
                result,
                error,
                policy,
                1 if exploration else 0,
                recommended_speed,
                baseline_speed,
                learned_speed,
                predicted_pm25,
            ),
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def recent_control_log(self, hours: float = 24, limit: int = 500) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 5000))
        cutoff = _iso(time.time() - max(0.0, float(hours)) * 3600)
        rows = self.conn.execute(
            "SELECT * FROM control_log WHERE at >= ? ORDER BY id DESC LIMIT ?",
            (cutoff, limit),
        ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["exploration"] = bool(item.get("exploration"))
            out.append(item)
        return out

    def last_control(self, action: str | None = None) -> dict[str, Any] | None:
        if action is None:
            row = self.conn.execute("SELECT * FROM control_log ORDER BY id DESC LIMIT 1").fetchone()
        else:
            row = self.conn.execute(
                "SELECT * FROM control_log WHERE action = ? ORDER BY id DESC LIMIT 1",
                (action,),
            ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["exploration"] = bool(item.get("exploration"))
        return item

    def last_command(self) -> dict[str, Any] | None:
        """Newest real device command attempt (not policy/shadow/config rows)."""
        row = self.conn.execute(
            "SELECT * FROM control_log WHERE action IN ('fan', 'mode', 'power') "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["exploration"] = bool(item.get("exploration"))
        return item

    def last_policy(self) -> dict[str, Any] | None:
        return self.last_control("policy")

    # -- telemetry ---------------------------------------------------------- #

    @staticmethod
    def _telemetry_payload(reported: Any) -> dict[str, Any] | None:
        if not isinstance(reported, dict):
            return None
        payload = {key: reported[key] for key in TELEMETRY_FIELDS if key in reported and reported[key] is not None}
        return payload or None

    def save_telemetry(self, minute: int, reported: Any) -> bool:
        payload = self._telemetry_payload(reported)
        if not payload:
            return False
        self.conn.execute(
            "INSERT INTO telemetry(minute, payload, fetched_at) VALUES (?, ?, ?) "
            "ON CONFLICT(minute) DO UPDATE SET payload = excluded.payload, fetched_at = excluded.fetched_at",
            (int(minute), json.dumps(payload, separators=(",", ":"), default=str), _iso()),
        )
        self.conn.commit()
        return True

    def latest_telemetry(self) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM telemetry ORDER BY minute DESC LIMIT 1").fetchone()
        if row is None:
            return None
        item = dict(row)
        try:
            item["payload"] = json.loads(item.get("payload") or "{}")
        except (TypeError, json.JSONDecodeError):
            item["payload"] = {}
        return item

    # -- reading helpers ---------------------------------------------------- #

    def outdoor_for_minute(self, minute: int) -> float | None:
        hour = int(int(minute) // 3600) * 3600
        row = self.conn.execute("SELECT pm25 FROM outdoor WHERE hour = ?", (hour,)).fetchone()
        if row is not None and row[0] is not None:
            try:
                return float(row[0])
            except (TypeError, ValueError):
                return None
        return None

    def last_readings(self, limit: int = 2) -> list[dict[str, Any]]:
        """Newest ``limit`` readings in ascending minute order."""
        rows = self.conn.execute(
            "SELECT * FROM readings ORDER BY minute DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def recent_readings_ending(self, minute: int, minutes: int = 30) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM readings WHERE minute >= ? AND minute <= ? ORDER BY minute ASC",
            (int(minute) - int(minutes) * 60, int(minute)),
        ).fetchall()
        return [dict(row) for row in rows]

    def set_reading_policy(self, minute: int, policy: str, exploration: int | bool = 0) -> None:
        self.conn.execute(
            "UPDATE readings SET policy = ?, exploration = ? WHERE minute = ?",
            (policy, 1 if exploration else 0, int(minute)),
        )
        self.conn.commit()

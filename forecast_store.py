"""SQLite persistence and scoring for the shadow forecast.

Kept separate from ``app.py`` so the model/log can be unit-tested with nothing
but the standard library. ``Store`` in app.py mixes these methods in.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict
from typing import Any

from forecast import MAX_HORIZON, STEP_MIN, pm25_to_aqi

FORECAST_SCHEMA = """
CREATE TABLE IF NOT EXISTS forecast_log (
    minute          INTEGER PRIMARY KEY,
    created_at      TEXT NOT NULL,
    model_version   TEXT NOT NULL,
    anchor_pm25     REAL,
    anchor_aqi      INTEGER,
    current_band    TEXT,
    slope           REAL,
    direction       TEXT NOT NULL,
    confidence      TEXT NOT NULL,
    target_aqi      INTEGER,
    target_band     TEXT,
    improvement_min INTEGER,
    improvement_status TEXT NOT NULL,
    points          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_forecast_log_minute ON forecast_log(minute);
"""


class ForecastStoreMixin:
    """Requires ``self.conn`` to be a sqlite3 connection with the schema above."""

    conn: sqlite3.Connection

    def ensure_forecast_columns(self) -> None:
        """Add later fields to databases created by an older build."""
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(forecast_log)")}
        for name, declaration in (("current_band", "TEXT"), ("slope", "REAL")):
            if name not in columns:
                self.conn.execute(
                    f"ALTER TABLE forecast_log ADD COLUMN {name} {declaration}"
                )
        self.conn.commit()

    def has_forecast(self, minute: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM forecast_log WHERE minute = ?", (minute,)
        ).fetchone()
        return row is not None

    def log_forecast(self, result: dict[str, Any]) -> None:
        """Store one available forecast; re-running a minute replaces it."""
        if not result.get("available"):
            return
        self.conn.execute(
            """INSERT INTO forecast_log (
                   minute, created_at, model_version, anchor_pm25, anchor_aqi,
                   current_band, slope, direction, confidence, target_aqi,
                   target_band, improvement_min, improvement_status, points
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(minute) DO UPDATE SET
                   created_at = excluded.created_at,
                   model_version = excluded.model_version,
                   anchor_pm25 = excluded.anchor_pm25,
                   anchor_aqi = excluded.anchor_aqi,
                   current_band = excluded.current_band,
                   slope = excluded.slope,
                   direction = excluded.direction,
                   confidence = excluded.confidence,
                   target_aqi = excluded.target_aqi,
                   target_band = excluded.target_band,
                   improvement_min = excluded.improvement_min,
                   improvement_status = excluded.improvement_status,
                   points = excluded.points""",
            (
                result["at_minute"], result["created_at"], result["model"],
                result["anchor_pm25"], result["anchor_aqi"], result.get("current_band"),
                result.get("slope"), result["direction"],
                result["confidence"], result["target_aqi"], result["target_band"],
                result["improvement_min"], result["improvement_status"],
                json.dumps(result["points"]),
            ),
        )
        self.conn.commit()

    def latest_forecast(self) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM forecast_log ORDER BY minute DESC LIMIT 1"
        ).fetchone()
        return self._forecast_row(row) if row else None

    def recent_forecasts(self, hours: float = 24, limit: int = 12) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM forecast_log WHERE minute >= ? ORDER BY minute DESC LIMIT ?",
            (int(time.time() - hours * 3600), max(1, min(limit, 100))),
        ).fetchall()
        return [self._forecast_row(row) for row in rows]

    @staticmethod
    def _forecast_row(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        # Use the same field names as a live predict() result so the API,
        # SSE and restored-on-restart forecast all have one shape.
        data["at_minute"] = data["minute"]
        data["model"] = data.get("model_version")
        data["available"] = True
        data["reason"] = None
        try:
            data["points"] = json.loads(data.get("points") or "[]")
        except (json.JSONDecodeError, TypeError):
            data["points"] = []
        return data

    def forecast_accuracy(self, hours: float = 24) -> dict[str, Any]:
        """Score stored forecasts against readings that arrived afterwards.

        This is the "compare live values to learn from them" loop: nothing is
        back-filled or reforecast with hindsight, so the errors are honest.
        """
        now_minute = int(time.time() // 60) * 60
        cutoff = now_minute - int(hours * 3600)
        rows = self.conn.execute(
            "SELECT * FROM forecast_log WHERE minute >= ? ORDER BY minute ASC",
            (cutoff,),
        ).fetchall()
        if not rows:
            return {
                "available": False,
                "reason": "no_forecasts_yet",
                "comparisons": 0,
                "count_15m": 0,
                "horizons": [],
                "mae_15m": None,
                "improvement": {"count": 0, "hits": 0, "rate": None},
            }

        # Readings just before the window are needed to score forecasts made
        # near its start.
        # The model is fitted on the per-minute average. Score against that
        # same series (with the raw sample as fallback on older rows), not a
        # different statistic, or the reported MAE measures something else.
        actuals = {
            int(row[0]): float(row[1])
            for row in self.conn.execute(
                "SELECT minute, COALESCE(avg_pm25, pm25) FROM readings "
                "WHERE minute >= ? AND minute <= ?",
                (cutoff - (MAX_HORIZON + 10) * 60, now_minute),
            )
        }

        errors: dict[int, list[tuple[float, int]]] = defaultdict(list)
        hit_count = 0
        scored_improvements = 0
        for row in rows:
            minute = int(row["minute"])
            try:
                points = json.loads(row["points"] or "[]")
            except (json.JSONDecodeError, TypeError):
                points = []
            for point in points:
                actual = actuals.get(int(point["minute"]))
                if actual is None:
                    continue
                predicted = float(point["pm25"])
                errors[int(point["offset"])].append(
                    (abs(predicted - actual), abs((pm25_to_aqi(predicted) or 0)
                                                  - (pm25_to_aqi(actual) or 0)))
                )

            improvement_min = row["improvement_min"]
            target_aqi = row["target_aqi"]
            if improvement_min is None or target_aqi is None:
                continue
            # Only score a crossing once the whole window has actually elapsed.
            end = minute + (int(improvement_min) + 10) * 60
            if end > now_minute:
                continue
            # "Reach a better band" requires actually starting above it. Air
            # that was already good and simply stayed there is not a hit, and
            # must not inflate the denominator of the hit rate either.
            before = pm25_to_aqi(actuals.get(minute))
            if before is None or before <= target_aqi:
                continue
            scored_improvements += 1
            # Score around the predicted minute, not from minute 1: a band
            # already better before the forecast said so is not a hit.
            # Keep one entry per elapsed minute so a gap cannot look like two
            # consecutive better-band minutes.
            start = minute + int(improvement_min) * 60
            aqis = [
                pm25_to_aqi(actuals.get(m))
                for m in range(start, end + 1, 60)
            ]
            # Require two consecutive minutes in the better band so a single
            # breakpoint edge does not count as a hit.
            if any(
                a is not None and b is not None and a <= target_aqi and b <= target_aqi
                for a, b in zip(aqis, aqis[1:])
            ):
                hit_count += 1

        horizons = []
        for offset in range(STEP_MIN, MAX_HORIZON + 1, STEP_MIN):
            pairs = errors.get(offset, [])
            if not pairs:
                continue
            horizons.append({
                "minutes": offset,
                "count": len(pairs),
                "mae": round(sum(p[0] for p in pairs) / len(pairs), 1),
                "aqi_mae": round(sum(p[1] for p in pairs) / len(pairs), 1),
            })
        comparisons = sum(item["count"] for item in horizons)
        horizon_15 = next((item for item in horizons if item["minutes"] == 15), None)
        return {
            "available": True,
            "reason": None,
            "comparisons": comparisons,
            "count_15m": horizon_15["count"] if horizon_15 else 0,
            "horizons": horizons,
            "mae_15m": horizon_15["mae"] if horizon_15 else None,
            "improvement": {
                "count": scored_improvements,
                "hits": hit_count,
                "rate": round(hit_count / scored_improvements, 2) if scored_improvements else None,
            },
        }

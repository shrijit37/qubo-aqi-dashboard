"""Experimental shadow forecast for indoor PM2.5.

Pure standard library by design: the dashboard container has no numpy or
scikit-learn, and this model must stay cheap enough to run on every new minute
of data. It is a *shadow* model: predictions are stored and scored against
later readings, but nothing here actuates the purifier.

The model is a damped robust trend (Theil-Sen slope over the last 30 minutes),
not a causal/control model. With only one fan speed observed so far it cannot
attribute changes to the purifier; see plan.md, Part 2.
"""

from __future__ import annotations

import math
import statistics
import time
from datetime import datetime, timezone
from typing import Any

MODEL_VERSION = "trend-damped-v1"

WINDOW_MIN = 30
MIN_POINTS = 12
MIN_SPAN_MIN = 10
MAX_HORIZON = 60
STEP_MIN = 5
DECAY_MIN = 20          # damped extrapolation time constant, minutes
MAX_SLOPE = 5.0         # µg/m³ per minute; caps sensor spikes
SLOPE_EPSILON = 0.4     # below this the trend is called "steady"

# Mirrors src/lib/format.js so the forecast uses the same AQI scale as the UI.
PM25_BREAKPOINTS = (
    (0.0, 12.0, 0, 50),
    (12.1, 35.4, 51, 100),
    (35.5, 55.4, 101, 150),
    (55.5, 150.4, 151, 200),
    (150.5, 250.4, 201, 300),
    (250.5, 350.4, 301, 400),
    (350.5, 500.4, 401, 500),
)

# (name, upper AQI bound). The next lower band's bound is the improvement target.
BANDS = (
    ("good", 50),
    ("moderate", 100),
    ("sensitive", 150),
    ("unhealthy", 200),
    ("very", 300),
    ("hazardous", 500),
)


def pm25_to_aqi(pm: Any) -> int | None:
    """US EPA AQI for a PM2.5 concentration in µg/m³, rounded like the client."""
    if pm is None:
        return None
    try:
        value = float(pm)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    c = round_tenth(value)
    if c <= 0:
        return 0
    for c_low, c_high, a_low, a_high in PM25_BREAKPOINTS:
        if c <= c_high:
            index = ((a_high - a_low) / (c_high - c_low)) * (c - c_low) + a_low
            return max(0, min(500, math.floor(index + 0.5)))
    return 500


def aqi_band(aqi: Any) -> str | None:
    if aqi is None:
        return None
    for name, upper in BANDS:
        if aqi <= upper:
            return name
    return "hazardous"


def _band_index(band: str | None) -> int | None:
    for index, (name, _) in enumerate(BANDS):
        if name == band:
            return index
    return None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def round_tenth(value: float) -> float:
    """Math.round parity with src/lib/format.js (Python round() is banker's)."""
    return math.floor(value * 10 + 0.5) / 10


def unavailable(reason: str, now: float | None = None) -> dict[str, Any]:
    at = int((time.time() if now is None else now) // 60) * 60
    return {
        "available": False,
        "reason": reason,
        "model": MODEL_VERSION,
        "at_minute": at,
        "created_at": datetime.fromtimestamp(at, timezone.utc).isoformat(),
        "anchor_pm25": None,
        "anchor_aqi": None,
        "current_band": None,
        "direction": "steady",
        "slope": None,
        "confidence": "low",
        "target_aqi": None,
        "target_band": None,
        "improvement_min": None,
        "improvement_status": reason,
        "points": [],
    }


def predict(readings: list[dict[str, Any]], now: float | None = None) -> dict[str, Any]:
    """Forecast the next 60 minutes from recent minute readings.

    ``readings`` entries need ``minute`` (epoch seconds at minute precision) and
    either ``avg_pm25`` or ``pm25``. Only data at or before ``now`` is used.
    """
    now = time.time() if now is None else now
    now_minute = int(now // 60) * 60

    series: list[tuple[int, float]] = []
    for row in readings:
        try:
            minute = int(row["minute"])
            value = row.get("avg_pm25")
            if value is None:
                value = row.get("pm25")
            value = float(value)
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(value) or minute > now_minute:
            continue
        series.append((minute, _clamp(value, 0.0, 500.0)))
    series.sort(key=lambda pair: pair[0])

    # Use the newest contiguous run: a gap (MQTT outage) must not be treated
    # as a calm period or bridged with a fabricated trend.
    segment: list[tuple[int, float]] = []
    for minute, value in reversed(series):
        if minute < now_minute - WINDOW_MIN * 60:
            break
        if segment and segment[-1][0] - minute > 120:
            break
        segment.append((minute, value))
    segment.reverse()

    # A direct call (backfill, API helper) can be made long after the newest
    # sample. Extrapolating from a stale anchor would stamp a current minute
    # with a forecast built from old air, so refuse it instead.
    if segment and now_minute - segment[-1][0] > 120:
        return unavailable("stale_data", now)

    span_min = (segment[-1][0] - segment[0][0]) / 60 if len(segment) >= 2 else 0
    if len(segment) < MIN_POINTS or span_min < MIN_SPAN_MIN:
        return unavailable("insufficient_data", now)

    anchor = round_tenth(statistics.median([value for _, value in segment[-3:]]))
    pairs = [
        (y2 - y1) / ((t2 - t1) / 60)
        for i, (t1, y1) in enumerate(segment)
        for t2, y2 in segment[i + 1:]
        if t2 > t1
    ]
    if not pairs:
        return unavailable("insufficient_data", now)
    slope = _clamp(statistics.median(pairs), -MAX_SLOPE, MAX_SLOPE)

    last_minute = segment[-1][0]
    residuals = [
        abs(value - (anchor + slope * (minute - last_minute) / 60))
        for minute, value in segment
    ]
    mad = statistics.median(residuals)
    confidence = "moderate" if len(segment) >= 20 and mad <= 12 else "low"

    direction = "improving" if slope <= -SLOPE_EPSILON else (
        "worsening" if slope >= SLOPE_EPSILON else "steady"
    )

    anchor_aqi = pm25_to_aqi(anchor)
    current_band = aqi_band(anchor_aqi)
    current_index = _band_index(current_band)
    target_aqi: int | None = None
    target_band: str | None = None
    if current_index is None or current_index == 0:
        improvement_status = "already_best"
    else:
        target_band, target_aqi = BANDS[current_index - 1]
        improvement_status = "pending"

    points: list[dict[str, Any]] = []
    for offset in range(STEP_MIN, MAX_HORIZON + 1, STEP_MIN):
        # Damped extrapolation: total change asymptotes to slope * DECAY_MIN.
        delta = slope * DECAY_MIN * (1 - math.exp(-offset / DECAY_MIN))
        predicted = round_tenth(_clamp(anchor + delta, 0.0, 500.0))
        minute = now_minute + offset * 60
        points.append({
            "offset": offset,
            "minute": minute,
            "pm25": predicted,
            "aqi": pm25_to_aqi(predicted),
        })

    improvement_min: int | None = None
    if target_aqi is not None and improvement_status == "pending":
        for index, point in enumerate(points):
            if point["aqi"] is None or point["aqi"] > target_aqi:
                continue
            # Require the crossing to hold at the next step as well, so one
            # breakpoint edge cannot claim an improvement that immediately
            # reverses. The last horizon has no next step and stands alone.
            following = points[index + 1] if index + 1 < len(points) else None
            if following is None or following["aqi"] <= target_aqi:
                improvement_min = point["offset"]
                improvement_status = "expected"
                break
        if improvement_min is None:
            improvement_status = (
                "beyond_horizon" if slope < -SLOPE_EPSILON else "none"
            )

    return {
        "available": True,
        "reason": None,
        "model": MODEL_VERSION,
        "at_minute": now_minute,
        "created_at": datetime.fromtimestamp(now_minute, timezone.utc).isoformat(),
        "anchor_pm25": anchor,
        "anchor_aqi": anchor_aqi,
        "current_band": current_band,
        "direction": direction,
        "slope": round(slope, 2),
        "confidence": confidence,
        "target_aqi": target_aqi,
        "target_band": target_band,
        "improvement_min": improvement_min,
        "improvement_status": improvement_status,
        "points": points,
    }

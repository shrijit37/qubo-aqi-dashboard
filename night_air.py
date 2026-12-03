"""Evidence analysis for the post-sunset infiltration / stack-effect hypothesis.

Pure functions only: no HTTP, no SQLite. The HTTP layer passes in the rows it
has already loaded, which keeps this module easy to test with synthetic data.

The theory being tested, link by link:

1. Outdoor PM2.5 rises after sunset (winter inversion).
2. Indoor PM2.5 follows outdoor with a 2-3 hour lag.
3. The indoor/outdoor ratio jumps upward a few hours after sunset.
4. A sleeping, still room clears particles much more slowly than a lived-in
   room, even though the reported fan speed never changes.
5. Sunset is followed by several degrees of outdoor cooling.

With no indoor temperature / RH / CO2 sensor, links 2-5 are timing evidence:
they are consistent with a stack draught but do not measure it directly. The
result is deliberately reported as support, never as proof.
"""

from __future__ import annotations

import math
import statistics as st
from datetime import datetime, timezone
from typing import Any

MISSING = None


# --------------------------------------------------------------------------- #
# Solar geometry (NOAA approximation, good to ~1 minute)
# --------------------------------------------------------------------------- #

def _solar_terms(day_index: int) -> tuple[float, float]:
    """Return (declination radians, equation of time minutes) for an epoch day."""
    day = datetime.fromtimestamp(day_index * 86400, timezone.utc)
    gamma = 2 * math.pi / 365 * (day.timetuple().tm_yday - 1 + 0.5)
    eqtime = 229.18 * (
        0.000075 + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma) - 0.040849 * math.sin(2 * gamma)
    )
    decl = (
        0.006918 - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma) + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma) + 0.00148 * math.sin(3 * gamma)
    )
    return decl, eqtime


def sun_event(lat: float, lon: float, day_index: int) -> dict[str, Any]:
    """Sunrise / solar noon / sunset as epoch seconds for one UTC calendar day.

    At polar latitudes the sun may never set or never rise. Those days are
    flagged instead of clamping the hour angle and inventing an event.
    """
    decl, eqtime = _solar_terms(day_index)
    phi = math.radians(lat)
    cos_ha = -math.tan(phi) * math.tan(decl)
    noon_min = 720 - 4 * lon - eqtime
    base = day_index * 86400
    noon = round(base + noon_min * 60)
    if cos_ha < -1.0:  # polar day: the sun never sets
        return {"day": day_index, "sunrise": None, "solar_noon": noon,
                "sunset": None, "polar": "day"}
    if cos_ha > 1.0:  # polar night: the sun never rises
        return {"day": day_index, "sunrise": None, "solar_noon": noon,
                "sunset": None, "polar": "night"}
    ha = math.degrees(math.acos(cos_ha))
    return {
        "day": day_index,
        "sunrise": round(base + (noon_min - 4 * ha) * 60),
        "solar_noon": noon,
        "sunset": round(base + (noon_min + 4 * ha) * 60),
        "polar": None,
    }


def sun_events(lat: float, lon: float, start_ts: float, end_ts: float) -> list[dict[str, Any]]:
    first = int(start_ts // 86400)
    last = int(end_ts // 86400)
    return [sun_event(lat, lon, d) for d in range(first, last + 1)]


# --------------------------------------------------------------------------- #
# Small statistical helpers
# --------------------------------------------------------------------------- #

def pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 4:
        return None
    mx, my = st.mean(xs), st.mean(ys)
    num = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    den = math.sqrt(sum((a - mx) ** 2 for a in xs) * sum((b - my) ** 2 for b in ys))
    return num / den if den else None


def median(values: list[float]) -> float | None:
    return st.median(values) if values else None


def _hour(ts: float) -> int:
    return int(ts // 3600) * 3600


# --------------------------------------------------------------------------- #
# Main analysis
# --------------------------------------------------------------------------- #

def analyze(
    readings: list[dict[str, Any]],
    outdoor: list[dict[str, Any]],
    weather: list[dict[str, Any]],
    location: dict[str, Any] | None,
    hours: float,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "available": False,
        "hours": hours,
        "location": location,
        "climate_available": False,
        "climate_note": (
            "No indoor temperature / humidity / CO2 sensor is connected. "
            "Indoor-outdoor delta-T and stack pressure are inferred from timing, not measured."
        ),
        "data_notes": [
            "Outdoor PM2.5 is Open-Meteo CAMS: hourly, ~10 km gridded; local smoke plumes are smoothed.",
            "AQI shown elsewhere is an instantaneous EPA conversion, not an official 24-hour average.",
        ],
    }
    if not location:
        result["reason"] = "Set a location first"
        return result
    if not readings:
        result["reason"] = "No readings yet"
        return result

    try:
        lat = float(location["latitude"])
        lon = float(location["longitude"])
    except (KeyError, TypeError, ValueError):
        result["reason"] = "Invalid location coordinates"
        return result

    indoor_sums: dict[int, list[float]] = {}
    for row in readings:
        pm = row.get("pm25")
        if pm is None:
            continue
        indoor_sums.setdefault(_hour(row["minute"]), []).append(float(pm))
    indoor = {h: st.mean(v) for h, v in indoor_sums.items() if v}
    if not indoor:
        result["reason"] = "No valid indoor readings yet"
        return result
    out_pm = {_hour(r["hour"]): r.get("pm25") for r in outdoor if r.get("pm25") is not None}
    wx = {_hour(r["hour"]): r for r in weather}

    # Include weather hours: a sunset that only exists in the weather
    # history is still needed by the outdoor-cooling check.
    all_hours = sorted(set(indoor) | set(out_pm) | set(wx))
    # One extra day at each end guarantees every hour has a previous sunrise
    # to anchor to, including the first pre-dawn hours of the series.
    events = sun_events(lat, lon, all_hours[0] - 86400, all_hours[-1] + 86400)
    events_by_day = {e["day"]: e for e in events}
    polar_days = {e["day"]: e["polar"] for e in events if e.get("polar")}

    def polar_kind(h: int) -> str | None:
        return polar_days.get(int(h // 86400))

    def solar_event_for(h: int) -> dict[str, Any] | None:
        """The solar day containing h: sunrise/sunset can fall in adjacent UTC days."""
        day = int(h // 86400)
        candidates = [events_by_day.get(d) for d in (day - 1, day, day + 1)]
        available = [e for e in candidates if e and not e.get("polar")]
        if not available:
            return None
        past = [e for e in available if e["sunrise"] <= h]
        return (max(past, key=lambda e: e["sunrise"]) if past
                else max(available, key=lambda e: e["sunrise"]))

    def night_index(h: int) -> float | None:
        """Hours from sunset: >=0 after sunset, negative before it, None without an event."""
        if polar_kind(h):
            return None
        ev = solar_event_for(h)
        if not ev:
            return None
        if h >= ev["sunset"]:
            return (h - ev["sunset"]) / 3600
        if h >= ev["sunrise"]:
            return -(ev["sunset"] - h) / 3600
        return None

    def phase(h: int) -> str:
        kind = polar_kind(h)
        if kind:
            return kind
        # None means no event yet (pre-dawn) - still physically night;
        # negative indices fall between sunrise and sunset (daylight).
        idx = night_index(h)
        return "night" if idx is None or idx >= 0 else "day"

    # Solar events are day-scoped, but the checks below touch thousands of
    # hours/minutes. Resolve each hour once instead of rescanning candidate
    # sun events inside every loop (this endpoint is polled every 2 minutes).
    night_by_hour = {h: night_index(h) for h in all_hours}
    phase_by_hour = {h: phase(h) for h in all_hours}

    series = []
    for h in all_hours:
        w = wx.get(h, {})
        series.append({
            "hour": h,
            "indoor_pm25": round(indoor[h], 1) if h in indoor else None,
            "outdoor_pm25": round(out_pm[h], 1) if h in out_pm else None,
            "temp": w.get("temp"),
            "rh": w.get("rh"),
            "pressure": w.get("pressure"),
            "wind_speed": w.get("wind_speed"),
            "wind_dir": w.get("wind_dir"),
            "phase": phase_by_hour[h],
            "night_index": night_by_hour[h],
        })

    # 1. Lag correlation: indoor(hour) vs outdoor(hour - lag).
    lag_levels: dict[str, float | None] = {}
    lag_changes: dict[str, float | None] = {}
    for lag in range(5):
        pairs = [
            (out_pm[h - lag * 3600], indoor[h])
            for h in sorted(indoor)
            if h - lag * 3600 in out_pm
        ]
        lag_levels[str(lag)] = pearson([a for a, _ in pairs], [b for _, b in pairs])
        if lag:
            steps = []
            for h in sorted(indoor):
                p, q = h - lag * 3600, h - lag * 3600 - 3600
                if p in out_pm and q in out_pm and h - 3600 in indoor:
                    steps.append((out_pm[p] - out_pm[q], indoor[h] - indoor[h - 3600]))
            lag_changes[str(lag)] = pearson([a for a, _ in steps], [b for _, b in steps])
        else:
            lag_changes["0"] = None

    best_lag = None
    best_r = 0.0
    for lag in range(1, 5):
        r = lag_changes.get(str(lag)) or 0.0
        if r > best_r:
            best_r, best_lag = r, lag

    # 2. Indoor/outdoor ratio in the two hours around sunset versus 2-6 h later.
    def ratio_between(lo: float, hi: float) -> tuple[float | None, int]:
        ins, outs = [], []
        for h in all_hours:
            idx = night_by_hour[h]
            if idx is None or not (lo <= idx < hi):
                continue
            if h in indoor and h in out_pm and out_pm[h] > 0:
                ins.append(indoor[h])
                outs.append(out_pm[h])
        if not ins:
            return None, 0
        return round(st.mean(ins) / st.mean(outs), 2), len(ins)

    ratio_early, n_early = ratio_between(-2, 2)
    ratio_late, n_late = ratio_between(2, 6)

    # 3. How many hours after sunset the rise starts.
    onsets: list[float] = []
    for ev in events:
        if ev.get("polar") or ev["sunset"] is None:
            continue
        sunset = ev["sunset"]
        pre = [indoor[h] for h in indoor if sunset - 3 * 3600 <= h < sunset]
        if len(pre) < 3:
            continue
        baseline = st.mean(pre)
        threshold = max(baseline * 2, baseline + 15)
        for h in sorted(indoor):
            if sunset <= h <= sunset + 8 * 3600 and indoor[h] >= threshold:
                onsets.append((h - sunset) / 3600)
                break
    onset_delay = round(median(onsets), 1) if onsets else None

    # 4. Particle clean-up half-life, day versus night, from the raw minutes.
    day_half: list[float] = []
    night_half: list[float] = []
    ordered = sorted(r["minute"] for r in readings if r.get("pm25") is not None)
    pm_by_minute = {r["minute"]: float(r["pm25"]) for r in readings if r.get("pm25") is not None}
    def close_run(run: list[int]) -> None:
        if len(run) < 8:
            return
        first, last = pm_by_minute[run[0]], pm_by_minute[run[-1]]
        if first <= 0 or last <= 0 or last >= first:
            return
        k = math.log(first / last) / ((run[-1] - run[0]) / 60)
        if k > 0:
            half = math.log(2) / k
            hour = _hour(run[len(run) // 2])
            kind = phase_by_hour.get(hour) or phase(hour)
            (night_half if kind == "night" else day_half).append(half)

    run: list[int] = []
    for minute in ordered:
        gap = bool(run) and minute != run[-1] + 60
        rising = bool(run) and not gap and pm_by_minute[minute] > pm_by_minute[run[-1]]
        if gap or rising:
            close_run(run)
            run = []
        run.append(minute)
    close_run(run)

    day_hl = round(median(day_half), 1) if day_half else None
    night_hl = round(median(night_half), 1) if night_half else None

    # 5. Outdoor cooling after sunset.
    cooling: list[float] = []
    for ev in events:
        if ev.get("polar") or ev["sunset"] is None:
            continue
        before = [w["temp"] for h, w in wx.items()
                  if ev["sunset"] - 3600 <= h < ev["sunset"] and w.get("temp") is not None]
        after = [w["temp"] for h, w in wx.items()
                 if ev["sunset"] + 2 * 3600 <= h < ev["sunset"] + 4 * 3600 and w.get("temp") is not None]
        if before and after:
            cooling.append(st.mean(before) - st.mean(after))
    outdoor_cooling = round(st.mean(cooling), 1) if cooling else None

    checks = [
        {
            "id": "lag",
            "label": "Indoor follows outdoor with a 2-3 h lag",
            "pass": best_lag in (2, 3) and best_r >= 0.4,
            "detail": f"best lag {best_lag} h, r={best_r:.2f}" if best_lag else "not enough paired hours",
        },
        {
            "id": "ratio",
            "label": "Indoor/outdoor ratio jumps after sunset",
            "pass": (ratio_early is not None and ratio_late is not None
                     and ratio_early > 0 and ratio_late > ratio_early * 1.5),
            "detail": (f"{ratio_early} before → {ratio_late} late night" if ratio_early is not None and ratio_late is not None else "not enough data"),
        },
        {
            "id": "onset",
            "label": "Rise starts 1-5 h after sunset",
            "pass": onset_delay is not None and 1 <= onset_delay <= 5,
            "detail": f"{onset_delay} h after sunset" if onset_delay is not None else "no clear onset detected",
        },
        {
            "id": "decay",
            "label": "Night clean-up is slower than daytime",
            "pass": (day_hl is not None and night_hl is not None
                     and day_hl > 0 and night_hl > day_hl * 1.5),
            "detail": (f"day {day_hl} min vs night {night_hl} min"
                       if day_hl is not None and night_hl is not None else "not enough decay runs"),
        },
        {
            "id": "cooling",
            "label": "Outside cools ≥3 °C after sunset",
            "pass": outdoor_cooling is not None and outdoor_cooling >= 3,
            "detail": f"{outdoor_cooling} °C" if outdoor_cooling is not None else "no weather data yet",
        },
    ]
    passed = sum(1 for c in checks if c["pass"])

    result.update({
        "available": True,
        "series": series,
        "sun_events": [
            {"sunrise": e["sunrise"], "solar_noon": e["solar_noon"], "sunset": e["sunset"]}
            for e in events
        ],
        "metrics": {
            "lag_levels": lag_levels,
            "lag_changes": lag_changes,
            "best_lag": best_lag,
            "best_r": round(best_r, 2) if best_lag else None,
            "ratio_early": ratio_early,
            "ratio_late": ratio_late,
            "ratio_hours": {"early": n_early, "late": n_late},
            "onset_delay_h": onset_delay,
            "day_half_life_min": day_hl,
            "night_half_life_min": night_hl,
            "outdoor_cooling_c": outdoor_cooling,
        },
        "checks": checks,
        "score": passed,
        "verdict": (
            f"{passed} of {len(checks)} timing checks support the theory. "
            + ("Strong timing evidence." if passed >= 4 else "Mixed or insufficient evidence." if passed >= 2 else "The timing does not support it.")
            + " Direct proof of a stack draught needs an indoor temperature/RH/CO2 sensor."
        ),
    })
    return result

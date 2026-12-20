"""Safe fan controller, online learner glue and bounded exploration.

Design rules (see plan.md Parts 1 & 2):

* Default off: ``AQI_CONTROL_ENABLED=0`` means no device commands at all;
  the controller still computes and logs shadow recommendations.
* ``AQI_CONTROL_DRY_RUN=1`` (default) logs ``dry_run`` and never calls the
  device.
* Live actuation requires BOTH ``AQI_CONTROL_ENABLED=1`` and
  ``AQI_CONTROL_DRY_RUN=0`` plus settings ``control_mode='auto'`` for the
  policy; manual API commands still need the master switch and fresh data.
* Hard-coded safety shield: speeds 1..3 only, never auto power-off, stale
  feed / MQTT down / fail-safe holds, dwell/cooldown/rate limits, manual
  override wins for 30 minutes, >55 µg/m³ forces max speed immediately,
  indoor source rise forces max speed temporarily.
* ``OnlineRoomModel`` learns only from valid minute transitions
  (``sample_count >= 3``, gap <= 2 min, same speed, device on, fresh feed).
* Exploratory speed blocks are opt-in (``AQI_EXPLORATION_ENABLED=1``) and
  abort on PM2.5 > 35 or a rapid rise.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from room_model import OnlineRoomModel

LOG = logging.getLogger("aqi.control")

SPEEDS = (1, 2, 3)
DEVICE_MODES = ("auto", "manual", "sleep", "qsense")
CONTROL_MODES = ("manual", "auto")
POLICY_VERSIONS = ("rule-v1", "learned-v1")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float, minimum: float | None = None, maximum: float | None = None) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        value = default
    else:
        try:
            value = float(raw)
        except ValueError:
            value = default
    if not math.isfinite(value):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _env_int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        value = default
    else:
        try:
            value = int(float(raw))
        except ValueError:
            value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _env_cycle(name: str, default: tuple[int, ...]) -> tuple[int, ...]:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    values = []
    for part in raw.split(","):
        try:
            speed = int(part.strip())
        except ValueError:
            continue
        if speed in SPEEDS and speed not in values:
            values.append(speed)
    return tuple(values) or default


@dataclass(frozen=True)
class ControlConfig:
    enabled: bool = False
    dry_run: bool = True
    target_pm25: float = 40.0
    max_fan_speed: int = 3
    min_dwell_seconds: float = 120.0
    cooldown_seconds: float = 60.0
    max_commands_per_hour: int = 20
    override_seconds: float = 1800.0
    stale_after_seconds: float = 180.0
    hard_cap_pm25: float = 55.0
    source_rise_pm25: float = 15.0
    max_consecutive_errors: int = 3
    exploration_enabled: bool = False
    exploration_block_seconds: float = 1800.0
    exploration_clean_pm25: float = 30.0
    exploration_stable_seconds: float = 1800.0
    exploration_abort_pm25: float = 35.0
    exploration_rise_pm25: float = 10.0
    exploration_day_cycle: tuple[int, ...] = (2, 3)
    exploration_night_cycle: tuple[int, ...] = (1,)
    night_start_hour: int = 22
    night_end_hour: int = 6
    tz_offset_minutes: int = 330
    policy_version: str = "rule-v1"
    learned_horizon_minutes: int = 30
    learned_margin: float = 3.0
    model_min_updates: int = 60
    model_min_per_speed: int = 15

    @classmethod
    def from_env(cls) -> "ControlConfig":
        raw_policy = (os.getenv("AQI_POLICY_VERSION") or "rule-v1").strip().lower()
        return cls(
            enabled=_env_bool("AQI_CONTROL_ENABLED", False),
            dry_run=_env_bool("AQI_CONTROL_DRY_RUN", True),
            target_pm25=_env_float("AQI_TARGET_PM25", 40.0, 20.0, 100.0),
            max_fan_speed=_env_int("AQI_MAX_FAN_SPEED", 3, 1, 3),
            min_dwell_seconds=_env_float("AQI_MIN_DWELL_SECONDS", 120.0, 0.0),
            cooldown_seconds=_env_float("AQI_COMMAND_COOLDOWN_SECONDS", 60.0, 0.0),
            max_commands_per_hour=_env_int("AQI_MAX_COMMANDS_PER_HOUR", 20, 1, 200),
            override_seconds=_env_float("AQI_MANUAL_OVERRIDE_SECONDS", 1800.0, 0.0),
            stale_after_seconds=_env_float("AQI_STALE_AFTER_SECONDS", 180.0, 1.0),
            hard_cap_pm25=_env_float("AQI_HARD_CAP_PM25", 55.0, 1.0),
            source_rise_pm25=_env_float("AQI_SOURCE_RISE_PM25", 15.0, 1.0),
            max_consecutive_errors=_env_int("AQI_MAX_CONSECUTIVE_ERRORS", 3, 1, 20),
            exploration_enabled=_env_bool("AQI_EXPLORATION_ENABLED", False),
            exploration_block_seconds=_env_float("AQI_EXPLORATION_BLOCK_SECONDS", 1800.0, 60.0),
            exploration_clean_pm25=_env_float("AQI_EXPLORATION_CLEAN_PM25", 30.0, 1.0, 100.0),
            exploration_stable_seconds=_env_float("AQI_EXPLORATION_STABLE_SECONDS", 1800.0, 60.0),
            exploration_abort_pm25=_env_float("AQI_EXPLORATION_ABORT_PM25", 35.0, 1.0),
            exploration_rise_pm25=_env_float("AQI_EXPLORATION_RISE_PM25", 10.0, 1.0),
            exploration_day_cycle=_env_cycle("AQI_EXPLORATION_DAY_CYCLE", (2, 3)),
            exploration_night_cycle=_env_cycle("AQI_EXPLORATION_NIGHT_CYCLE", (1,)),
            night_start_hour=_env_int("AQI_NIGHT_START_HOUR", 22, 0, 23),
            night_end_hour=_env_int("AQI_NIGHT_END_HOUR", 6, 0, 23),
            tz_offset_minutes=_env_int("AQI_TZ_OFFSET_MINUTES", 330, -720, 840),
            policy_version=(
                raw_policy if raw_policy in POLICY_VERSIONS else "rule-v1"
            ),
            learned_horizon_minutes=_env_int("AQI_LEARNED_HORIZON_MINUTES", 30, 5, 60),
            learned_margin=_env_float("AQI_LEARNED_MARGIN", 3.0, 0.0, 20.0),
            model_min_updates=_env_int("AQI_MODEL_MIN_UPDATES", 60, 1, 100000),
            model_min_per_speed=_env_int("AQI_MODEL_MIN_PER_SPEED", 15, 1, 100000),
        )


# --------------------------------------------------------------------------- #
# Pure policy helpers
# --------------------------------------------------------------------------- #


def validate_speed(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value in SPEEDS else None


def validate_device_mode(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    mode = value.strip().lower()
    return mode if mode in DEVICE_MODES else None


def validate_control_mode(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    mode = value.strip().lower()
    return mode if mode in CONTROL_MODES else None


def validate_policy_version(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    version = value.strip().lower()
    return version if version in POLICY_VERSIONS else None


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _clamp_speed(value: int) -> int:
    return max(1, min(3, int(value)))


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def read_device_state(purifier: Any) -> dict[str, Any]:
    """Extract the state fields stored in readings/control APIs."""
    reported = getattr(purifier, "reported_state", None)
    if not isinstance(reported, dict):
        reported = {}

    def attr(name: str) -> Any:
        try:
            return getattr(purifier, name)
        except Exception:  # noqa: BLE001 - device property errors become unknown
            return None

    def to_int(value: Any) -> int | None:
        number = _finite(value)
        return int(number) if number is not None else None

    mode = attr("mode")
    if isinstance(mode, str):
        mode = mode.lower()
    return {
        "is_on": attr("is_on"),
        "fan_speed": to_int(attr("fan_speed")),
        "mode": mode,
        "child_lock": attr("is_child_lock_on"),
        "filter_life": attr("filter_life_percent"),
        "aqi_state": reported.get("aqiStatus_state"),
        "occupancy": reported.get("geoFence_state"),
        "filter_time_remaining": to_int(reported.get("filterReset_timeRemaining")),
        "error_state": reported.get("errorReport_state"),
        "signal_strength": to_int(reported.get("signal_strength")),
    }


def decide_rule(
    pm25: Any,
    current_speed: Any,
    target: float,
    max_speed: int,
    *,
    hard_cap_pm25: float = 55.0,
) -> dict[str, Any]:
    """Rule baseline with hysteresis and the hard safety cap."""
    max_speed = _clamp_speed(max_speed)
    speed = validate_speed(current_speed if isinstance(current_speed, int) else None)
    if speed is None:
        return {"speed": None, "reason": "unknown_speed", "hard_cap": False}
    pm = _finite(pm25)
    if pm is None:
        return {"speed": None, "reason": "no_pm25", "hard_cap": False}
    if pm > hard_cap_pm25:
        # The hard cap always wins over the optional max-speed preference.
        return {"speed": 3, "reason": "hard_cap", "hard_cap": True}
    if pm > target + 5.0:
        speed = min(max_speed, speed + 1)
        reason = "turn_up"
    elif pm < target - 10.0:
        speed = max(1, speed - 1)
        reason = "turn_down"
    else:
        reason = "hold_hysteresis"
    if speed > max_speed:
        speed = max_speed
        reason = "max_fan_speed"
    return {"speed": speed, "reason": reason, "hard_cap": False}


def decide_learned(
    model: OnlineRoomModel,
    pm25: Any,
    outdoor_pm25: Any,
    target: float,
    max_speed: int,
    *,
    horizon_minutes: int = 30,
    margin: float = 3.0,
    hard_cap_pm25: float = 55.0,
) -> dict[str, Any]:
    """MPC-lite: lowest speed whose pessimistic 15–30 min prediction fits."""
    max_speed = _clamp_speed(max_speed)
    pm = _finite(pm25)
    if pm is None:
        return {"speed": None, "reason": "no_pm25", "ready": model.ready(), "predictions": {}}
    if pm > hard_cap_pm25:
        # Safety hard cap applies even before the model is ready.
        return {"speed": 3, "reason": "hard_cap", "hard_cap": True, "ready": model.ready(), "predictions": {}}
    if not model.ready():
        return {"speed": None, "reason": "model_not_ready", "ready": False, "predictions": {}}
    outdoor = _finite(outdoor_pm25)
    if outdoor is None:
        return {"speed": None, "reason": "outdoor_missing", "ready": True, "predictions": {}}
    predictions = model.predictions(pm, outdoor, horizon_minutes=horizon_minutes)
    threshold = target - margin
    chosen = None
    for speed in range(1, max_speed + 1):
        info = predictions.get(speed)
        if info is not None and info["worst_15_30m"] <= threshold:
            chosen = speed
            break
    if chosen is None:
        return {
            "speed": max_speed,
            "reason": "no_speed_meets_target",
            "ready": True,
            "predictions": predictions,
        }
    return {
        "speed": chosen,
        "reason": "predicted_within_margin",
        "ready": True,
        "predictions": predictions,
    }


def detect_source_rise(
    readings: list[dict[str, Any]],
    *,
    rise: float = 15.0,
    window_minutes: int = 5,
    require_samples: bool = True,
) -> bool:
    """True when PM2.5 rises by more than ``rise`` within the recent window."""
    points: list[tuple[int, float]] = []
    for row in readings:
        if not isinstance(row, dict):
            continue
        if require_samples:
            count = row.get("sample_count")
            try:
                if count is not None and int(count) < 3:
                    continue
            except (TypeError, ValueError):
                continue
        try:
            minute = int(row["minute"])
        except (KeyError, TypeError, ValueError):
            continue
        value = row.get("avg_pm25")
        if value is None:
            value = row.get("pm25")
        pm = _finite(value)
        if pm is None:
            continue
        points.append((minute, pm))
    if len(points) < 2:
        return False
    points.sort(key=lambda item: item[0])
    latest_minute, latest_pm = points[-1]
    window = [pm for minute, pm in points if minute >= latest_minute - window_minutes * 60]
    if len(window) < 2:
        return False
    return (latest_pm - min(window)) > rise


def is_night(
    now: float,
    *,
    tz_offset_minutes: int = 330,
    start_hour: int = 22,
    end_hour: int = 6,
) -> bool:
    hour = (datetime.fromtimestamp(now, timezone.utc) + timedelta(minutes=tz_offset_minutes)).hour
    if start_hour == end_hour:
        return False
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    return hour >= start_hour or hour < end_hour


def _stable_clean(
    rows: list[dict[str, Any]],
    latest_minute: int,
    stable_seconds: float,
    threshold: float,
) -> bool:
    """Require continuous valid readings below ``threshold`` for the window."""
    start = int(latest_minute) - int(stable_seconds)
    minutes = max(1, int(round(stable_seconds / 60.0)))
    points: list[tuple[int, float]] = []
    last_minute: int | None = None
    for row in sorted(rows, key=lambda item: int(item.get("minute", 0))):
        try:
            minute = int(row["minute"])
        except (KeyError, TypeError, ValueError):
            continue
        if minute < start or minute > int(latest_minute):
            continue
        count = row.get("sample_count")
        try:
            if count is not None and int(count) < 3:
                return False
        except (TypeError, ValueError):
            return False
        value = row.get("avg_pm25")
        if value is None:
            value = row.get("pm25")
        pm = _finite(value)
        if pm is None or pm >= threshold:
            return False
        if last_minute is not None and minute - last_minute > 120:
            return False
        points.append((minute, pm))
        last_minute = minute
    if not points:
        return False
    if int(latest_minute) - points[-1][0] > 120:
        return False
    if points[0][0] > start + 120:
        return False
    if len(points) < max(2, int(minutes * 0.9)):
        return False
    return (points[-1][0] - points[0][0]) >= max(0, int(stable_seconds) - 120)


class Controller:
    """Serialises all device commands and runs the per-minute policy tick."""

    def __init__(
        self,
        hub: Any,
        store: Any,
        *,
        config: ControlConfig | None = None,
        model: OnlineRoomModel | None = None,
    ) -> None:
        self.hub = hub
        self.store = store
        self.config = config or ControlConfig.from_env()
        self.purifier: Any = None
        self.listener: Any = None
        self.lock = asyncio.Lock()
        self.model = model or self._load_model()
        self.last_command_at: float | None = None
        self.last_command_result: dict[str, Any] | None = None
        self.last_speed_change_at: float | None = None
        self.command_times: deque[float] = deque()
        self.consecutive_errors = 0
        self.fail_safe = False
        self._last_tick_wall_minute: int | None = None
        self._last_decision: dict[str, Any] | None = None

    # -- model persistence / settings --------------------------------------- #

    def _load_model(self) -> OnlineRoomModel:
        stored = None
        try:
            stored = self.store.get_setting("room_model_v1")
        except Exception:  # noqa: BLE001
            stored = None
        overrides = {
            "ready_min_updates": self.config.model_min_updates,
            "ready_min_per_speed": self.config.model_min_per_speed,
        }
        return OnlineRoomModel.from_dict(stored, **overrides)

    def _save_model(self) -> None:
        self.store.set_setting("room_model_v1", self.model.to_dict())

    def target_pm25(self) -> float:
        raw = self.store.get_setting("target_pm25", self.config.target_pm25)
        value = _finite(raw)
        if value is None:
            return self.config.target_pm25
        return max(20.0, min(100.0, value))

    def max_fan_speed(self) -> int:
        raw = self.store.get_setting("max_fan_speed", self.config.max_fan_speed)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = self.config.max_fan_speed
        return max(1, min(3, value))

    def policy_version(self) -> str:
        raw = self.store.get_setting("policy_version", self.config.policy_version)
        if isinstance(raw, str):
            normalized = validate_policy_version(raw)
            if normalized is not None:
                return normalized
        return "rule-v1"

    def control_mode(self) -> str:
        raw = self.store.get_setting("control_mode", "manual")
        mode = validate_control_mode(raw)
        return mode or "manual"

    def _override_until(self) -> float:
        value = _finite(self.store.get_setting("override_until", 0.0))
        return value or 0.0

    def _exploration_state(self) -> dict[str, Any]:
        raw = self.store.get_setting("exploration_state", {})
        return dict(raw) if isinstance(raw, dict) else {}

    def _save_exploration_state(self, state: dict[str, Any]) -> None:
        self.store.set_setting("exploration_state", state)

    @property
    def attached(self) -> bool:
        return self.purifier is not None

    def attach(self, purifier: Any, listener: Any = None) -> None:
        self.purifier = purifier
        self.listener = listener
        self.consecutive_errors = 0
        self.fail_safe = False

    def detach(self) -> None:
        self.purifier = None
        self.listener = None

    # -- context helpers ---------------------------------------------------- #

    def _freshness(self, now: float | None = None) -> dict[str, Any]:
        fn = getattr(self.hub, "freshness_status", None)
        if callable(fn):
            try:
                result = fn(now) if now is not None else fn()
                if isinstance(result, dict):
                    return result
            except TypeError:
                result = fn()
                if isinstance(result, dict):
                    return result
        status = getattr(self.hub, "status", {}) or {}
        fresh = bool(status.get("fresh", False))
        return {
            "fresh": fresh,
            "stale": not fresh,
            "reason": status.get("stale_reason") or (None if fresh else "stale_data"),
            "age_seconds": None,
            "stale_after_seconds": self.config.stale_after_seconds,
        }

    def _mqtt_ok(self) -> bool:
        status = getattr(self.hub, "status", {}) or {}
        return status.get("mqtt") == "connected"

    def _device_available(self) -> bool:
        if self.purifier is None:
            return False
        try:
            if hasattr(self.purifier, "is_online") and not self.purifier.is_online:
                return False
        except Exception:  # noqa: BLE001
            return False
        return True

    def _context(self) -> tuple[Any, Any, dict[str, Any] | None]:
        try:
            latest = self.store.latest()
        except Exception:  # noqa: BLE001
            latest = None
        if not isinstance(latest, dict):
            return None, None, None
        pm = latest.get("avg_pm25")
        if pm is None:
            pm = latest.get("pm25")
        pm = _finite(pm)
        outdoor = None
        try:
            outdoor = self.store.outdoor_for_minute(latest.get("minute"))
        except Exception:  # noqa: BLE001
            outdoor = None
        if outdoor is None:
            current = self.store.get_setting("outdoor_current")
            if isinstance(current, dict):
                outdoor = _finite(current.get("pm25"))
        return pm, _finite(outdoor), latest

    def _publish_control(self) -> None:
        publish = getattr(self.hub, "publish", None)
        if callable(publish):
            try:
                publish({"type": "control", "data": self.snapshot()})
            except Exception:  # noqa: BLE001
                LOG.debug("Could not publish control snapshot", exc_info=True)

    def _update_hub_state(self, minute: int | None = None) -> None:
        if self.purifier is None:
            return
        update = getattr(self.hub, "update_state", None)
        if not callable(update):
            return
        state = read_device_state(self.purifier)
        try:
            if minute is not None:
                try:
                    update(state, ts=minute)
                except TypeError:
                    update(state)
            else:
                update(state)
        except Exception:  # noqa: BLE001
            LOG.debug("Could not update hub state after command", exc_info=True)

    # -- command validation / logging --------------------------------------- #

    @staticmethod
    def _validate_action(action: Any, value: Any, actor: str, confirm: bool) -> tuple[Any, str | None]:
        if action == "fan":
            speed = validate_speed(value)
            if speed is None:
                return None, "invalid_speed"
            return speed, None
        if action == "mode":
            mode = validate_device_mode(value)
            if mode is None:
                return None, "invalid_mode"
            return mode, None
        if action == "power":
            if not isinstance(value, bool):
                return None, "invalid_power"
            if value is False:
                if actor == "auto":
                    return None, "auto_power_off_forbidden"
                if confirm is not True:
                    return None, "confirm_required"
            return value, None
        return None, "invalid_action"

    def _log_attempt(
        self,
        *,
        actor: str,
        action: Any,
        value: Any,
        reason: Any,
        result: str,
        error: str | None = None,
        pm: Any = None,
        outdoor: Any = None,
        policy: str | None = None,
        exploration: bool = False,
        recommended_speed: int | None = None,
        baseline_speed: int | None = None,
        learned_speed: int | None = None,
        predicted_pm25: float | None = None,
        at: float | None = None,
        log_action: str | None = None,
    ) -> dict[str, Any]:
        log_action_value = log_action or (action if isinstance(action, str) and action else "unknown")
        try:
            self.store.log_control(
                actor=actor,
                action=log_action_value,
                value=value,
                reason=reason if isinstance(reason, str) else str(reason) if reason is not None else None,
                result=result,
                error=error,
                pm25=pm,
                outdoor_pm25=outdoor,
                policy=policy,
                exploration=1 if exploration else 0,
                recommended_speed=recommended_speed,
                baseline_speed=baseline_speed,
                learned_speed=learned_speed,
                predicted_pm25=predicted_pm25,
                at=at,
            )
        except Exception:  # noqa: BLE001 - logging must not break safety
            LOG.warning("Could not write control_log", exc_info=True)
        item = {
            "ok": result in ("ok", "dry_run"),
            "result": result,
            "action": log_action_value,
            "value": value,
            "reason": reason,
            "error": error,
        }
        if log_action_value in ("fan", "mode", "power"):
            self.last_command_result = item
        return item

    # -- manual commands ---------------------------------------------------- #

    async def command(
        self,
        action: str,
        value: Any,
        *,
        actor: str = "user",
        reason: str = "manual",
        confirm: bool = False,
        now: float | None = None,
    ) -> dict[str, Any]:
        async with self.lock:
            return await self._command_locked(
                action, value, actor=actor, reason=reason, confirm=confirm, now=now
            )

    async def _command_locked(
        self,
        action: str,
        value: Any,
        *,
        actor: str,
        reason: str,
        confirm: bool,
        now: float | None,
        policy: str | None = None,
        exploration: bool = False,
        from_policy: bool = False,
    ) -> dict[str, Any]:
        at = time.time() if now is None else float(now)
        pm, outdoor, latest = self._context()
        normalized, validation_error = self._validate_action(action, value, actor, confirm)
        if validation_error:
            return self._log_attempt(
                actor=actor,
                action=action,
                value=value,
                reason=validation_error,
                result="rejected",
                error=validation_error,
                pm=pm,
                outdoor=outdoor,
                policy=policy,
                exploration=exploration,
                at=at,
            )

        # Master switch and safety shield come before dry-run and rate limits.
        if not self.config.enabled:
            return self._log_attempt(
                actor=actor,
                action=action,
                value=normalized,
                reason="control_disabled",
                result="rejected",
                error="control_disabled",
                pm=pm,
                outdoor=outdoor,
                policy=policy,
                exploration=exploration,
                at=at,
            )
        freshness = self._freshness(at)
        if not freshness.get("fresh"):
            return self._log_attempt(
                actor=actor,
                action=action,
                value=normalized,
                reason="stale_data",
                result="rejected",
                error="stale_data",
                pm=pm,
                outdoor=outdoor,
                policy=policy,
                exploration=exploration,
                at=at,
            )
        if not self._mqtt_ok():
            return self._log_attempt(
                actor=actor,
                action=action,
                value=normalized,
                reason="mqtt_down",
                result="rejected",
                error="mqtt_down",
                pm=pm,
                outdoor=outdoor,
                policy=policy,
                exploration=exploration,
                at=at,
            )
        if not self._device_available():
            return self._log_attempt(
                actor=actor,
                action=action,
                value=normalized,
                reason="device_unavailable",
                result="rejected",
                error="device_unavailable",
                pm=pm,
                outdoor=outdoor,
                policy=policy,
                exploration=exploration,
                at=at,
            )
        if self.fail_safe:
            return self._log_attempt(
                actor=actor,
                action=action,
                value=normalized,
                reason="fail_safe",
                result="rejected",
                error="fail_safe",
                pm=pm,
                outdoor=outdoor,
                policy=policy,
                exploration=exploration,
                at=at,
            )
        if self.config.dry_run:
            result = self._log_attempt(
                actor=actor,
                action=action,
                value=normalized,
                reason=reason,
                result="dry_run",
                error=None,
                pm=pm,
                outdoor=outdoor,
                policy=policy,
                exploration=exploration,
                at=at,
            )
            self._publish_control()
            return result

        rate_error = self._rate_limit_reason(at)
        if rate_error:
            return self._log_attempt(
                actor=actor,
                action=action,
                value=normalized,
                reason=rate_error,
                result="rejected",
                error=rate_error,
                pm=pm,
                outdoor=outdoor,
                policy=policy,
                exploration=exploration,
                at=at,
            )

        outcome = await self._execute_locked(action, normalized, at)
        if outcome.get("ok"):
            if actor == "user" and action == "fan" and self.control_mode() == "auto" and not from_policy:
                self.store.set_setting("override_until", at + self.config.override_seconds)
            result = self._log_attempt(
                actor=actor,
                action=action,
                value=normalized,
                reason=reason,
                result="ok",
                error=None,
                pm=pm,
                outdoor=outdoor,
                policy=policy,
                exploration=exploration,
                at=at,
                recommended_speed=normalized if action == "fan" else None,
            )
        else:
            result = self._log_attempt(
                actor=actor,
                action=action,
                value=normalized,
                reason=reason,
                result="error",
                error=outcome.get("error") or "device_error",
                pm=pm,
                outdoor=outdoor,
                policy=policy,
                exploration=exploration,
                at=at,
                recommended_speed=normalized if action == "fan" else None,
            )
        if outcome.get("path"):
            result["path"] = outcome["path"]
        self._publish_control()
        return result

    # -- policy mode / target ---------------------------------------------- #

    async def set_control_mode(self, mode: Any, *, now: float | None = None) -> dict[str, Any]:
        normalized = validate_control_mode(mode)
        if normalized is None:
            return {"ok": False, "result": "rejected", "error": "invalid_mode"}
        async with self.lock:
            at = time.time() if now is None else float(now)
            self.store.set_setting("control_mode", normalized)
            self.store.set_setting("override_until", 0.0)
            pm, outdoor, _ = self._context()
            result = self._log_attempt(
                actor="user",
                action="config",
                value=normalized,
                reason="set_control_mode",
                result="ok",
                error=None,
                pm=pm,
                outdoor=outdoor,
                at=at,
                log_action="config",
            )
            self._publish_control()
            return {**result, "mode": normalized, "snapshot": self.snapshot()}

    async def set_policy(self, version: Any) -> dict[str, Any]:
        normalized = validate_policy_version(version)
        if normalized is None:
            return {"ok": False, "result": "rejected", "error": "invalid_policy_version"}
        async with self.lock:
            self.store.set_setting("policy_version", normalized)
            pm, outdoor, _ = self._context()
            result = self._log_attempt(
                actor="user",
                action="config",
                value=normalized,
                reason="set_policy_version",
                result="ok",
                error=None,
                pm=pm,
                outdoor=outdoor,
                log_action="config",
            )
            self._publish_control()
            return {
                **result,
                "policy_version": normalized,
                "snapshot": self.snapshot(),
            }

    async def set_target(
        self,
        target: Any,
        *,
        max_fan_speed: Any = None,
        policy_version: Any = None,
    ) -> dict[str, Any]:
        value = _finite(target)
        if value is None or value < 20.0 or value > 100.0:
            return {"ok": False, "result": "rejected", "error": "invalid_target"}
        speed_cap = None
        if max_fan_speed is not None:
            speed_cap = validate_speed(max_fan_speed)
            if speed_cap is None:
                return {"ok": False, "result": "rejected", "error": "invalid_max_fan_speed"}
        version = None
        if policy_version is not None:
            version = validate_policy_version(policy_version)
            if version is None:
                return {"ok": False, "result": "rejected", "error": "invalid_policy_version"}
        async with self.lock:
            self.store.set_setting("target_pm25", value)
            if speed_cap is not None:
                self.store.set_setting("max_fan_speed", speed_cap)
            if version is not None:
                self.store.set_setting("policy_version", version)
            self._publish_control()
            return {
                "ok": True,
                "target_pm25": value,
                "max_fan_speed": self.max_fan_speed(),
                "policy_version": self.policy_version(),
                "snapshot": self.snapshot(),
            }

    # -- execution / failure handling -------------------------------------- #

    def _rate_limit_reason(self, now: float) -> str | None:
        if self.last_command_at is not None and (now - self.last_command_at) < self.config.cooldown_seconds:
            return "cooldown"
        while self.command_times and (now - self.command_times[0]) > 3600:
            self.command_times.popleft()
        if len(self.command_times) >= self.config.max_commands_per_hour:
            return "rate_limit"
        return None

    def _dwell_ok(self, now: float) -> bool:
        if self.last_speed_change_at is None:
            return True
        return (now - self.last_speed_change_at) >= self.config.min_dwell_seconds

    async def _refresh_purifier(self) -> None:
        if self.purifier is None:
            raise RuntimeError("device_unavailable")
        refresh = getattr(self.purifier, "refresh", None)
        if callable(refresh):
            value = refresh()
            if asyncio.iscoroutine(value):
                await value

    async def _verify_state(self, action: str, value: Any) -> bool:
        if self.purifier is None:
            return False
        try:
            await self._refresh_purifier()
            if action == "fan":
                return int(getattr(self.purifier, "fan_speed")) == int(value)
            if action == "mode":
                current = getattr(self.purifier, "mode")
                return isinstance(current, str) and current.lower() == str(value).lower()
            if action == "power":
                return bool(getattr(self.purifier, "is_on")) is bool(value)
        except Exception:  # noqa: BLE001
            return False
        return False

    async def _fallback_publish(self, action: str, value: Any) -> None:
        if self.listener is None or not hasattr(self.listener, "publish_service_command"):
            raise RuntimeError("no_mqtt_listener")
        if action == "fan":
            service, command, params = "fanSpeedControl", "speed", {"speed": str(int(value))}
        elif action == "mode":
            service, command, params = "fanControlMode", "state", {"state": str(value)}
        elif action == "power":
            service, command, params = "lcSwitchControl", "power", {"power": "on" if value else "off"}
        else:
            raise RuntimeError("invalid_action")
        kwargs: dict[str, Any] = {
            "device_uuid": getattr(self.purifier, "device_id", None) or "unknown",
            "service": service,
            "command": command,
            "parameters": params,
        }
        unit_uuid = getattr(self.purifier, "unit_id", None)
        if unit_uuid is not None:
            kwargs["unit_uuid"] = unit_uuid
        await self.listener.publish_service_command(**kwargs)

    async def _execute_locked(self, action: str, value: Any, now: float) -> dict[str, Any]:
        errors: list[str] = []
        success_path: str | None = None
        try:
            if action == "fan":
                await self.purifier.set_fan_speed(int(value))
            elif action == "mode":
                await self.purifier.set_mode(str(value))
            elif action == "power":
                if value:
                    await self.purifier.turn_on()
                else:
                    await self.purifier.turn_off()
            if await self._verify_state(action, value):
                success_path = "rest"
            else:
                errors.append("rest: state not confirmed")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"rest: {exc}")

        if success_path is None and self.listener is not None:
            try:
                await self._fallback_publish(action, value)
                if await self._verify_state(action, value):
                    success_path = "mqtt_fallback"
                else:
                    errors.append("mqtt_fallback: state not confirmed")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"mqtt_fallback: {exc}")

        if success_path is not None:
            self.consecutive_errors = 0
            self.fail_safe = False
            self.last_command_at = now
            self.command_times.append(now)
            if action == "fan":
                self.last_speed_change_at = now
            status = getattr(self.hub, "status", None)
            if isinstance(status, dict):
                status.pop("control_error", None)
            _, _, latest = self._context()
            minute = latest.get("minute") if isinstance(latest, dict) else None
            self._update_hub_state(minute)
            return {"ok": True, "result": "ok", "path": success_path}

        error = "; ".join(errors) or "device_error"
        self.consecutive_errors += 1
        if self.consecutive_errors >= self.config.max_consecutive_errors:
            self.fail_safe = True
        status = getattr(self.hub, "status", None)
        if isinstance(status, dict):
            status["control_error"] = error
        return {"ok": False, "result": "error", "error": error}

    # -- learning ----------------------------------------------------------- #

    def _learn_from_transition(self, latest: dict[str, Any], now: float) -> bool:
        if not self._freshness(now).get("fresh", False):
            return False
        try:
            rows = self.store.last_readings(2)
        except Exception:  # noqa: BLE001
            return False
        if len(rows) < 2:
            return False
        previous, current = rows[-2], rows[-1]
        try:
            if int(current["minute"]) != int(latest["minute"]):
                return False
            dt_seconds = int(current["minute"]) - int(previous["minute"])
            if dt_seconds not in (60, 120):
                return False
            # A command rewrites the current reading row's device state; skip
            # any transition whose starting minute could have mixed speeds.
            if self.last_command_at is not None:
                command_minute = int(self.last_command_at // 60) * 60
                if int(previous["minute"]) <= command_minute:
                    return False
            if int(previous.get("sample_count") or 0) < 3 or int(current.get("sample_count") or 0) < 3:
                return False
        except (KeyError, TypeError, ValueError):
            return False
        if not (_truthy(previous.get("is_on")) and _truthy(current.get("is_on"))):
            return False
        speed = previous.get("fan_speed")
        if speed not in SPEEDS or current.get("fan_speed") != speed:
            return False
        pm_a = previous.get("avg_pm25")
        if pm_a is None:
            pm_a = previous.get("pm25")
        pm_b = current.get("avg_pm25")
        if pm_b is None:
            pm_b = current.get("pm25")
        try:
            outdoor = self.store.outdoor_for_minute(int(previous["minute"]))
        except Exception:  # noqa: BLE001
            outdoor = None
        if outdoor is None:
            return False
        updated = self.model.update(
            _finite(pm_a),
            _finite(pm_b),
            outdoor,
            int(speed),
            dt_min=dt_seconds / 60.0,
            minute=int(current["minute"]),
        )
        if updated:
            self._save_model()
        return updated

    # -- exploration -------------------------------------------------------- #

    def _plan_exploration(
        self,
        *,
        now: float,
        latest_minute: int,
        pm: float | None,
        current_speed: int | None,
        policy_speed: int | None,
        max_speed: int,
        feed_ok: bool,
        mode: str,
        recent_rows: list[dict[str, Any]],
        source_rise: bool,
    ) -> dict[str, Any]:
        state = self._exploration_state()
        active = bool(state.get("active"))
        block_speed = state.get("speed")
        if active and (not isinstance(block_speed, int) or block_speed not in SPEEDS or block_speed > max_speed):
            active = False
        can_run = (
            self.config.exploration_enabled
            and self.config.enabled
            and not self.config.dry_run
            and mode == "auto"
            and feed_ok
            and self._device_available()
            and pm is not None
            and current_speed in SPEEDS
        )
        night = is_night(
            now,
            tz_offset_minutes=self.config.tz_offset_minutes,
            start_hour=self.config.night_start_hour,
            end_hour=self.config.night_end_hour,
        )
        if active:
            if not self.config.exploration_enabled:
                abort_reason: str | None = "exploration_disabled"
            elif not feed_ok or pm is None or current_speed is None:
                # Safety hold handles this minute; leave block state intact.
                return {"exploration": False, "speed": None, "reason": None}
            elif pm > self.config.exploration_abort_pm25:
                abort_reason = "pm25_above_abort"
            elif source_rise or detect_source_rise(
                recent_rows, rise=self.config.exploration_rise_pm25, window_minutes=5
            ):
                abort_reason = "rapid_rise"
            elif night and block_speed == 1 and pm > 25.0:
                abort_reason = "night_floor"
            else:
                abort_reason = None
            if abort_reason is not None:
                state.update({
                    "active": False,
                    "ended_at": now,
                    "end_reason": abort_reason,
                    "last_speed": block_speed,
                    "cooldown_until": now + 300.0,
                })
                self._save_exploration_state(state)
                restore = policy_speed if policy_speed in SPEEDS else current_speed
                return {
                    "exploration": False,
                    "speed": restore,
                    "reason": f"exploration_aborted:{abort_reason}",
                    "bypass_dwell": True,
                }
            elapsed = now - float(state.get("started_at", now) or now)
            if elapsed >= self.config.exploration_block_seconds:
                state.update({
                    "active": False,
                    "ended_at": now,
                    "end_reason": "block_complete",
                    "last_speed": block_speed,
                    "cooldown_until": now + 60.0,
                })
                self._save_exploration_state(state)
                return {"exploration": False, "speed": None, "reason": None}
            return {
                "exploration": True,
                "speed": block_speed,
                "reason": f"exploration_block_{block_speed}",
            }

        if not can_run:
            return {"exploration": False, "speed": None, "reason": None}
        try:
            if now < float(state.get("cooldown_until", 0.0) or 0.0):
                return {"exploration": False, "speed": None, "reason": None}
        except (TypeError, ValueError):
            pass
        clean_threshold = self.config.exploration_clean_pm25
        if night:
            entry_limit = min(clean_threshold, 25.0)
            if pm is None or pm > entry_limit:
                return {"exploration": False, "speed": None, "reason": None}
            if not _stable_clean(recent_rows, latest_minute, self.config.exploration_stable_seconds, clean_threshold):
                return {"exploration": False, "speed": None, "reason": None}
            cycle = self.config.exploration_night_cycle
        else:
            if pm is None or pm > clean_threshold:
                return {"exploration": False, "speed": None, "reason": None}
            if not _stable_clean(recent_rows, latest_minute, self.config.exploration_stable_seconds, clean_threshold):
                return {"exploration": False, "speed": None, "reason": None}
            cycle = self.config.exploration_day_cycle
        cycle = tuple(s for s in cycle if 1 <= s <= max_speed)
        if not cycle:
            return {"exploration": False, "speed": None, "reason": None}
        try:
            index = int(state.get("cycle_index", 0) or 0) % len(cycle)
        except (TypeError, ValueError):
            index = 0
        speed = cycle[index]
        state.update({
            "active": True,
            "speed": speed,
            "started_at": now,
            "baseline_speed": current_speed,
            "cycle_index": (index + 1) % len(cycle),
        })
        self._save_exploration_state(state)
        return {
            "exploration": True,
            "speed": speed,
            "reason": f"exploration_start_{speed}",
        }

    # -- per-minute policy tick -------------------------------------------- #

    async def tick(self, now: float | None = None, *, force: bool = False) -> dict[str, Any]:
        async with self.lock:
            at = time.time() if now is None else float(now)
            wall_minute = int(at // 60)
            if not force and self._last_tick_wall_minute == wall_minute and self._last_decision is not None:
                return self._last_decision
            decision = await self._tick_locked(at)
            self._last_tick_wall_minute = wall_minute
            self._last_decision = decision
            return decision

    async def _tick_locked(self, now: float) -> dict[str, Any]:
        target = self.target_pm25()
        max_speed = self.max_fan_speed()
        mode = self.control_mode()
        policy_version = self.policy_version()
        override_until = self._override_until()
        override_active = override_until > now
        pm, outdoor, latest = self._context()
        freshness = self._freshness(now)
        fresh = bool(freshness.get("fresh"))
        mqtt_ok = self._mqtt_ok()
        feed_ok = fresh and mqtt_ok

        if latest is None:
            return self._log_attempt(
                actor="auto",
                action="policy",
                value=None,
                reason="no_reading",
                result="held",
                error="no_reading",
                pm=None,
                outdoor=None,
                at=now,
            )

        minute = int(latest["minute"])
        if self.purifier is not None:
            device = read_device_state(self.purifier)
            on_raw = device.get("is_on")
            current_raw = device.get("fan_speed")
        else:
            on_raw = latest.get("is_on")
            current_raw = latest.get("fan_speed")
        if on_raw is None:
            device_on: bool | None = None
        elif isinstance(on_raw, bool):
            device_on = on_raw
        else:
            device_on = _truthy(on_raw)
        current_speed = validate_speed(current_raw)

        model_updated = False
        if feed_ok and pm is not None:
            model_updated = self._learn_from_transition(latest, now)

        recent = []
        try:
            recent = self.store.recent_readings_ending(
                minute,
                minutes=max(35, int(self.config.exploration_stable_seconds // 60) + 5),
            )
        except Exception:  # noqa: BLE001
            recent = []
        source_rise = detect_source_rise(
            recent[-15:], rise=self.config.source_rise_pm25, window_minutes=5
        )

        rule = decide_rule(
            pm, current_speed, target, max_speed, hard_cap_pm25=self.config.hard_cap_pm25
        )
        learned = decide_learned(
            self.model,
            pm,
            outdoor,
            target,
            max_speed,
            horizon_minutes=self.config.learned_horizon_minutes,
            margin=self.config.learned_margin,
            hard_cap_pm25=self.config.hard_cap_pm25,
        )
        use_learned = policy_version.startswith("learned") and learned.get("speed") is not None
        chosen = learned if use_learned else rule
        desired = chosen.get("speed")
        reason = str(chosen.get("reason") or "policy")
        bypass_dwell = bool(chosen.get("hard_cap"))

        # Guardrails override the chosen policy before exploration.
        if pm is not None and pm > self.config.hard_cap_pm25:
            desired = 3
            reason = "hard_cap"
            bypass_dwell = True
        elif source_rise and desired is not None and desired < max_speed:
            desired = max_speed
            reason = "indoor_source_rise"
            bypass_dwell = True
        if (
            desired is not None
            and pm is not None
            and pm <= self.config.hard_cap_pm25
            and desired > max_speed
        ):
            desired = max_speed
            reason = "max_fan_speed"
        if (
            desired is not None
            and pm is not None
            and pm > 25.0
            and desired < min(2, max_speed)
            and is_night(
                now,
                tz_offset_minutes=self.config.tz_offset_minutes,
                start_hour=self.config.night_start_hour,
                end_hour=self.config.night_end_hour,
            )
        ):
            desired = min(2, max_speed)
            reason = "night_floor"

        policy_desired = desired
        exploration_plan = self._plan_exploration(
            now=now,
            latest_minute=minute,
            pm=pm,
            current_speed=current_speed,
            policy_speed=policy_desired,
            max_speed=max_speed,
            feed_ok=feed_ok and device_on is True,
            mode=mode,
            recent_rows=recent,
            source_rise=source_rise,
        )
        exploration_active = bool(exploration_plan.get("exploration"))
        if exploration_plan.get("speed") is not None:
            desired = exploration_plan["speed"]
            if exploration_plan.get("reason"):
                reason = str(exploration_plan["reason"])
            if exploration_plan.get("bypass_dwell"):
                bypass_dwell = True

        if override_active or mode == "manual":
            reading_policy = "manual"
        elif exploration_active:
            reading_policy = "exploration"
        elif use_learned:
            reading_policy = "learned"
        else:
            reading_policy = "rule"
        try:
            self.store.set_reading_policy(minute, reading_policy, 1 if exploration_active else 0)
        except Exception:  # noqa: BLE001 - annotation is best effort
            LOG.debug("Could not tag reading policy", exc_info=True)

        predicted_pm25 = None
        if desired in SPEEDS and pm is not None and outdoor is not None and self.model.ready():
            path = self.model.predict_path(
                pm, outdoor, desired, minutes=self.config.learned_horizon_minutes
            )
            if path:
                predicted_pm25 = round(path[-1], 2)

        result = "held"
        block_reason: str | None = None
        path_taken: str | None = None
        command_sent = False

        if not feed_ok:
            result = "held"
            block_reason = "stale_data" if not fresh else "mqtt_down"
        elif device_on is False:
            result = "held"
            block_reason = "device_off"
        elif device_on is None:
            result = "held"
            block_reason = "unknown_state"
        elif desired is None or current_speed is None:
            result = "held"
            block_reason = "unknown_state"
        elif not self.config.enabled:
            result = "shadow"
        elif mode != "auto":
            result = "shadow"
            block_reason = "control_mode_manual"
        elif override_active:
            result = "shadow"
            block_reason = "manual_override"
        elif self.config.dry_run:
            result = "dry_run"
            if desired == current_speed:
                block_reason = "already_at_speed"
        elif self.fail_safe:
            result = "held"
            block_reason = "fail_safe"
        elif not self._device_available():
            result = "held"
            block_reason = "device_unavailable"
        elif desired == current_speed:
            result = "hold"
            block_reason = "already_at_speed"
        elif not bypass_dwell and not self._dwell_ok(now):
            result = "held"
            block_reason = "dwell"
        else:
            rate_error = self._rate_limit_reason(now)
            if rate_error:
                result = "held"
                block_reason = rate_error
            else:
                # _command_locked re-checks the safety shield and logs the
                # actual device command row (action='fan').
                outcome = await self._command_locked(
                    "fan",
                    desired,
                    actor="auto",
                    reason=reason,
                    confirm=False,
                    now=now,
                    policy=reading_policy,
                    exploration=exploration_active,
                    from_policy=True,
                )
                command_sent = True
                result = outcome.get("result", "error")
                path_taken = outcome.get("path")
                if result == "error":
                    block_reason = "command_error"
                elif result == "rejected":
                    block_reason = outcome.get("reason") or "rejected"

        final_reason = reason
        if block_reason and block_reason not in reason:
            final_reason = f"{reason};{block_reason}"

        # For live auto commands the action='fan' row above already records
        # the command; every tick still records its policy decision row so
        # shadow recommendations and held decisions are never lost.
        decision = self._log_attempt(
            actor="auto",
            action="policy",
            value=desired,
            reason=final_reason,
            result=result,
            error=block_reason if result in ("held", "error", "rejected") else None,
            pm=pm,
            outdoor=outdoor,
            policy=reading_policy,
            exploration=exploration_active,
            recommended_speed=desired if isinstance(desired, int) else None,
            baseline_speed=rule.get("speed") if isinstance(rule.get("speed"), int) else None,
            learned_speed=learned.get("speed") if isinstance(learned.get("speed"), int) else None,
            predicted_pm25=predicted_pm25,
            at=now,
            log_action="policy",
        )
        decision.update({
            "minute": minute,
            "at": now,
            "pm25": pm,
            "outdoor_pm25": outdoor,
            "current_speed": current_speed,
            "device_on": device_on,
            "recommended_speed": desired,
            "baseline_speed": rule.get("speed"),
            "learned_speed": learned.get("speed"),
            "policy_version": policy_version,
            "policy": reading_policy,
            "exploration": exploration_active,
            "exploration_plan": exploration_plan,
            "model_updated": model_updated,
            "enabled": bool(self.config.enabled),
            "dry_run": bool(self.config.dry_run),
            "control_mode": mode,
            "override_until": override_until if override_active else None,
            "fresh": fresh,
            "mqtt_ok": mqtt_ok,
            "command_sent": command_sent,
            "path": path_taken,
            "predicted_pm25": predicted_pm25,
            "source_rise": source_rise,
        })
        self._publish_control()
        return decision

    # -- status ------------------------------------------------------------- #

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        freshness = self._freshness(now)
        pm, outdoor, latest = self._context()
        if self.purifier is not None:
            device = read_device_state(self.purifier)
        elif isinstance(latest, dict):
            device = {
                key: latest.get(key)
                for key in (
                    "is_on", "fan_speed", "mode", "child_lock", "filter_life",
                    "aqi_state", "occupancy", "filter_time_remaining",
                    "error_state", "signal_strength",
                )
            }
        else:
            device = {}
        try:
            last_command = self.store.last_command()
            last_policy = self._last_decision or self.store.last_policy()
        except Exception:  # noqa: BLE001
            last_command = None
            last_policy = self._last_decision
        override_until = self._override_until()
        return {
            "attached": self._device_available(),
            "config": {
                "enabled": bool(self.config.enabled),
                "dry_run": bool(self.config.dry_run),
                "target_pm25": self.target_pm25(),
                "max_fan_speed": self.max_fan_speed(),
                "policy_version": self.policy_version(),
                "control_mode": self.control_mode(),
                "override_until": override_until if override_until > now else None,
                "exploration_enabled": bool(self.config.exploration_enabled),
                "stale_after_seconds": self.config.stale_after_seconds,
                "min_dwell_seconds": self.config.min_dwell_seconds,
                "cooldown_seconds": self.config.cooldown_seconds,
                "max_commands_per_hour": self.config.max_commands_per_hour,
                "hard_cap_pm25": self.config.hard_cap_pm25,
                "fail_safe": self.fail_safe,
                "consecutive_errors": self.consecutive_errors,
            },
            "device": device,
            "pm25": pm,
            "outdoor_pm25": outdoor,
            "freshness": freshness,
            "policy": {
                "model": self.model.params(),
                "last_decision": self._last_decision,
                "last_policy": last_policy,
                "exploration_state": self._exploration_state(),
            },
            "last_command": last_command,
            "last_command_result": self.last_command_result,
        }

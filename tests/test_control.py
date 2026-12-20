import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as dashboard
from control import (
    ControlConfig,
    Controller,
    decide_learned,
    decide_rule,
    detect_source_rise,
    read_device_state,
    validate_control_mode,
    validate_device_mode,
    validate_policy_version,
    validate_speed,
)
from room_model import OnlineRoomModel


NOW = 1_800_000_010.0  # 08:00:10 UTC, inside the minute starting at NOW-10
MINUTE = 1_800_000_000


def seed_reading(
    store,
    minute,
    pm,
    *,
    speed=1,
    on=True,
    samples=3,
    mode="manual",
    source="mqtt",
):
    store.conn.execute(
        """
        INSERT INTO readings (
            minute, recorded_at, pm25, avg_pm25, min_pm25, max_pm25,
            sample_count, source, is_on, fan_speed, mode
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(minute) DO UPDATE SET
            recorded_at = excluded.recorded_at,
            pm25 = excluded.pm25,
            avg_pm25 = excluded.avg_pm25,
            min_pm25 = excluded.min_pm25,
            max_pm25 = excluded.max_pm25,
            sample_count = excluded.sample_count,
            source = excluded.source,
            is_on = excluded.is_on,
            fan_speed = excluded.fan_speed,
            mode = excluded.mode
        """,
        (
            int(minute), dashboard.utc_iso(minute), pm, pm, pm, pm,
            samples, source, 1 if on else 0, speed, mode,
        ),
    )
    store.conn.commit()


class FakeHub:
    def __init__(self, store):
        self.store = store
        self.status = {"mqtt": "connected", "subscribed": True}
        self.fresh = True
        self.fresh_reason = None
        self.messages = []
        self.state_updates = []

    def freshness_status(self, now=None):
        return {
            "fresh": self.fresh,
            "stale": not self.fresh,
            "reason": None if self.fresh else (self.fresh_reason or "no_fresh_samples"),
            "age_seconds": 0.0 if self.fresh else 400.0,
            "stale_after_seconds": 180.0,
        }

    def publish(self, message):
        self.messages.append(message)

    def update_state(self, state, ts=None):
        self.state_updates.append((state, ts))
        self.store.update_state(state, ts=ts)


class FakePurifier:
    def __init__(self, speed=1, on=True, mode="manual", pm25=50):
        self.fan_speed = speed
        self.is_on = on
        self.mode = mode
        self.pm25 = pm25
        self.device_id = "device-1"
        self.unit_id = "unit-1"
        self.is_child_lock_on = False
        self.filter_life_percent = 90
        self.reported_state = {
            "aqiStatus_PM25": pm25,
            "aqiStatus_state": "good",
            "fanSpeedControl_speed": str(speed),
            "fanControlMode_state": mode,
            "errorReport_state": "normal",
            "signal_strength": -61,
            "filterReset_timeRemaining": 1234,
            "filterReset_percentage": 88,
            "geoFence_state": "home",
        }
        self.calls = []
        self.refreshes = 0
        self.fail = None

    @property
    def is_online(self):
        return True

    def _maybe_fail(self, action):
        if self.fail == action:
            raise RuntimeError(f"{action} failed")

    async def refresh(self):
        self.refreshes += 1

    async def set_fan_speed(self, speed):
        self._maybe_fail("fan")
        self.calls.append(("fan", speed))
        self.fan_speed = speed

    async def set_mode(self, mode):
        self._maybe_fail("mode")
        self.calls.append(("mode", mode))
        self.mode = mode

    async def turn_on(self):
        self._maybe_fail("power")
        self.calls.append(("power", True))
        self.is_on = True

    async def turn_off(self):
        self._maybe_fail("power")
        self.calls.append(("power", False))
        self.is_on = False


class FakeListener:
    def __init__(self):
        self.published = []

    async def publish_service_command(self, **kwargs):
        self.published.append(kwargs)


class UpdatingListener(FakeListener):
    def __init__(self, purifier):
        super().__init__()
        self.purifier = purifier

    async def publish_service_command(self, **kwargs):
        await super().publish_service_command(**kwargs)
        if kwargs.get("service") == "fanSpeedControl":
            self.purifier.fan_speed = int(kwargs["parameters"]["speed"])


class ControlConfigTests(unittest.TestCase):
    def test_defaults_are_safe(self):
        with patch.dict(os.environ, {}, clear=True):
            config = ControlConfig.from_env()
        self.assertFalse(config.enabled)
        self.assertTrue(config.dry_run)
        self.assertEqual(config.target_pm25, 40.0)
        self.assertEqual(config.max_fan_speed, 3)
        self.assertEqual(config.min_dwell_seconds, 120.0)
        self.assertEqual(config.cooldown_seconds, 60.0)
        self.assertEqual(config.max_commands_per_hour, 20)
        self.assertEqual(config.override_seconds, 1800.0)
        self.assertEqual(config.stale_after_seconds, 180.0)
        self.assertEqual(config.hard_cap_pm25, 55.0)
        self.assertFalse(config.exploration_enabled)
        self.assertEqual(config.policy_version, "rule-v1")
        with patch.dict(os.environ, {"AQI_POLICY_VERSION": "magic"}, clear=True):
            fallback = ControlConfig.from_env()
        self.assertEqual(fallback.policy_version, "rule-v1")

    def test_env_overrides_and_bounds(self):
        env = {
            "AQI_CONTROL_ENABLED": "1",
            "AQI_CONTROL_DRY_RUN": "0",
            "AQI_TARGET_PM25": "38",
            "AQI_MAX_FAN_SPEED": "9",
            "AQI_MIN_DWELL_SECONDS": "30",
            "AQI_COMMAND_COOLDOWN_SECONDS": "5",
            "AQI_MAX_COMMANDS_PER_HOUR": "4",
            "AQI_MANUAL_OVERRIDE_SECONDS": "60",
            "AQI_EXPLORATION_ENABLED": "true",
            "AQI_EXPLORATION_DAY_CYCLE": "3,2,9,2",
            "AQI_EXPLORATION_NIGHT_CYCLE": "1",
            "AQI_NIGHT_START_HOUR": "21",
            "AQI_TZ_OFFSET_MINUTES": "0",
            "AQI_POLICY_VERSION": "learned-v1",
        }
        with patch.dict(os.environ, env, clear=True):
            config = ControlConfig.from_env()
        self.assertTrue(config.enabled)
        self.assertFalse(config.dry_run)
        self.assertEqual(config.target_pm25, 38.0)
        self.assertEqual(config.max_fan_speed, 3)
        self.assertEqual(config.min_dwell_seconds, 30.0)
        self.assertEqual(config.cooldown_seconds, 5.0)
        self.assertEqual(config.max_commands_per_hour, 4)
        self.assertEqual(config.override_seconds, 60.0)
        self.assertTrue(config.exploration_enabled)
        self.assertEqual(config.exploration_day_cycle, (3, 2))
        self.assertEqual(config.night_start_hour, 21)
        self.assertEqual(config.tz_offset_minutes, 0)
        self.assertEqual(config.policy_version, "learned-v1")

    def test_validators_and_rule_hysteresis(self):
        for speed in (1, 2, 3):
            self.assertEqual(validate_speed(speed), speed)
        for bad in (0, 4, -1, "2", True, 2.0, None):
            self.assertIsNone(validate_speed(bad))
        self.assertEqual(validate_device_mode(" AUTO "), "auto")
        self.assertIsNone(validate_device_mode("turbo"))
        self.assertEqual(validate_control_mode("manual"), "manual")
        self.assertIsNone(validate_control_mode("sleep"))
        self.assertEqual(validate_policy_version("rule-v1"), "rule-v1")
        self.assertEqual(validate_policy_version("learned-v1"), "learned-v1")
        self.assertIsNone(validate_policy_version("magic"))

        self.assertEqual(decide_rule(46, 1, 40, 3)["speed"], 2)
        self.assertEqual(decide_rule(46, 2, 40, 3)["speed"], 3)
        self.assertEqual(decide_rule(46, 3, 40, 3)["speed"], 3)
        self.assertEqual(decide_rule(29.9, 3, 40, 3)["speed"], 2)
        self.assertEqual(decide_rule(29.9, 2, 40, 3)["speed"], 1)
        self.assertEqual(decide_rule(29.9, 1, 40, 3)["speed"], 1)
        # Hysteresis band holds the current speed.
        for pm in (30, 35, 40, 45):
            decision = decide_rule(pm, 2, 40, 3)
            self.assertEqual(decision["speed"], 2)
            self.assertEqual(decision["reason"], "hold_hysteresis")
        # Hard cap always forces speed 3, even beyond a lower max speed.
        hard = decide_rule(56, 1, 40, 2)
        self.assertEqual(hard["speed"], 3)
        self.assertTrue(hard["hard_cap"])
        # Otherwise the max speed setting is respected.
        self.assertEqual(decide_rule(50, 1, 40, 2)["speed"], 2)
        self.assertEqual(decide_rule(35, 3, 40, 2)["speed"], 2)
        self.assertEqual(decide_rule(40, 3, 40, 2)["reason"], "max_fan_speed")
        self.assertIsNone(decide_rule(40, None, 40, 3)["speed"])
        self.assertIsNone(decide_rule(None, 1, 40, 3)["speed"])

    def test_read_device_state_extracts_phase_zero_fields(self):
        purifier = FakePurifier(speed=2)
        purifier.reported_state.update({
            "filterReset_timeRemaining": 4321,
            "errorReport_state": "normal",
            "signal_strength": -59,
        })
        state = read_device_state(purifier)
        self.assertEqual(state["is_on"], True)
        self.assertEqual(state["fan_speed"], 2)
        self.assertEqual(state["mode"], "manual")
        self.assertEqual(state["child_lock"], False)
        self.assertEqual(state["filter_life"], 90)
        self.assertEqual(state["aqi_state"], "good")
        self.assertEqual(state["occupancy"], "home")
        self.assertEqual(state["filter_time_remaining"], 4321)
        self.assertEqual(state["error_state"], "normal")
        self.assertEqual(state["signal_strength"], -59)

    def test_detect_source_rise_requires_recent_authentic_samples(self):
        rows = [
            {"minute": MINUTE - 240, "avg_pm25": 10, "sample_count": 3},
            {"minute": MINUTE - 180, "avg_pm25": 12, "sample_count": 3},
            {"minute": MINUTE - 120, "avg_pm25": 15, "sample_count": 3},
            {"minute": MINUTE, "avg_pm25": 30, "sample_count": 3},
        ]
        self.assertTrue(detect_source_rise(rows, rise=15, window_minutes=5))
        self.assertFalse(detect_source_rise(rows, rise=25, window_minutes=5))
        # Low sample-count rows are not trusted evidence.
        rows[-1]["sample_count"] = 2
        self.assertFalse(detect_source_rise(rows, rise=15, window_minutes=5))
        # A slow rise spread outside the window does not trigger.
        old = [
            {"minute": MINUTE - 1200, "avg_pm25": 5, "sample_count": 3},
            {"minute": MINUTE, "avg_pm25": 30, "sample_count": 3},
        ]
        self.assertFalse(detect_source_rise(old, rise=15, window_minutes=5))


class ControllerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = dashboard.Store(Path(self.tmp.name) / "test.sqlite3")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def make_controller(self, *, purifier=None, listener=None, hub=None, **overrides):
        config_values = dict(
            enabled=True,
            dry_run=False,
            target_pm25=40.0,
            max_fan_speed=3,
            min_dwell_seconds=120.0,
            cooldown_seconds=0.0,
            max_commands_per_hour=20,
            override_seconds=1800.0,
            stale_after_seconds=180.0,
            hard_cap_pm25=55.0,
            source_rise_pm25=15.0,
            exploration_enabled=False,
        )
        config_values.update(overrides)
        hub = hub or FakeHub(self.store)
        controller = Controller(hub, self.store, config=ControlConfig(**config_values))
        if purifier is not None:
            controller.attach(purifier, listener)
        return controller, hub

    async def test_valid_speed_accepted_and_invalid_speeds_rejected(self):
        seed_reading(self.store, MINUTE, 50, speed=1)
        purifier = FakePurifier(speed=1)
        controller, hub = self.make_controller(purifier=purifier)

        for bad in (0, 4, -1, "2", True, None, 2.5):
            result = await controller.command("fan", bad, actor="user", now=NOW)
            self.assertFalse(result["ok"])
            self.assertEqual(result["result"], "rejected")
            self.assertEqual(result["error"], "invalid_speed")
        self.assertEqual(purifier.calls, [])

        result = await controller.command("fan", 2, actor="user", reason="api_fan", now=NOW)
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"], "ok")
        self.assertEqual(result["path"], "rest")
        self.assertEqual(purifier.calls, [("fan", 2)])
        self.assertEqual(purifier.fan_speed, 2)

        row = self.store.last_command()
        self.assertEqual(row["action"], "fan")
        self.assertEqual(row["actor"], "user")
        self.assertEqual(row["value"], "2")
        self.assertEqual(row["reason"], "api_fan")
        self.assertEqual(row["result"], "ok")
        self.assertEqual(row["pm25"], 50.0)
        self.assertTrue(any(m["type"] == "control" for m in hub.messages))

    async def test_cooldown_block(self):
        seed_reading(self.store, MINUTE, 50, speed=1)
        purifier = FakePurifier(speed=1)
        controller, _ = self.make_controller(
            purifier=purifier, cooldown_seconds=60.0, min_dwell_seconds=0.0
        )
        first = await controller.command("fan", 2, actor="user", now=NOW)
        self.assertTrue(first["ok"])
        second = await controller.command("fan", 3, actor="user", now=NOW + 30)
        self.assertFalse(second["ok"])
        self.assertEqual(second["error"], "cooldown")
        self.assertEqual(second["result"], "rejected")
        self.assertEqual(purifier.calls, [("fan", 2)])
        third = await controller.command("fan", 3, actor="user", now=NOW + 61)
        self.assertTrue(third["ok"])
        self.assertEqual(purifier.calls, [("fan", 2), ("fan", 3)])

    async def test_hourly_rate_limit(self):
        seed_reading(self.store, MINUTE, 50, speed=1)
        purifier = FakePurifier(speed=1)
        controller, _ = self.make_controller(
            purifier=purifier, cooldown_seconds=0.0, max_commands_per_hour=2
        )
        self.assertTrue((await controller.command("fan", 2, now=NOW))["ok"])
        self.assertTrue((await controller.command("fan", 3, now=NOW + 1))["ok"])
        blocked = await controller.command("fan", 1, now=NOW + 2)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error"], "rate_limit")
        self.assertEqual(purifier.calls, [("fan", 2), ("fan", 3)])

    async def test_stale_or_mqtt_down_or_disabled_blocks_commands(self):
        seed_reading(self.store, MINUTE, 50, speed=1)
        purifier = FakePurifier(speed=1)
        controller, hub = self.make_controller(purifier=purifier)
        hub.fresh = False
        hub.fresh_reason = "rest_value_unchanged"

        stale = await controller.command("fan", 2, actor="user", now=NOW)
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["error"], "stale_data")
        self.assertEqual(purifier.calls, [])
        decision = await controller.tick(NOW)
        self.assertEqual(decision["result"], "held")
        self.assertIn("stale_data", decision["reason"])
        self.assertFalse(decision["command_sent"])

        hub.fresh = True
        hub.status["mqtt"] = "disconnected"
        down = await controller.command("fan", 2, actor="user", now=NOW + 10)
        self.assertFalse(down["ok"])
        self.assertEqual(down["error"], "mqtt_down")
        decision = await controller.tick(NOW + 70)
        self.assertEqual(decision["result"], "held")
        self.assertIn("mqtt_down", decision["reason"])
        self.assertEqual(purifier.calls, [])

        # Disabled is always rejected/dry shadow even with dry_run=False.
        hub.status["mqtt"] = "connected"
        disabled, _ = self.make_controller(purifier=purifier, enabled=False, dry_run=False)
        result = await disabled.command("fan", 2, actor="user", now=NOW + 130)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "control_disabled")
        decision = await disabled.tick(NOW + 190)
        self.assertEqual(decision["result"], "shadow")
        self.assertFalse(decision["command_sent"])
        self.assertEqual(purifier.calls, [])

    async def test_dry_run_records_result_and_never_calls_device(self):
        seed_reading(self.store, MINUTE, 50, speed=1)
        purifier = FakePurifier(speed=1)
        controller, _ = self.make_controller(purifier=purifier, dry_run=True)
        mode = await controller.set_control_mode("auto", now=NOW)
        self.assertTrue(mode["ok"])

        result = await controller.command("fan", 2, actor="user", now=NOW)
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"], "dry_run")
        self.assertIsNone(result["error"])
        self.assertEqual(purifier.calls, [])
        self.assertEqual(self.store.last_command()["result"], "dry_run")

        decision = await controller.tick(NOW)
        self.assertEqual(decision["result"], "dry_run")
        self.assertFalse(decision["command_sent"])
        self.assertEqual(decision["policy"], "rule")
        self.assertEqual(purifier.calls, [])
        self.assertEqual(self.store.last_policy()["result"], "dry_run")

    async def test_manual_override_wins_then_auto_resumes(self):
        seed_reading(self.store, MINUTE, 50, speed=1)
        purifier = FakePurifier(speed=1)
        controller, _ = self.make_controller(purifier=purifier)
        await controller.set_control_mode("auto", now=NOW)

        manual = await controller.command("fan", 3, actor="user", now=NOW)
        self.assertTrue(manual["ok"])
        self.assertEqual(purifier.calls, [("fan", 3)])
        self.assertEqual(self.store.get_setting("override_until"), NOW + 1800)

        blocked = await controller.tick(NOW + 10)
        self.assertEqual(blocked["result"], "shadow")
        self.assertIn("manual_override", blocked["reason"])
        self.assertFalse(blocked["command_sent"])
        self.assertEqual(purifier.calls, [("fan", 3)])

        # After 30 minutes the override expires and rule policy resumes.
        seed_reading(self.store, MINUTE, 25, speed=3, on=True)
        resumed = await controller.tick(NOW + 1801)
        self.assertEqual(resumed["result"], "ok")
        self.assertTrue(resumed["command_sent"])
        self.assertEqual(resumed["policy"], "rule")
        self.assertEqual(resumed["recommended_speed"], 2)
        self.assertEqual(purifier.calls, [("fan", 3), ("fan", 2)])
        self.assertIsNone(resumed["override_until"])

    async def test_auto_tick_changes_only_speed_and_hard_cap_bypasses_dwell(self):
        seed_reading(self.store, MINUTE, 60, speed=1)
        purifier = FakePurifier(speed=1)
        controller, _ = self.make_controller(
            purifier=purifier, min_dwell_seconds=600.0
        )
        await controller.set_control_mode("auto", now=NOW)
        controller.last_speed_change_at = NOW - 10

        decision = await controller.tick(NOW)
        self.assertEqual(decision["result"], "ok")
        self.assertTrue(decision["command_sent"])
        self.assertEqual(decision["recommended_speed"], 3)
        self.assertEqual(decision["baseline_speed"], 3)
        self.assertEqual(purifier.calls, [("fan", 3)])
        self.assertTrue(all(call[0] == "fan" for call in purifier.calls))
        fan_row = self.store.last_control("fan")
        self.assertEqual(fan_row["actor"], "auto")
        self.assertEqual(fan_row["reason"], "hard_cap")
        self.assertEqual(fan_row["result"], "ok")
        self.assertEqual(fan_row["value"], "3")

    async def test_dwell_blocks_routine_speed_changes(self):
        seed_reading(self.store, MINUTE, 50, speed=1)
        purifier = FakePurifier(speed=1)
        controller, _ = self.make_controller(
            purifier=purifier, min_dwell_seconds=600.0
        )
        await controller.set_control_mode("auto", now=NOW)
        controller.last_speed_change_at = NOW - 60
        decision = await controller.tick(NOW)
        self.assertEqual(decision["result"], "held")
        self.assertIn("dwell", decision["reason"])
        self.assertEqual(purifier.calls, [])

    async def test_indoor_source_rise_forces_max_speed(self):
        values = (10, 10, 12, 15, 30)
        for index, pm in enumerate(values):
            seed_reading(self.store, MINUTE - (4 - index) * 60, pm, speed=1)
        purifier = FakePurifier(speed=1)
        controller, _ = self.make_controller(
            purifier=purifier, min_dwell_seconds=600.0
        )
        await controller.set_control_mode("auto", now=NOW)
        controller.last_speed_change_at = NOW - 10
        decision = await controller.tick(NOW)
        self.assertTrue(decision["source_rise"])
        self.assertIn("indoor_source_rise", decision["reason"])
        self.assertEqual(decision["recommended_speed"], 3)
        self.assertEqual(decision["result"], "ok")
        self.assertEqual(purifier.calls, [("fan", 3)])

    async def test_power_off_requires_confirm_and_auto_never_powers_off(self):
        seed_reading(self.store, MINUTE, 50, speed=2)
        purifier = FakePurifier(speed=2)
        controller, _ = self.make_controller(purifier=purifier)

        auto_off = await controller.command(
            "power", False, actor="auto", reason="test", confirm=True, now=NOW
        )
        self.assertFalse(auto_off["ok"])
        self.assertEqual(auto_off["error"], "auto_power_off_forbidden")
        no_confirm = await controller.command(
            "power", False, actor="user", reason="api_power", now=NOW
        )
        self.assertFalse(no_confirm["ok"])
        self.assertEqual(no_confirm["error"], "confirm_required")
        bad = await controller.command("power", "off", actor="user", now=NOW)
        self.assertEqual(bad["error"], "invalid_power")
        self.assertEqual(purifier.calls, [])
        self.assertTrue(purifier.is_on)

        confirmed = await controller.command(
            "power", False, actor="user", reason="api_power", confirm=True, now=NOW + 1
        )
        self.assertTrue(confirmed["ok"])
        self.assertEqual(purifier.calls, [("power", False)])
        self.assertFalse(purifier.is_on)

    async def test_mode_command_and_fallback_to_mqtt_listener(self):
        seed_reading(self.store, MINUTE, 50, speed=1)
        purifier = FakePurifier(speed=1)
        controller, _ = self.make_controller(purifier=purifier)

        invalid = await controller.command("mode", "turbo", actor="user", now=NOW)
        self.assertEqual(invalid["error"], "invalid_mode")
        valid = await controller.command("mode", "sleep", actor="user", now=NOW)
        self.assertTrue(valid["ok"])
        self.assertEqual(valid["path"], "rest")
        self.assertEqual(purifier.calls, [("mode", "sleep")])
        self.assertEqual(purifier.mode, "sleep")

        # REST shadow command fails; MQTT fallback succeeds and is verified.
        purifier.fail = "fan"
        listener = UpdatingListener(purifier)
        fallback_controller, _ = self.make_controller(purifier=purifier, listener=listener)
        result = await fallback_controller.command("fan", 2, actor="user", now=NOW + 1)
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"], "ok")
        self.assertEqual(result["path"], "mqtt_fallback")
        self.assertEqual(len(listener.published), 1)
        message = listener.published[0]
        self.assertEqual(message["device_uuid"], "device-1")
        self.assertEqual(message["service"], "fanSpeedControl")
        self.assertEqual(message["command"], "speed")
        self.assertEqual(message["parameters"], {"speed": "2"})
        self.assertEqual(purifier.fan_speed, 2)

    async def test_repeated_errors_enter_fail_safe_hold(self):
        seed_reading(self.store, MINUTE, 50, speed=1)
        purifier = FakePurifier(speed=1)
        purifier.fail = "fan"
        controller, hub = self.make_controller(
            purifier=purifier, max_consecutive_errors=2
        )
        await controller.set_control_mode("auto", now=NOW)
        first = await controller.tick(NOW)
        self.assertEqual(first["result"], "error")
        self.assertEqual(controller.consecutive_errors, 1)
        self.assertFalse(controller.fail_safe)
        self.assertEqual(hub.status["control_error"], "rest: fan failed")
        second = await controller.tick(NOW + 61)
        self.assertEqual(second["result"], "error")
        self.assertEqual(controller.consecutive_errors, 2)
        self.assertTrue(controller.fail_safe)
        third = await controller.tick(NOW + 122)
        self.assertEqual(third["result"], "held")
        self.assertIn("fail_safe", third["reason"])
        self.assertFalse(third["command_sent"])
        rows = self.store.conn.execute(
            "SELECT COUNT(*) FROM control_log WHERE action = 'fan'"
        ).fetchone()[0]
        self.assertEqual(rows, 2)

    async def test_learning_requires_valid_transitions(self):
        controller, hub = self.make_controller()

        def seed_pair(
            prev_min, cur_min, *, pm_a=50, pm_b=40, speed_a=1, speed_b=1,
            samples_a=3, samples_b=3, on_a=True, on_b=True, outdoor=60.0,
        ):
            seed_reading(self.store, prev_min, pm_a, speed=speed_a, on=on_a, samples=samples_a)
            seed_reading(self.store, cur_min, pm_b, speed=speed_b, on=on_b, samples=samples_b)
            if outdoor is not None:
                hour = prev_min // 3600 * 3600
                self.store.upsert_outdoor(hour, outdoor, None, None)

        seed_pair(MINUTE - 60, MINUTE)
        self.assertTrue(controller._learn_from_transition(self.store.latest(), NOW))
        self.assertEqual(controller.model.n_updates, 1)
        self.assertIsNotNone(self.store.get_setting("room_model_v1"))

        base = MINUTE + 7200
        # Gap over two minutes.
        seed_pair(base, base + 180)
        self.assertFalse(controller._learn_from_transition(self.store.latest(), NOW))
        # Current row has too few samples.
        base += 7200
        seed_pair(base, base + 60, samples_b=2)
        self.assertFalse(controller._learn_from_transition(self.store.latest(), NOW))
        # Previous row has too few samples.
        base += 7200
        seed_pair(base, base + 60, samples_a=2)
        self.assertFalse(controller._learn_from_transition(self.store.latest(), NOW))
        # Speed changed between minutes.
        base += 7200
        seed_pair(base, base + 60, speed_b=2)
        self.assertFalse(controller._learn_from_transition(self.store.latest(), NOW))
        # Device was off.
        base += 7200
        seed_pair(base, base + 60, on_a=False)
        self.assertFalse(controller._learn_from_transition(self.store.latest(), NOW))
        # Two-minute gap is allowed when all other gates hold.
        base += 7200
        seed_pair(base, base + 120)
        self.assertTrue(controller._learn_from_transition(self.store.latest(), NOW))
        self.assertEqual(controller.model.n_updates, 2)
        # Missing outdoor context.
        base += 7200
        seed_pair(base, base + 60, outdoor=None)
        self.store.conn.execute("DELETE FROM outdoor")
        self.store.conn.commit()
        self.assertFalse(controller._learn_from_transition(self.store.latest(), NOW))
        # Stale feed never trains.
        base += 7200
        seed_pair(base, base + 60)
        hub.fresh = False
        self.assertFalse(controller._learn_from_transition(self.store.latest(), NOW))
        self.assertEqual(controller.model.n_updates, 2)
        hub.fresh = True
        # A transition whose starting minute was touched by a command is
        # skipped; older command minutes no longer block later transitions.
        controller.last_command_at = float(base)
        self.assertFalse(controller._learn_from_transition(self.store.latest(), NOW))
        self.assertEqual(controller.model.n_updates, 2)
        controller.last_command_at = float(base - 120)
        self.assertTrue(controller._learn_from_transition(self.store.latest(), NOW))
        self.assertEqual(controller.model.n_updates, 3)

    async def test_learned_policy_and_one_command_rule_rollback(self):
        model = OnlineRoomModel(forgetting=0.9995)
        model.theta = [0.02, 0.05, 0.08, 0.12, 0.0]
        model.P = [[1e-6 if i == j else 0.0 for j in range(5)] for i in range(5)]
        model.n_updates = 90
        model.n_by_speed = [30, 30, 30]
        model.residual_ewma = 0.5
        model.last_update_minute = MINUTE - 60
        self.store.set_setting("room_model_v1", model.to_dict())
        self.store.set_setting("policy_version", "learned-v1")
        self.store.set_setting("control_mode", "auto")

        seed_reading(self.store, MINUTE, 44, speed=2)
        self.store.upsert_outdoor(MINUTE // 3600 * 3600, 15.0, None, None)
        purifier = FakePurifier(speed=2)
        controller, _ = self.make_controller(
            purifier=purifier, min_dwell_seconds=0.0
        )
        self.assertTrue(controller.model.ready())

        decision = await controller.tick(NOW)
        self.assertEqual(decision["result"], "ok")
        self.assertEqual(decision["policy"], "learned")
        self.assertEqual(decision["policy_version"], "learned-v1")
        self.assertEqual(decision["baseline_speed"], 2)
        self.assertEqual(decision["learned_speed"], 1)
        self.assertEqual(decision["recommended_speed"], 1)
        self.assertEqual(purifier.calls, [("fan", 1)])

        rollback = await controller.set_policy("rule-v1")
        self.assertTrue(rollback["ok"])
        self.assertEqual(self.store.get_setting("policy_version"), "rule-v1")

        seed_reading(self.store, MINUTE + 60, 46, speed=1, on=True)
        next_decision = await controller.tick(NOW + 61)
        self.assertEqual(next_decision["result"], "ok")
        self.assertEqual(next_decision["policy"], "rule")
        self.assertEqual(next_decision["policy_version"], "rule-v1")
        self.assertEqual(next_decision["baseline_speed"], 2)
        self.assertEqual(next_decision["recommended_speed"], 2)
        self.assertEqual(purifier.calls, [("fan", 1), ("fan", 2)])

    async def test_exploration_starts_on_clean_window_and_aborts_on_spike(self):
        self.store.set_setting("control_mode", "auto")
        for offset in range(30, -1, -1):
            seed_reading(self.store, MINUTE - offset * 60, 10, speed=1)
        purifier = FakePurifier(speed=1)
        controller, _ = self.make_controller(
            purifier=purifier,
            min_dwell_seconds=0.0,
            cooldown_seconds=0.0,
            exploration_enabled=True,
            exploration_block_seconds=1800.0,
            exploration_clean_pm25=30.0,
            exploration_stable_seconds=1800.0,
            exploration_abort_pm25=35.0,
            exploration_rise_pm25=10.0,
            night_start_hour=22,
            night_end_hour=6,
            tz_offset_minutes=0,
        )

        started = await controller.tick(NOW)
        self.assertTrue(started["exploration"])
        self.assertEqual(started["policy"], "exploration")
        self.assertIn("exploration_start_2", started["reason"])
        self.assertEqual(started["recommended_speed"], 2)
        self.assertEqual(started["result"], "ok")
        self.assertEqual(purifier.calls, [("fan", 2)])
        reading = self.store.latest()
        self.assertEqual(reading["policy"], "exploration")
        self.assertEqual(reading["exploration"], 1)
        state = self.store.get_setting("exploration_state")
        self.assertTrue(state["active"])
        self.assertEqual(state["speed"], 2)

        # A PM2.5 spike above the abort threshold ends exploration and restores
        # the safety policy speed.
        seed_reading(self.store, MINUTE, 40, speed=2, on=True)
        aborted = await controller.tick(NOW + 61)
        self.assertFalse(aborted["exploration"])
        self.assertIn("exploration_aborted:pm25_above_abort", aborted["reason"])
        self.assertEqual(aborted["policy"], "rule")
        self.assertEqual(aborted["result"], "ok")
        self.assertIn(("fan", 3), purifier.calls)
        state = self.store.get_setting("exploration_state")
        self.assertFalse(state["active"])
        self.assertEqual(state["end_reason"], "pm25_above_abort")
        reading = self.store.latest()
        self.assertEqual(reading["policy"], "rule")
        self.assertEqual(reading["exploration"], 0)

    async def test_target_policy_mode_and_snapshot_validation(self):
        purifier = FakePurifier(speed=1)
        controller, hub = self.make_controller(purifier=purifier)

        mode = await controller.set_control_mode("auto", now=NOW)
        self.assertTrue(mode["ok"])
        self.assertEqual(mode["mode"], "auto")
        self.assertEqual(self.store.get_setting("control_mode"), "auto")
        bad_mode = await controller.set_control_mode("sleep")
        self.assertFalse(bad_mode["ok"])
        self.assertEqual(bad_mode["error"], "invalid_mode")

        ok_target = await controller.set_target(39.5)
        self.assertTrue(ok_target["ok"])
        self.assertEqual(ok_target["target_pm25"], 39.5)
        for bad in (10, 101, "hot", float("nan"), None):
            rejected = await controller.set_target(bad)
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["error"], "invalid_target")
        self.assertEqual(controller.target_pm25(), 39.5)

        rejected = await controller.set_target(45, max_fan_speed=9)
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["error"], "invalid_max_fan_speed")
        self.assertEqual(controller.target_pm25(), 39.5)
        self.assertEqual(controller.max_fan_speed(), 3)

        combined = await controller.set_target(
            40, max_fan_speed=2, policy_version="learned-v1"
        )
        self.assertTrue(combined["ok"])
        self.assertEqual(controller.max_fan_speed(), 2)
        self.assertEqual(controller.policy_version(), "learned-v1")
        bad_version = await controller.set_target(40, policy_version="magic")
        self.assertEqual(bad_version["error"], "invalid_policy_version")
        self.assertEqual(controller.policy_version(), "learned-v1")

        policy = await controller.set_policy("rule-v1")
        self.assertTrue(policy["ok"])
        self.assertEqual(controller.policy_version(), "rule-v1")
        bad_policy = await controller.set_policy("other")
        self.assertEqual(bad_policy["error"], "invalid_policy_version")

        # Config rows must not masquerade as device commands.
        self.assertIsNone(controller.snapshot()["last_command"])
        snapshot = controller.snapshot()
        self.assertTrue(snapshot["attached"])
        self.assertEqual(snapshot["device"]["fan_speed"], 1)
        self.assertEqual(snapshot["config"]["target_pm25"], 40.0)
        self.assertEqual(snapshot["config"]["max_fan_speed"], 2)
        self.assertEqual(snapshot["config"]["policy_version"], "rule-v1")
        self.assertEqual(snapshot["config"]["control_mode"], "auto")
        self.assertTrue(snapshot["freshness"]["fresh"])
        self.assertEqual(snapshot["policy"]["model"]["version"], "room-rls-v1")
        self.assertIn("exploration_state", snapshot["policy"])
        self.assertIn("last_policy", snapshot["policy"])

    async def test_non_ready_model_rule_policy_uses_baseline(self):
        seed_reading(self.store, MINUTE, 50, speed=1)
        purifier = FakePurifier(speed=1)
        controller, _ = self.make_controller(purifier=purifier)
        store_mode = await controller.set_control_mode("auto", now=NOW)
        self.assertTrue(store_mode["ok"])
        decision = await controller.tick(NOW)
        self.assertEqual(decision["result"], "ok")
        self.assertEqual(decision["policy"], "rule")
        self.assertIsNone(decision["learned_speed"])
        self.assertFalse(decision["model_updated"])
        self.assertEqual(decision["recommended_speed"], 2)
        self.assertEqual(purifier.calls, [("fan", 2)])


if __name__ == "__main__":
    unittest.main()

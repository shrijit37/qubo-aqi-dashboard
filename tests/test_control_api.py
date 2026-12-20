import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import app as dashboard
from control import ControlConfig, Controller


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
        self.fail = None

    @property
    def is_online(self):
        return True

    async def refresh(self):
        return None

    async def _run(self, action, value):
        if self.fail == action:
            raise RuntimeError(f"{action} failed")
        self.calls.append((action, value))

    async def set_fan_speed(self, speed):
        await self._run("fan", speed)
        self.fan_speed = speed

    async def set_mode(self, mode):
        await self._run("mode", mode)
        self.mode = mode

    async def turn_on(self):
        await self._run("power", True)
        self.is_on = True

    async def turn_off(self):
        await self._run("power", False)
        self.is_on = False


class ControlApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        dashboard.reset_control_rate_limit()
        self.tmp = tempfile.TemporaryDirectory()
        self.store = dashboard.Store(Path(self.tmp.name) / "api.sqlite3")
        now = time.time()
        minute = int(now // 60) * 60
        for offset, pm in ((120, 52), (60, 51), (0, 50)):
            self.store.record(pm, "mqtt", {"is_on": True, "fan_speed": 1, "mode": "manual"}, ts=minute - offset)
        self.hub = dashboard.Hub(self.store)
        self.hub.status["mqtt"] = "connected"
        self.hub.status["subscribed"] = True
        self.purifier = FakePurifier()
        self.controller = Controller(
            self.hub,
            self.store,
            config=ControlConfig(
                enabled=True,
                dry_run=False,
                cooldown_seconds=0.0,
                min_dwell_seconds=0.0,
                max_commands_per_hour=100,
            ),
        )
        self.hub.controller = self.controller
        self.controller.attach(self.purifier, None)

        self.env = patch.dict(os.environ, {"AQI_AUTH_DISABLED": "1"}, clear=True)
        self.env.start()
        application = web.Application(middlewares=[dashboard.auth_middleware])
        application["hub"] = self.hub
        application.router.add_get("/api/control", dashboard.handle_control_get)
        application.router.add_get("/api/control/log", dashboard.handle_control_log)
        application.router.add_post("/api/control/fan", dashboard.handle_control_fan)
        application.router.add_post("/api/control/mode", dashboard.handle_control_mode)
        application.router.add_post("/api/control/target", dashboard.handle_control_target)
        application.router.add_post("/api/control/policy", dashboard.handle_control_policy)
        application.router.add_post("/api/control/power", dashboard.handle_control_power)
        self.client = TestClient(TestServer(application))
        await self.client.start_server()
        self.origin = str(self.client.make_url("/").origin())

    async def asyncTearDown(self):
        await self.client.close()
        self.env.stop()
        dashboard.reset_control_rate_limit()
        self.controller.detach()
        self.store.close()
        self.tmp.cleanup()

    def post(self, path, body, *, headers=None):
        merged = {"Origin": self.origin, "Content-Type": "application/json"}
        if headers:
            merged.update(headers)
        return self.client.post(path, data=json.dumps(body), headers=merged)

    async def test_get_snapshot_and_log(self):
        response = await self.client.get("/api/control")
        self.assertEqual(response.status, 200)
        snapshot = await response.json()
        self.assertIn("device", snapshot)
        self.assertIn("config", snapshot)
        self.assertIn("freshness", snapshot)
        self.assertIn("policy", snapshot)
        self.assertIn("exploration_state", snapshot["policy"])

        await self.post("/api/control/fan", {"speed": 2})
        log_response = await self.client.get("/api/control/log?hours=24&limit=10")
        self.assertEqual(log_response.status, 200)
        body = await log_response.json()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["rows"][0]["action"], "fan")
        self.assertEqual(body["rows"][0]["value"], "2")

        for query in ("hours=abc", "limit=abc", "hours=nan"):
            bad = await self.client.get(f"/api/control/log?{query}")
            self.assertEqual(bad.status, 400)

    async def test_origin_content_type_and_json_validation(self):
        missing_origin = await self.client.post(
            "/api/control/fan", data=json.dumps({"speed": 2}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(missing_origin.status, 403)
        self.assertEqual((await missing_origin.json())["error"], "invalid_origin")

        foreign = await self.post(
            "/api/control/fan", {"speed": 2}, headers={"Origin": "https://evil.example"}
        )
        self.assertEqual(foreign.status, 403)
        self.assertEqual(self.purifier.calls, [])

        wrong_type = await self.client.post(
            "/api/control/fan", data="speed=2",
            headers={"Origin": self.origin, "Content-Type": "text/plain"},
        )
        self.assertEqual(wrong_type.status, 415)
        self.assertEqual((await wrong_type.json())["error"], "invalid_content_type")

        bad_json = await self.client.post(
            "/api/control/fan", data="{not json",
            headers={"Origin": self.origin, "Content-Type": "application/json"},
        )
        self.assertEqual(bad_json.status, 400)
        self.assertEqual((await bad_json.json())["error"], "invalid_json")

        array_json = await self.client.post(
            "/api/control/fan", data="[1, 2]",
            headers={"Origin": self.origin, "Content-Type": "application/json"},
        )
        self.assertEqual(array_json.status, 400)
        self.assertEqual((await array_json.json())["error"], "invalid_json")
        self.assertEqual(self.purifier.calls, [])

    async def test_fan_command_and_validation_statuses(self):
        bad = await self.post("/api/control/fan", {"speed": 4})
        self.assertEqual(bad.status, 400)
        self.assertEqual((await bad.json())["error"], "invalid_speed")

        ok = await self.post("/api/control/fan", {"speed": 2})
        self.assertEqual(ok.status, 200)
        body = await ok.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["path"], "rest")
        self.assertEqual(self.purifier.calls, [("fan", 2)])

        self.purifier.fail = "fan"
        failed = await self.post("/api/control/fan", {"speed": 3})
        self.assertEqual(failed.status, 502)
        self.assertEqual((await failed.json())["result"], "error")

    async def test_safety_rejection_is_409_and_cooldown_is_429(self):
        self.hub.status["mqtt"] = "disconnected"
        down = await self.post("/api/control/fan", {"speed": 2})
        self.assertEqual(down.status, 409)
        self.assertEqual((await down.json())["error"], "mqtt_down")

        self.hub.status["mqtt"] = "connected"
        self.controller.config = ControlConfig(
            enabled=True, dry_run=False, cooldown_seconds=60.0,
            min_dwell_seconds=0.0, max_commands_per_hour=100,
        )
        first = await self.post("/api/control/fan", {"speed": 2})
        self.assertEqual(first.status, 200)
        second = await self.post("/api/control/fan", {"speed": 3})
        self.assertEqual(second.status, 429)
        self.assertEqual((await second.json())["error"], "cooldown")
        self.assertEqual(second.headers.get("Retry-After"), "60")

        self.controller.config = ControlConfig(enabled=False, dry_run=False)
        disabled = await self.post("/api/control/fan", {"speed": 2})
        self.assertEqual(disabled.status, 409)
        self.assertEqual((await disabled.json())["error"], "control_disabled")

    async def test_control_rate_limit_is_ten_per_minute_per_ip(self):
        for index in range(10):
            response = await self.post("/api/control/fan", {"speed": 2})
            self.assertEqual(response.status, 200, index)
        blocked = await self.post("/api/control/fan", {"speed": 2})
        self.assertEqual(blocked.status, 429)
        self.assertEqual((await blocked.json())["error"], "rate_limited")
        self.assertEqual(blocked.headers.get("Retry-After"), "60")
        # The blocked request must not reach the device.
        self.assertEqual(len(self.purifier.calls), 10)

    async def test_mode_target_policy_and_power_routes(self):
        mode = await self.post("/api/control/mode", {"mode": "auto"})
        self.assertEqual(mode.status, 200)
        self.assertEqual((await mode.json())["mode"], "auto")
        bad_mode = await self.post("/api/control/mode", {"mode": "sleep"})
        self.assertEqual(bad_mode.status, 400)

        target = await self.post(
            "/api/control/target",
            {"target_pm25": 38, "max_fan_speed": 2, "policy_version": "learned-v1"},
        )
        self.assertEqual(target.status, 200)
        target_body = await target.json()
        self.assertEqual(target_body["target_pm25"], 38.0)
        self.assertEqual(target_body["max_fan_speed"], 2)
        self.assertEqual(target_body["policy_version"], "learned-v1")
        bad_target = await self.post("/api/control/target", {"target_pm25": 5})
        self.assertEqual(bad_target.status, 400)

        policy = await self.post("/api/control/policy", {"policy_version": "rule-v1"})
        self.assertEqual(policy.status, 200)
        self.assertEqual((await policy.json())["policy_version"], "rule-v1")
        bad_policy = await self.post("/api/control/policy", {"policy_version": "magic"})
        self.assertEqual(bad_policy.status, 400)

        unconfirmed = await self.post("/api/control/power", {"on": False})
        self.assertEqual(unconfirmed.status, 400)
        self.assertEqual((await unconfirmed.json())["error"], "confirm_required")
        self.assertEqual(self.purifier.calls, [])

        confirmed = await self.post(
            "/api/control/power", {"on": False, "confirm": True}
        )
        self.assertEqual(confirmed.status, 200)
        self.assertFalse(self.purifier.is_on)
        self.assertEqual(self.purifier.calls, [("power", False)])

    async def test_auth_and_unavailable_controller(self):
        self.env.stop()
        with patch.dict(os.environ, {
            "AQI_USERNAME": "alice",
            "AQI_PASSWORD": "correct horse",
            "AQI_COOKIE_INSECURE_LOCAL": "1",
        }, clear=True):
            protected = await self.client.get("/api/control")
        self.assertEqual(protected.status, 401)
        # Restart env patch for tearDown consistency.
        self.env = patch.dict(os.environ, {"AQI_AUTH_DISABLED": "1"}, clear=True)
        self.env.start()

        self.hub.controller = None
        unavailable = await self.client.get("/api/control")
        self.assertEqual(unavailable.status, 503)
        post = await self.post("/api/control/fan", {"speed": 2})
        self.assertEqual(post.status, 503)
        self.assertEqual((await post.json())["error"], "control_unavailable")


if __name__ == "__main__":
    unittest.main()

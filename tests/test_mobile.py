import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import app as dashboard
import push as push_service
from aqi_auth import create_session_token


def _expo_token(label: str) -> str:
    """Build a fake Expo token at runtime (keeps secret scanners quiet)."""
    return "ExponentPushToken[" + label + "]"


class PushLogicTests(unittest.TestCase):
    def test_expo_push_url_is_allowlisted(self):
        self.assertEqual(
            push_service._validated_expo_push_url("https://exp.host/--/api/v2/push/send"),
            "https://exp.host/--/api/v2/push/send",
        )
        self.assertEqual(
            push_service._validated_expo_push_url("http://exp.host/--/api/v2/push/send"),
            push_service.DEFAULT_EXPO_PUSH_URL,
        )
        self.assertEqual(
            push_service._validated_expo_push_url("https://evil.example/--/api/v2/push/send"),
            push_service.DEFAULT_EXPO_PUSH_URL,
        )
        self.assertEqual(
            push_service._validated_expo_push_url("https://exp.host.evil.example/--/api/v2/push/send"),
            push_service.DEFAULT_EXPO_PUSH_URL,
        )

    def test_epa_conversion_and_categories(self):
        self.assertEqual(push_service.forecast.pm25_to_aqi(12.0), 50)
        self.assertEqual(push_service.forecast.pm25_to_aqi(12.1), 51)
        self.assertEqual(push_service.forecast.pm25_to_aqi(35.4), 100)
        self.assertEqual(push_service.forecast.pm25_to_aqi(35.5), 101)
        self.assertEqual(push_service.category_for_aqi(50)["label"], "Good")
        self.assertEqual(push_service.category_for_aqi(120)["color"], "#ff7e00")
        self.assertEqual(push_service.category_for_aqi(None)["band"], "waiting")

    def test_alert_triggers_once_per_crossing_and_respects_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = dashboard.Store(Path(tmp) / "aqi.sqlite3")
            hub = dashboard.Hub(store)
            store.set_setting("push_thresholds", [100, 150])
            store.set_setting("push_state", {"aqi": 80, "band": "moderate", "at": 1_000})
            snapshot = {"aqi": 105, "pm25": 38.0, "outdoor_aqi": 60, "category": "Unhealthy for sensitive groups"}
            alert = push_service.evaluate_alert(hub, snapshot, now=10_000)
            self.assertIsNotNone(alert)
            self.assertIn("100", alert["title"])
            # Cooldown suppresses the next reading even if the band worsens.
            self.assertIsNone(push_service.evaluate_alert(hub, {**snapshot, "aqi": 160}, now=10_100))
            # After cooldown, worsening into a new band alerts again.
            later = push_service.evaluate_alert(hub, {**snapshot, "aqi": 160}, now=10_000 + push_service.ALERT_COOLDOWN_SECONDS + 1)
            self.assertIsNotNone(later)
            self.assertEqual(later["data"]["band"], "unhealthy")
            store.close()

    def test_push_token_storage_and_invalid_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = dashboard.Store(Path(tmp) / "aqi.sqlite3")
            count = store.register_push_token(
                "ExponentPushToken[example123456789]",
                platform="android",
                live_notification=True,
                widget_enabled=True,
            )
            self.assertEqual(count, 1)
            self.assertEqual(len(store.list_push_tokens(refresh_only=True)), 1)
            store.unregister_push_token("ExponentPushToken[example123456789]")
            self.assertEqual(store.push_token_count(), 0)
            with self.assertRaises(ValueError):
                push_service.set_push_thresholds(store, [])
            self.assertEqual(push_service.set_push_thresholds(store, [100, 150]), [100, 150])
            store.close()


class MobileApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {
            "AQI_USERNAME": "alice",
            "AQI_PASSWORD": "correct horse",
            "AQI_COOKIE_INSECURE_LOCAL": "1",
        }, clear=True)
        self.env.start()
        dashboard._LOGIN_FAILURES.clear()
        dashboard.reset_control_rate_limit()
        dashboard.reset_push_token_rate_limit()

        self.tmp = tempfile.TemporaryDirectory()
        self.store = dashboard.Store(Path(self.tmp.name) / "aqi.sqlite3")
        self.hub = dashboard.Hub(self.store)
        self.hub.add_reading(120, "mqtt", {
            "is_on": True, "fan_speed": 3, "mode": "manual", "filter_life": 88,
        })
        self.store.set_location("Home", 19.07, 72.87)
        self.store.set_setting("outdoor_current", {"pm25": 42.0, "us_aqi": 118})

        application = web.Application(middlewares=[dashboard.auth_middleware])
        application["hub"] = self.hub
        application["session_version"] = 0
        application.router.add_post("/api/mobile/login", dashboard.handle_mobile_login)
        application.router.add_post("/api/mobile/logout", dashboard.handle_mobile_logout)
        application.router.add_get("/api/mobile/snapshot", dashboard.handle_mobile_snapshot)
        application.router.add_post("/api/mobile/push-token", dashboard.handle_mobile_push_register)
        application.router.add_delete("/api/mobile/push-token", dashboard.handle_mobile_push_unregister)
        application.router.add_get("/api/mobile/push/status", dashboard.handle_mobile_push_status)
        application.router.add_post("/api/mobile/push/thresholds", dashboard.handle_mobile_push_thresholds)
        self.client = TestClient(TestServer(application))
        await self.client.start_server()
        self.origin = str(self.client.make_url("/").origin())

    async def asyncTearDown(self):
        await self.client.close()
        self.store.close()
        self.tmp.cleanup()
        self.env.stop()

    async def test_login_snapshot_push_and_revocation(self):
        with patch.object(dashboard, "ALLOWED_ORIGINS", (self.origin,)):
            bad = await self.client.post(
                "/api/mobile/login",
                json={"username": "alice", "password": "wrong"},
                headers={"Origin": self.origin},
            )
            self.assertEqual(bad.status, 401)

            resp = await self.client.post(
                "/api/mobile/login",
                json={"username": "alice", "password": "correct horse"},
                headers={"Origin": self.origin},
            )
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            token = body["token"]
            headers = {"Authorization": f"Bearer {token}", "Origin": self.origin}

            snap = await self.client.get("/api/mobile/snapshot", headers=headers)
            self.assertEqual(snap.status, 200)
            data = await snap.json()
            self.assertEqual(data["pm25"], 120)
            self.assertEqual(data["color"], "#ff0000")
            self.assertEqual(data["band"], "unhealthy")
            self.assertEqual(data["fan_speed"], 3)
            self.assertEqual(data["outdoor_aqi"], 118)
            self.assertEqual(data["location_name"], "Home")
            self.assertTrue(data["fresh"])

            # Browser cookie tokens must not be accepted as mobile bearer tokens.
            cookie_token, _ = create_session_token("alice", kind="session")
            denied = await self.client.get(
                "/api/mobile/snapshot",
                headers={"Authorization": f"Bearer {cookie_token}"},
            )
            self.assertEqual(denied.status, 401)

            push_token = _expo_token("test-device-1234567890")
            reg = await self.client.post(
                "/api/mobile/push-token",
                json={"token": push_token, "platform": "android", "live_notification": True},
                headers=headers,
            )
            self.assertEqual(reg.status, 200)
            self.assertEqual((await reg.json())["tokens"], 1)

            status = await self.client.get("/api/mobile/push/status", headers=headers)
            self.assertEqual((await status.json())["registered_tokens"], 1)

            thresholds = await self.client.post(
                "/api/mobile/push/thresholds",
                json={"thresholds": [100, 150, 200]},
                headers=headers,
            )
            self.assertEqual(thresholds.status, 200)
            self.assertEqual((await thresholds.json())["thresholds"], [100, 150, 200])

            out = await self.client.delete(
                "/api/mobile/push-token", json={"token": push_token}, headers=headers
            )
            self.assertEqual(out.status, 200)
            self.assertEqual((await out.json())["tokens"], 0)

            revoked = await self.client.post("/api/mobile/logout", headers=headers)
            self.assertEqual(revoked.status, 200)
            after = await self.client.get("/api/mobile/snapshot", headers=headers)
            self.assertEqual(after.status, 401)

    async def test_push_token_endpoints_are_rate_limited(self):
        with patch.object(dashboard, "ALLOWED_ORIGINS", (self.origin,)):
            login = await self.client.post(
                "/api/mobile/login",
                json={"username": "alice", "password": "correct horse"},
                headers={"Origin": self.origin},
            )
            self.assertEqual(login.status, 200)
            token = (await login.json())["token"]
        headers = {"Authorization": f"Bearer {token}", "Origin": self.origin}
        with patch.object(dashboard, "PUSH_TOKEN_RATE_MAX", 1):
            first = await self.client.post(
                "/api/mobile/push-token",
                json={"token": _expo_token("rate-limit-device")},
                headers=headers,
            )
            self.assertEqual(first.status, 200)
            blocked = await self.client.post(
                "/api/mobile/push-token",
                json={"token": _expo_token("rate-limit-device-two")},
                headers=headers,
            )
            self.assertEqual(blocked.status, 429)


if __name__ == "__main__":
    unittest.main()

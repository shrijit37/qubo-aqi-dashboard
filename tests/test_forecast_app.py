import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import app as dashboard
import forecast as forecast_model


def seeded_store(path):
    store = dashboard.Store(path)
    now = int(time.time() // 60) * 60
    for index in range(30):
        minute = now - (29 - index) * 60
        value = 100 - index * 2
        store.record(value, "mqtt", {}, ts=minute)
    return store, now


class ForecastHubTests(unittest.TestCase):
    def test_forecast_is_logged_once_per_minute_and_in_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, minute = seeded_store(Path(tmp) / "aqi.sqlite3")
            try:
                hub = dashboard.Hub(store)
                first = hub.refresh_forecast(minute)
                self.assertTrue(first["available"])
                self.assertEqual(hub.snapshot()["forecast"]["at_minute"], minute)
                self.assertEqual(store.conn.execute(
                    "SELECT COUNT(*) FROM forecast_log"
                ).fetchone()[0], 1)

                # Ten MQTT samples in the same minute must not re-fit or
                # overwrite the forecast.
                for _ in range(10):
                    self.assertIs(hub.refresh_forecast(minute), first)
                self.assertEqual(store.conn.execute(
                    "SELECT COUNT(*) FROM forecast_log"
                ).fetchone()[0], 1)
            finally:
                store.close()


    def test_unavailable_forecast_retries_within_the_same_minute(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, minute = seeded_store(Path(tmp) / "aqi.sqlite3")
            try:
                hub = dashboard.Hub(store)
                valid = forecast_model.predict(store.history(2, 500), minute)
                self.assertTrue(valid["available"])
                first = forecast_model.unavailable("insufficient_data", minute)
                with patch.object(dashboard.forecast_model, "predict", side_effect=[first, valid]) as predicted:
                    self.assertFalse(hub.refresh_forecast(minute)["available"])
                    self.assertTrue(hub.refresh_forecast(minute)["available"])
                    self.assertEqual(predicted.call_count, 2)
            finally:
                store.close()

    def test_forecast_stamp_uses_the_reading_minute(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, minute = seeded_store(Path(tmp) / "aqi.sqlite3")
            try:
                hub = dashboard.Hub(store)
                earlier = minute - 5 * 60
                result = hub.refresh_forecast(earlier)
                self.assertTrue(result["available"])
                self.assertEqual(result["at_minute"], earlier)
                self.assertTrue(store.has_forecast(earlier))
            finally:
                store.close()


    def test_reading_event_carries_the_forecast(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, minute = seeded_store(Path(tmp) / "aqi.sqlite3")
            try:
                hub = dashboard.Hub(store)
                queue = asyncio.Queue(maxsize=10)
                hub.subscribers.add(queue)
                hub.add_reading(80, "mqtt", {})
                message = queue.get_nowait()
                self.assertEqual(message["type"], "reading")
                self.assertEqual(message["forecast"]["at_minute"], minute)
                self.assertEqual(hub.snapshot()["forecast"], message["forecast"])
            finally:
                store.close()


class ForecastApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_current_forecast_and_live_scores(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, minute = seeded_store(Path(tmp) / "aqi.sqlite3")
            store.log_forecast(store.latest_forecast() or {
                "available": True, "at_minute": minute,
                "created_at": "2026-12-03T00:00:00+00:00", "model": "test",
                "anchor_pm25": 100, "anchor_aqi": 160, "direction": "improving",
                "confidence": "moderate", "target_aqi": 100, "target_band": "moderate",
                "improvement_min": None, "improvement_status": "none", "points": [],
            })
            try:
                hub = SimpleNamespace(store=store, forecast=store.latest_forecast())
                application = web.Application(middlewares=[dashboard.auth_middleware])
                application["hub"] = hub
                application.router.add_get("/api/forecast", dashboard.handle_forecast)
                client = TestClient(TestServer(application))
                await client.start_server()
                try:
                    with patch.dict(os.environ, {"AQI_AUTH_DISABLED": "1"}, clear=True):
                        response = await client.get("/api/forecast")
                    self.assertEqual(response.status, 200)
                    body = await response.json()
                    self.assertEqual(body["current"]["at_minute"], minute)
                    self.assertIn("accuracy", body)
                    self.assertIn("improvement", body["accuracy"])
                    self.assertIn("recent", body)
                finally:
                    await client.close()
            finally:
                store.close()

    async def test_location_change_invalidates_the_forecast(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, minute = seeded_store(Path(tmp) / "aqi.sqlite3")
            try:
                hub = dashboard.Hub(store)
                self.assertTrue(hub.refresh_forecast(minute)["available"])
                application = web.Application()
                application["hub"] = hub
                application["outdoor_session"] = SimpleNamespace()
                application.router.add_post("/api/location", dashboard.handle_location_post)
                client = TestClient(TestServer(application))
                await client.start_server()
                try:
                    with patch.object(dashboard, "fetch_outdoor", new_callable=AsyncMock):
                        response = await client.post(
                            "/api/location",
                            json={"name": "Elsewhere", "latitude": 10.0, "longitude": 20.0},
                        )
                    self.assertEqual(response.status, 200)
                finally:
                    await client.close()
                self.assertIsNone(hub.forecast)
                self.assertIsNone(hub.snapshot()["forecast"])
                self.assertEqual(store.conn.execute(
                    "SELECT COUNT(*) FROM forecast_log"
                ).fetchone()[0], 0)
            finally:
                store.close()

    async def test_forecast_route_requires_authentication(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, _ = seeded_store(Path(tmp) / "aqi.sqlite3")
            try:
                hub = SimpleNamespace(store=store, forecast=store.latest_forecast())
                application = web.Application(middlewares=[dashboard.auth_middleware])
                application["hub"] = hub
                application.router.add_get("/api/forecast", dashboard.handle_forecast)
                client = TestClient(TestServer(application))
                await client.start_server()
                try:
                    with patch.dict(os.environ, {
                        "AQI_USERNAME": "alice", "AQI_PASSWORD": "correct horse",
                    }, clear=True):
                        response = await client.get("/api/forecast")
                    self.assertEqual(response.status, 401)
                finally:
                    await client.close()
            finally:
                store.close()

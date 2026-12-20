import tempfile
import time
import unittest
from pathlib import Path

import app as dashboard
from freshness import FreshnessTracker


NOW = 1_800_000_000.0  # exact minute boundary


class FreshnessTrackerTests(unittest.TestCase):
    def tracker(self, latest_row=None, **kwargs):
        return FreshnessTracker(
            stale_after_seconds=kwargs.pop("stale_after_seconds", 180.0),
            restart_after_seconds=kwargs.pop("restart_after_seconds", 600.0),
            latest_row=latest_row,
        )

    def test_restore_from_old_reading_is_stale_after_restart(self):
        tracker = self.tracker({"minute": int(NOW - 600), "avg_pm25": 88})
        status = tracker.status(NOW)
        self.assertFalse(status["fresh"])
        self.assertTrue(status["stale"])
        self.assertEqual(status["reason"], "no_fresh_samples")
        self.assertAlmostEqual(status["age_seconds"], 600.0)
        self.assertEqual(status["last_fresh_pm25"], 88.0)

    def test_restore_from_recent_reading_is_fresh(self):
        tracker = self.tracker({"minute": int(NOW - 60), "pm25": 12.5})
        status = tracker.status(NOW)
        self.assertTrue(status["fresh"])
        self.assertFalse(status["stale"])
        self.assertIsNone(status["reason"])
        self.assertEqual(status["last_fresh_pm25"], 12.5)

    def test_empty_tracker_is_stale(self):
        status = self.tracker().status(NOW)
        self.assertFalse(status["fresh"])
        self.assertEqual(status["reason"], "no_data")
        self.assertIsNone(status["age_seconds"])

    def test_mqtt_event_refreshes_freshness(self):
        tracker = self.tracker()
        tracker.note_mqtt(42, NOW)
        status = tracker.status(NOW + 179)
        self.assertTrue(status["fresh"])
        self.assertEqual(status["last_mqtt_at"], NOW)
        self.assertEqual(status["last_fresh_pm25"], 42.0)
        stale = tracker.status(NOW + 181)
        self.assertFalse(stale["fresh"])
        self.assertEqual(stale["reason"], "no_fresh_samples")

    def test_unparseable_mqtt_event_marks_listener_alive_only(self):
        tracker = self.tracker()
        tracker.note_mqtt(None, NOW)
        self.assertEqual(tracker.status(NOW)["last_mqtt_at"], NOW)
        self.assertIsNone(tracker.status(NOW)["last_fresh_at"])
        self.assertFalse(tracker.status(NOW)["fresh"])
        self.assertFalse(tracker.restart_due(NOW - 1000, NOW + 599))
        self.assertTrue(tracker.restart_due(NOW - 1000, NOW + 600))
        # A valid event later restores fresh samples.
        tracker.note_mqtt(25, NOW + 610)
        self.assertTrue(tracker.status(NOW + 615)["fresh"])

    def test_rest_changed_value_is_fresh_and_repeat_follows_grace(self):
        tracker = self.tracker({"minute": int(NOW - 600), "avg_pm25": 50})
        self.assertFalse(tracker.status(NOW)["fresh"])

        record, fresh_signal, reason = tracker.accept_rest(42, NOW)
        self.assertEqual((record, fresh_signal, reason), (True, True, None))
        self.assertTrue(tracker.status(NOW)["fresh"])
        self.assertEqual(tracker.status(NOW)["last_fresh_pm25"], 42.0)

        # An unchanged value inside the three-minute grace window is still
        # recorded (low-quality fallback) but is not new fresh evidence.
        record, fresh_signal, reason = tracker.accept_rest(42, NOW + 60)
        self.assertEqual((record, fresh_signal, reason), (True, False, None))
        self.assertTrue(tracker.status(NOW + 60)["fresh"])

        # Once the sensor has been silent past the window, identical shadow
        # values are frozen repeats and must not become new minute rows.
        record, fresh_signal, reason = tracker.accept_rest(42, NOW + 181)
        self.assertEqual((record, fresh_signal, reason), (False, False, "rest_value_unchanged"))
        status = tracker.status(NOW + 181)
        self.assertFalse(status["fresh"])
        self.assertEqual(status["reason"], "rest_value_unchanged")

        # A later changed value proves the feed revived.
        record, fresh_signal, reason = tracker.accept_rest(41, NOW + 200)
        self.assertEqual((record, fresh_signal, reason), (True, True, None))
        self.assertTrue(tracker.status(NOW + 200)["fresh"])
        self.assertEqual(tracker.status(NOW + 200)["reason"], None)

    def test_rest_missing_or_invalid_value_is_skipped(self):
        tracker = self.tracker()
        self.assertEqual(tracker.accept_rest(None, NOW), (False, False, "missing_pm25"))
        self.assertEqual(tracker.accept_rest("bad", NOW), (False, False, "invalid_pm25"))
        self.assertEqual(tracker.accept_rest(float("nan"), NOW), (False, False, "invalid_pm25"))
        self.assertEqual(tracker.accept_rest(float("inf"), NOW), (False, False, "invalid_pm25"))
        tracker.note_mqtt(float("nan"), NOW)
        self.assertEqual(tracker.status(NOW)["last_mqtt_at"], NOW)
        self.assertIsNone(tracker.status(NOW)["last_fresh_pm25"])
        self.assertFalse(tracker.status(NOW)["fresh"])

    def test_restart_due_uses_mqtt_silence_and_started_at(self):
        tracker = self.tracker(restart_after_seconds=600)
        tracker.note_mqtt(30, NOW)
        self.assertFalse(tracker.restart_due(NOW - 100, NOW + 599))
        self.assertTrue(tracker.restart_due(NOW - 100, NOW + 600))
        # A fresh collector start gets its own grace period even if the last
        # MQTT event was long ago.
        self.assertFalse(tracker.restart_due(NOW + 500, NOW + 601))
        tracker.note_mqtt(None, NOW + 700)
        self.assertFalse(tracker.restart_due(NOW + 500, NOW + 700 + 599))
        self.assertTrue(tracker.restart_due(NOW + 500, NOW + 700 + 600))


class HubFreshnessIntegrationTests(unittest.TestCase):
    def test_restart_from_stale_row_is_unhealthy_until_mqtt_arrives(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = dashboard.Store(Path(tmp) / "fresh.sqlite3")
            try:
                old = int(time.time() // 60) * 60 - 900
                store.record(88, "rest", {"is_on": True, "fan_speed": 3}, ts=old)
                hub = dashboard.Hub(store)
                hub.status["mqtt"] = "connected"
                health = hub.health()
                self.assertFalse(health["ok"])
                self.assertFalse(health["fresh"])
                self.assertTrue(health["stale"])
                self.assertIn(health["stale_reason"], ("no_fresh_samples", "rest_value_unchanged"))
                self.assertFalse(hub.snapshot()["freshness"]["fresh"])

                hub.add_reading(77, "mqtt", {"is_on": True, "fan_speed": 2, "source": "mqtt"})
                health = hub.health()
                self.assertTrue(health["ok"])
                self.assertTrue(health["fresh"])
                self.assertFalse(health["stale"])
                self.assertIsNone(health["stale_reason"])
                self.assertLessEqual(health["data_age_seconds"], 1.0)
                self.assertEqual(hub.snapshot()["freshness"]["last_fresh_pm25"], 77.0)

                # An MQTT event without PM2.5 proves the listener is alive but
                # does not turn stale data fresh.
                hub.freshness.last_fresh_at = time.time() - 500
                hub.freshness.note_mqtt(None)
                self.assertFalse(hub.health()["fresh"])
                self.assertFalse(hub.health()["ok"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

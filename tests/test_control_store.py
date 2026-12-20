import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

import app as dashboard


class ControlStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "old.sqlite3"
        self.store = None

    def tearDown(self):
        if self.store is not None:
            self.store.close()
        self.tmp.cleanup()

    def make_old_database(self):
        conn = sqlite3.connect(self.path)
        conn.executescript(
            """
            CREATE TABLE readings (
                minute INTEGER PRIMARY KEY,
                recorded_at TEXT NOT NULL,
                pm25 REAL NOT NULL,
                avg_pm25 REAL NOT NULL,
                min_pm25 REAL NOT NULL,
                max_pm25 REAL NOT NULL,
                sample_count INTEGER NOT NULL DEFAULT 1,
                source TEXT NOT NULL DEFAULT 'mqtt',
                is_on INTEGER,
                fan_speed INTEGER,
                mode TEXT,
                child_lock INTEGER,
                filter_life INTEGER
            );
            CREATE TABLE settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE outdoor (
                hour INTEGER PRIMARY KEY,
                pm25 REAL,
                us_aqi REAL,
                pm10 REAL,
                fetched_at TEXT NOT NULL
            );
            CREATE TABLE weather (
                hour INTEGER PRIMARY KEY,
                temp REAL,
                rh REAL,
                pressure REAL,
                wind_speed REAL,
                wind_dir REAL,
                fetched_at TEXT NOT NULL
            );
            """
        )
        conn.commit()
        conn.close()

    def test_old_database_is_migrated_in_place(self):
        self.make_old_database()
        self.store = dashboard.Store(self.path)
        reading_columns = {
            row[1] for row in self.store.conn.execute("PRAGMA table_info(readings)")
        }
        for column in (
            "aqi_state", "occupancy", "filter_time_remaining", "error_state",
            "signal_strength", "policy", "exploration",
        ):
            self.assertIn(column, reading_columns)
        control_columns = {
            row[1] for row in self.store.conn.execute("PRAGMA table_info(control_log)")
        }
        for column in (
            "policy", "exploration", "recommended_speed", "baseline_speed",
            "learned_speed", "predicted_pm25",
        ):
            self.assertIn(column, control_columns)
        telemetry_columns = {
            row[1] for row in self.store.conn.execute("PRAGMA table_info(telemetry)")
        }
        self.assertEqual(telemetry_columns, {"minute", "payload", "fetched_at"})

    def test_reading_records_phase_zero_fields_and_updates_state(self):
        self.store = dashboard.Store(self.path)
        minute = 1_800_000_000
        state = {
            "is_on": True, "fan_speed": 2, "mode": "manual", "child_lock": False,
            "filter_life": 87, "aqi_state": "good", "occupancy": "home",
            "filter_time_remaining": 4321, "error_state": "normal",
            "signal_strength": -61,
        }
        row = self.store.record(41, "mqtt", state, ts=minute)
        self.assertEqual(row["fan_speed"], 2)
        self.assertEqual(row["aqi_state"], "good")
        self.assertEqual(row["occupancy"], "home")
        self.assertEqual(row["filter_time_remaining"], 4321)
        self.assertEqual(row["error_state"], "normal")
        self.assertEqual(row["signal_strength"], -61)
        self.assertIsNone(row["policy"])
        self.assertEqual(row["exploration"], 0)

        self.store.set_reading_policy(minute, "exploration", True)
        tagged = self.store.latest()
        self.assertEqual(tagged["policy"], "exploration")
        self.assertEqual(tagged["exploration"], 1)

        self.store.update_state(
            {"source": "rest", "fan_speed": 3, "signal_strength": -59,
             "error_state": "none", "filter_time_remaining": 4300},
            ts=minute,
        )
        updated = self.store.latest()
        self.assertEqual(updated["fan_speed"], 3)
        self.assertEqual(updated["signal_strength"], -59)
        self.assertEqual(updated["error_state"], "none")
        self.assertEqual(updated["filter_time_remaining"], 4300)
        # Unspecified fields stay intact (COALESCE).
        self.assertEqual(updated["aqi_state"], "good")
        self.assertEqual(updated["occupancy"], "home")

    def test_telemetry_payload_is_allowlisted_and_upserted(self):
        self.store = dashboard.Store(self.path)
        minute = 1_800_000_000
        reported = {
            "aqiStatus_PM25": 52,
            "aqiStatus_state": "good",
            "fanSpeedControl_speed": "2",
            "signal_strength": -55,
            "filterReset_percentage": 80,
            "filterReset_timeRemaining": 1234,
            "geoFence_state": "home",
            "wifi_ssid": "private-network",
            "device_ip": "192.168.1.20",
            "geoFence_latitude": 12.34,
            "some_account_key": "secret",
        }
        self.assertTrue(self.store.save_telemetry(minute, reported))
        latest = self.store.latest_telemetry()
        self.assertEqual(latest["minute"], minute)
        payload = latest["payload"]
        self.assertEqual(payload["aqiStatus_PM25"], 52)
        self.assertEqual(payload["signal_strength"], -55)
        self.assertEqual(payload["filterReset_timeRemaining"], 1234)
        for forbidden in ("wifi_ssid", "device_ip", "geoFence_latitude", "some_account_key"):
            self.assertNotIn(forbidden, payload)
        self.assertEqual(
            set(payload),
            {
                "aqiStatus_PM25", "aqiStatus_state", "fanSpeedControl_speed",
                "signal_strength", "filterReset_percentage",
                "filterReset_timeRemaining", "geoFence_state",
            },
        )

        self.assertTrue(self.store.save_telemetry(minute, {"aqiStatus_PM25": 60}))
        self.assertEqual(self.store.latest_telemetry()["payload"], {"aqiStatus_PM25": 60})
        self.assertFalse(self.store.save_telemetry(minute + 60, {}))
        self.assertFalse(self.store.save_telemetry(minute + 120, ["not", "a", "dict"]))

    def test_control_log_queries_and_last_command_filtering(self):
        self.store = dashboard.Store(self.path)
        now = time.time()
        old_id = self.store.log_control(
            actor="auto", action="policy", result="shadow", value=2,
            reason="turn_up", pm25=48, outdoor_pm25=70, at=now - 48 * 3600,
            policy="rule", recommended_speed=2, baseline_speed=2, learned_speed=2,
            predicted_pm25=35.5,
        )
        policy_id = self.store.log_control(
            actor="auto", action="policy", result="dry_run", value=2,
            reason="turn_up", pm25=48, outdoor_pm25=70, at=now - 10,
            policy="rule", recommended_speed=2, baseline_speed=2, learned_speed=1,
            predicted_pm25=31.2,
        )
        fan_id = self.store.log_control(
            actor="user", action="fan", result="ok", value=2, reason="api_fan",
            pm25=48, outdoor_pm25=70, at=now - 5, policy="manual", exploration=True,
        )
        config_id = self.store.log_control(
            actor="user", action="config", result="ok", value="auto",
            reason="set_control_mode", at=now - 1,
        )
        self.assertLess(old_id, policy_id)
        self.assertLess(policy_id, fan_id)
        self.assertLess(fan_id, config_id)

        self.assertEqual(self.store.last_policy()["id"], policy_id)
        self.assertEqual(self.store.last_command()["id"], fan_id)
        self.assertEqual(self.store.last_control()["id"], config_id)
        latest_policy = self.store.last_policy()
        self.assertEqual(latest_policy["predicted_pm25"], 31.2)
        self.assertEqual(latest_policy["learned_speed"], 1)
        self.assertIs(latest_policy["exploration"], False)
        latest_command = self.store.last_command()
        self.assertIs(latest_command["exploration"], True)

        recent = self.store.recent_control_log(hours=24, limit=50)
        self.assertEqual([row["id"] for row in recent], [config_id, fan_id, policy_id])
        self.assertEqual(len(self.store.recent_control_log(hours=24, limit=2)), 2)
        self.assertEqual(
            len(self.store.recent_control_log(hours=72, limit=50)), 4
        )
        older = self.store.recent_control_log(hours=72, limit=50)[-1]
        self.assertEqual(older["id"], old_id)
        self.assertEqual(older["predicted_pm25"], 35.5)

    def test_outdoor_and_recent_readings_helpers(self):
        self.store = dashboard.Store(self.path)
        minute = 1_800_000_060
        hour = minute // 3600 * 3600
        self.store.upsert_outdoor(hour, 33.5, 95.0, 20.0)
        self.assertEqual(self.store.outdoor_for_minute(minute), 33.5)
        self.assertIsNone(self.store.outdoor_for_minute(hour - 3600))
        for offset, pm in ((0, 30), (-60, 31), (-120, 32), (-600, 10)):
            self.store.record(pm, "mqtt", {"is_on": True, "fan_speed": 1}, ts=minute + offset)
        self.assertEqual([r["minute"] for r in self.store.last_readings(2)],
                         [minute - 60, minute])
        recent = self.store.recent_readings_ending(minute, minutes=5)
        self.assertEqual([r["minute"] for r in recent],
                         [minute - 120, minute - 60, minute])


if __name__ == "__main__":
    unittest.main()

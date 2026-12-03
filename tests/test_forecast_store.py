import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

import forecast
from forecast_store import FORECAST_SCHEMA, ForecastStoreMixin


class MemoryStore(ForecastStoreMixin):
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            "CREATE TABLE readings (minute INTEGER PRIMARY KEY, pm25 REAL NOT NULL, "
            "avg_pm25 REAL);" + FORECAST_SCHEMA
        )

    def add(self, minute, pm25):
        self.conn.execute(
            "INSERT OR REPLACE INTO readings(minute, pm25, avg_pm25) VALUES (?, ?, ?)",
            (minute, pm25, pm25),
        )
        self.conn.commit()

    def close(self):
        self.conn.close()


def forecast_row(at_minute, **overrides):
    row = {
        "available": True,
        "at_minute": at_minute,
        "created_at": "2026-12-03T00:00:00+00:00",
        "model": "test",
        "anchor_pm25": 100.0,
        "anchor_aqi": 160,
        "current_band": "unhealthy",
        "slope": -1.0,
        "direction": "improving",
        "confidence": "moderate",
        "target_aqi": 100,
        "target_band": "moderate",
        "improvement_min": 10,
        "improvement_status": "expected",
        "points": [],
    }
    row.update(overrides)
    return row


class ForecastLogTests(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time() // 60) * 60
        self.store = MemoryStore()

    def tearDown(self):
        self.store.close()

    def test_log_and_restore_latest_forecast(self):
        for offset in (60, 30):
            result = forecast.predict(
                [{"minute": self.now - offset * 60 - i * 60,
                  "avg_pm25": 100 - i, "pm25": 100 - i} for i in range(20)],
                self.now - offset * 60,
            )
            self.store.log_forecast(result)
        self.assertTrue(self.store.has_forecast(self.now - 30 * 60))
        latest = self.store.latest_forecast()
        self.assertEqual(latest["at_minute"], self.now - 30 * 60)
        self.assertEqual(len(latest["points"]), 12)
        self.assertEqual(len(self.store.recent_forecasts(24)), 2)

    def test_restored_forecast_has_the_same_shape_as_a_live_one(self):
        values = [100 - i for i in range(30)]
        rows = [
            {"minute": self.now - (29 - i) * 60, "avg_pm25": v, "pm25": v}
            for i, v in enumerate(values)
        ]
        result = forecast.predict(rows, self.now)
        self.store.log_forecast(result)
        restored = self.store.latest_forecast()
        self.assertTrue(set(result).issubset(restored))
        self.assertEqual(restored["current_band"], result["current_band"])
        self.assertEqual(restored["slope"], result["slope"])

    def test_migration_adds_new_columns_to_an_old_database(self):
        old_schema = """
        CREATE TABLE forecast_log (
            minute INTEGER PRIMARY KEY, created_at TEXT NOT NULL,
            model_version TEXT NOT NULL, anchor_pm25 REAL, anchor_aqi INTEGER,
            direction TEXT NOT NULL, confidence TEXT NOT NULL,
            target_aqi INTEGER, target_band TEXT, improvement_min INTEGER,
            improvement_status TEXT NOT NULL, points TEXT NOT NULL
        );
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.sqlite3"
            conn = sqlite3.connect(path)
            conn.executescript(old_schema)
            conn.close()

            class OldStore(ForecastStoreMixin):
                def __init__(self):
                    self.conn = sqlite3.connect(path)
                    self.conn.row_factory = sqlite3.Row

            store = OldStore()
            try:
                store.ensure_forecast_columns()
                columns = {row[1] for row in store.conn.execute("PRAGMA table_info(forecast_log)")}
                self.assertIn("current_band", columns)
                self.assertIn("slope", columns)
            finally:
                store.conn.close()

    def test_unavailable_forecasts_are_not_logged(self):
        self.store.log_forecast(forecast.unavailable("insufficient_data", self.now))
        self.assertIsNone(self.store.latest_forecast())
        self.assertFalse(self.store.has_forecast(self.now))

    def test_scores_points_against_later_readings(self):
        past = self.now - 3600  # full 60 min horizon has elapsed
        values = [100 - i * 2 for i in range(30)]
        rows = [
            {"minute": past - (29 - i) * 60, "avg_pm25": v, "pm25": v}
            for i, v in enumerate(values)
        ]
        result = forecast.predict(rows, past)
        self.store.log_forecast(result)
        for point in result["points"]:
            self.store.add(point["minute"], point["pm25"] - 2)

        accuracy = self.store.forecast_accuracy(24)
        self.assertTrue(accuracy["available"])
        self.assertEqual(accuracy["comparisons"], 12)
        # Each future minute is one live comparison at its own horizon.
        self.assertEqual(accuracy["count_15m"], 1)
        self.assertEqual(accuracy["mae_15m"], 2.0)
        self.assertEqual(accuracy["horizons"][0]["minutes"], 5)

    def test_count_15m_is_not_the_total_comparison_count(self):
        at = self.now - 3600
        self.store.log_forecast(forecast_row(at, points=[
            {"offset": 5, "minute": at + 5 * 60, "pm25": 50.0},
        ]))
        self.store.add(at + 5 * 60, 55.0)
        accuracy = self.store.forecast_accuracy(24)
        self.assertEqual(accuracy["comparisons"], 1)
        self.assertEqual(accuracy["count_15m"], 0)
        self.assertIsNone(accuracy["mae_15m"])

    def test_improvement_hit_rate_requires_two_consecutive_better_minutes(self):
        at = self.now - 3600
        self.store.log_forecast(forecast_row(at))
        # Start above the target band, then cross into it for two minutes.
        self.store.add(at, 90)
        # 30 µg/m³ is AQI ~89 (moderate), held for two minutes: a hit.
        self.store.add(at + 10 * 60, 30)
        self.store.add(at + 11 * 60, 30)
        accuracy = self.store.forecast_accuracy(24)
        self.assertEqual(accuracy["improvement"]["count"], 1)
        self.assertEqual(accuracy["improvement"]["hits"], 1)

    def test_gap_cannot_count_as_two_consecutive_minutes(self):
        at = self.now - 3600
        self.store.log_forecast(forecast_row(at))
        self.store.add(at, 90)
        self.store.add(at + 10 * 60, 30)
        # Minute +11 is missing: +10 and +12 must not be treated as adjacent.
        self.store.add(at + 12 * 60, 30)
        accuracy = self.store.forecast_accuracy(24)
        self.assertEqual(accuracy["improvement"]["count"], 1)
        self.assertEqual(accuracy["improvement"]["hits"], 0)

    def test_already_good_air_is_not_an_improvement_hit(self):
        at = self.now - 3600
        self.store.log_forecast(forecast_row(at))
        self.store.add(at, 30)  # AQI ~89, already at/below the 100 target
        for minute in range(at + 60, at + 21 * 60, 60):
            self.store.add(minute, 30)
        accuracy = self.store.forecast_accuracy(24)
        # Not eligible for a crossing, so it is neither a hit nor a miss.
        self.assertEqual(accuracy["improvement"]["count"], 0)
        self.assertEqual(accuracy["improvement"]["hits"], 0)
        self.assertIsNone(accuracy["improvement"]["rate"])

    def test_improvement_miss_when_levels_stay_high(self):
        at = self.now - 3600
        self.store.log_forecast(forecast_row(at))
        self.store.add(at, 90)
        for minute in range(at + 60, at + 21 * 60, 60):
            self.store.add(minute, 90)
        accuracy = self.store.forecast_accuracy(24)
        self.assertEqual(accuracy["improvement"]["hits"], 0)
        self.assertEqual(accuracy["improvement"]["rate"], 0)

    def test_no_forecasts_returns_empty_scores(self):
        accuracy = self.store.forecast_accuracy(24)
        self.assertFalse(accuracy["available"])
        self.assertEqual(accuracy["comparisons"], 0)

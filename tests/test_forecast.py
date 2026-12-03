import unittest

import forecast


def readings(values, now):
    """One value per minute, ending at ``now`` (minute-aligned)."""
    end = int(now // 60) * 60
    return [
        {
            "minute": end - (len(values) - 1 - index) * 60,
            "pm25": value,
            "avg_pm25": value,
        }
        for index, value in enumerate(values)
    ]


class Pm25ToAqiTests(unittest.TestCase):
    def test_epa_breakpoints_match_the_client(self):
        self.assertEqual(forecast.pm25_to_aqi(0), 0)
        self.assertEqual(forecast.pm25_to_aqi(12), 50)
        self.assertEqual(forecast.pm25_to_aqi(35.4), 100)
        self.assertEqual(forecast.pm25_to_aqi(35.5), 101)
        self.assertEqual(forecast.pm25_to_aqi(55.5), 151)
        self.assertEqual(forecast.pm25_to_aqi(501), 500)
        self.assertIsNone(forecast.pm25_to_aqi(None))
        self.assertIsNone(forecast.pm25_to_aqi(float("nan")))

    def test_rounding_matches_the_client(self):
        self.assertEqual(forecast.round_tenth(12.25), 12.3)
        self.assertEqual(forecast.round_tenth(35.44), 35.4)
        self.assertEqual(forecast.pm25_to_aqi(12.25), 51)

    def test_bands(self):
        self.assertEqual(forecast.aqi_band(50), "good")
        self.assertEqual(forecast.aqi_band(101), "sensitive")
        self.assertEqual(forecast.aqi_band(501), "hazardous")


class PredictTests(unittest.TestCase):
    def setUp(self):
        self.now = int(__import__("time").time() // 60) * 60

    def test_falling_trend_forecasts_a_band_improvement(self):
        values = [150 - i * 3 for i in range(30)]
        result = forecast.predict(readings(values, self.now), self.now)
        self.assertTrue(result["available"])
        self.assertEqual(result["direction"], "improving")
        self.assertIsNotNone(result["improvement_min"])
        self.assertLessEqual(result["improvement_min"], forecast.MAX_HORIZON)
        self.assertLess(result["target_aqi"], result["anchor_aqi"])
        self.assertEqual(result["improvement_status"], "expected")
        self.assertEqual(len(result["points"]), 12)

    def test_rising_trend_does_not_claim_improvement(self):
        values = [40 + i * 3 for i in range(30)]
        result = forecast.predict(readings(values, self.now), self.now)
        self.assertEqual(result["direction"], "worsening")
        self.assertIsNone(result["improvement_min"])
        self.assertEqual(result["improvement_status"], "none")

    def test_flat_trend_is_steady(self):
        result = forecast.predict(readings([80] * 30, self.now), self.now)
        self.assertEqual(result["direction"], "steady")
        self.assertEqual(result["slope"], 0)
        self.assertEqual(result["improvement_status"], "none")

    def test_short_history_is_unavailable(self):
        result = forecast.predict(readings([90] * 5, self.now), self.now)
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "insufficient_data")
        self.assertEqual(result["points"], [])

    def test_stale_history_is_unavailable_when_predicting_now(self):
        rows = readings([90] * 30, self.now - 25 * 60)
        result = forecast.predict(rows, self.now)
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "stale_data")
        self.assertEqual(result["points"], [])

    def test_recent_history_still_forecasts(self):
        result = forecast.predict(readings([90] * 30, self.now - 60), self.now - 60)
        self.assertTrue(result["available"])

    def test_gap_breaks_the_window(self):
        rows = readings([90] * 20, self.now)
        for row in rows[:25]:
            row["minute"] -= 3600  # older hour, not contiguous
        result = forecast.predict(rows, self.now)
        self.assertFalse(result["available"])

    def test_single_sensor_spike_does_not_flip_the_trend(self):
        values = [80] * 30
        values[5] = 600
        result = forecast.predict(readings(values, self.now), self.now)
        self.assertEqual(result["direction"], "steady")
        self.assertLessEqual(result["anchor_pm25"], 500)

    def test_future_readings_are_ignored(self):
        rows = readings([80] * 30, self.now)
        rows.append({"minute": self.now + 3600, "pm25": 10, "avg_pm25": 10})
        result = forecast.predict(rows, self.now)
        self.assertEqual(result["direction"], "steady")

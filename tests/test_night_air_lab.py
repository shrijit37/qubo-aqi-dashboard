import unittest
from datetime import datetime, timezone

import night_air

LOC = {"name": "Reference", "latitude": 28.7017, "longitude": 77.417141}
DAY = int(datetime(2026, 12, 3, tzinfo=timezone.utc).timestamp() // 86400)


class SolarTests(unittest.TestCase):
    def test_delhi_december_sun_times(self):
        e = night_air.sun_event(LOC["latitude"], LOC["longitude"], DAY)
        sunrise = datetime.fromtimestamp(e["sunrise"], timezone.utc)
        sunset = datetime.fromtimestamp(e["sunset"], timezone.utc)
        self.assertEqual(sunrise.hour, 1)
        self.assertIn(sunrise.minute, range(25, 40))
        self.assertEqual(sunset.hour, 11)
        self.assertIn(sunset.minute, range(45, 55))
        self.assertLess(e["sunrise"], e["solar_noon"])
        self.assertLess(e["solar_noon"], e["sunset"])


class AnalyzeTests(unittest.TestCase):
    def build(self):
        start = (DAY - 1) * 86400
        readings, outdoor, weather = [], [], []
        for i in range(72):
            h = start + i * 3600
            ev = night_air.sun_event(LOC["latitude"], LOC["longitude"], h // 86400)
            night = h < ev["sunrise"] or h >= ev["sunset"]
            out = 180.0 if night else 110.0
            lag_h = h - 2 * 3600
            ev_lag = night_air.sun_event(LOC["latitude"], LOC["longitude"], lag_h // 86400)
            lag_night = lag_h < ev_lag["sunrise"] or lag_h >= ev_lag["sunset"]
            inside = (180.0 if lag_night else 110.0) * (0.65 if night else 0.1)
            outdoor.append({"hour": h, "pm25": out})
            weather.append({"hour": h, "temp": 11.0 if night else 22.0, "rh": 75, "pressure": 1010,
                            "wind_speed": 3, "wind_dir": 300})
            for m in range(3):
                readings.append({"minute": h + m * 60, "pm25": inside})
        return readings, outdoor, weather

    def test_empty_inputs(self):
        result = night_air.analyze([], [], [], None, 48)
        self.assertFalse(result["available"])
        self.assertIn("reason", result)

    def test_analysis_shape_and_lag(self):
        readings, outdoor, weather = self.build()
        result = night_air.analyze(readings, outdoor, weather, LOC, 48)
        self.assertTrue(result["available"])
        self.assertEqual(len(result["checks"]), 5)
        self.assertGreater(len(result["series"]), 40)
        self.assertIn("lag_levels", result["metrics"])
        self.assertIn(result["metrics"]["best_lag"], (2, 3))
        self.assertGreaterEqual(result["metrics"]["ratio_late"], result["metrics"]["ratio_early"])
        self.assertFalse(result["climate_available"])
        self.assertIn("verdict", result)


if __name__ == "__main__":
    unittest.main()

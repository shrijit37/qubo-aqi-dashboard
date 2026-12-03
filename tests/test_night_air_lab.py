import unittest
from datetime import datetime, timezone

import night_air

LOC = {"name": "Reference", "latitude": 28.7017, "longitude": 77.417141}
DAY = int(datetime(2026, 12, 3, tzinfo=timezone.utc).timestamp() // 86400)


def _hour_ts(ts):
    return int(ts // 3600) * 3600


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


    def test_polar_day_has_no_sunset(self):
        summer = int(datetime(2026, 6, 21, tzinfo=timezone.utc).timestamp() // 86400)
        north = night_air.sun_event(78.0, 15.0, summer)
        self.assertEqual(north["polar"], "day")
        self.assertIsNone(north["sunrise"])
        self.assertIsNone(north["sunset"])
        south = night_air.sun_event(-78.0, 15.0, summer)
        self.assertEqual(south["polar"], "night")
        self.assertIsNone(south["sunset"])

    def test_polar_day_cannot_pass_ratio_check(self):
        summer = int(datetime(2026, 6, 21, tzinfo=timezone.utc).timestamp() // 86400)
        ev = night_air.sun_event(78.0, 15.0, summer)
        noon = int(ev["solar_noon"] // 3600) * 3600 % 86400
        readings, outdoor = [], []
        for day in (summer - 1, summer):
            for i in range(24):
                h = day * 86400 + i * 3600
                readings.append({"minute": h, "pm25": 100.0 if h % 86400 >= noon else 10.0})
                outdoor.append({"hour": h, "pm25": 100.0})
        loc = {"name": "Polar", "latitude": 78.0, "longitude": 15.0}
        result = night_air.analyze(readings, outdoor, [], loc, 48)
        self.assertTrue(result["available"])
        self.assertIsNone(result["metrics"]["ratio_early"])
        ratio = next(c for c in result["checks"] if c["id"] == "ratio")
        self.assertFalse(ratio["pass"])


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
        self.assertEqual(result["reason"], "Set a location first")
        result = night_air.analyze([], [], [], LOC, 48)
        self.assertEqual(result["reason"], "No readings yet")

    def test_all_null_pm25(self):
        result = night_air.analyze(
            [{"minute": DAY * 86400, "pm25": None}], [], [], LOC, 48
        )
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "No valid indoor readings yet")

    def test_ratio_window_excludes_dawn(self):
        """Dawn and dusk have opposite ratios; only dusk may enter 'around sunset'."""
        readings, outdoor = [], []
        for day in (DAY - 1, DAY):
            ev = night_air.sun_event(LOC["latitude"], LOC["longitude"], day)
            for i in range(24):
                h = day * 86400 + i * 3600
                dusk = ev["sunset"] - 2 * 3600 <= h < ev["sunset"] + 2 * 3600
                dawn = ev["sunrise"] - 2 * 3600 <= h < ev["sunrise"]
                indoor = 10.0 if dusk else (100.0 if dawn else 10.0)
                readings.append({"minute": h, "pm25": indoor})
                outdoor.append({"hour": h, "pm25": 100.0})
        result = night_air.analyze(readings, outdoor, [], LOC, 48)
        self.assertTrue(result["available"])
        self.assertIsNotNone(result["metrics"]["ratio_early"])
        self.assertLess(abs(result["metrics"]["ratio_early"] - 0.1), 0.05)

    def test_longitude_crossing_utc_midnight(self):
        """Sunrise/sunset outside their UTC day must not be mislabelled."""
        east = {"name": "East", "latitude": -33.9, "longitude": 151.2}
        readings, outdoor = [], []
        for day in (DAY - 2, DAY - 1, DAY, DAY + 1):
            for i in range(24):
                h = day * 86400 + i * 3600
                readings.append({"minute": h, "pm25": 20.0})
                outdoor.append({"hour": h, "pm25": 100.0})
        result = night_air.analyze(readings, outdoor, [], east, 48)
        self.assertTrue(result["available"])
        by_hour = {r["hour"]: r["phase"] for r in result["series"]}
        e = night_air.sun_event(east["latitude"], east["longitude"], DAY)
        self.assertEqual(by_hour.get(_hour_ts(e["sunset"] + 3600)), "night")
        self.assertEqual(by_hour.get(_hour_ts((e["sunrise"] + e["sunset"]) // 2)), "day")
        self.assertEqual(by_hour.get(_hour_ts(e["sunrise"] - 3600)), "night")
        # First hour in the series precedes even the next sunrise: it is
        # daylight in Sydney (11:00 AEDT) and must not be called night.
        self.assertEqual(by_hour.get((DAY - 2) * 86400), "day")

    def test_zero_half_life_is_reported(self):
        """A computed 0.0 min half-life must not render as 'not enough runs'."""
        readings = []
        for day in (DAY - 1, DAY):
            ev = night_air.sun_event(LOC["latitude"], LOC["longitude"], day)
            for hour in (ev["sunrise"] + 3600, ev["sunset"] + 3600):
                base = int(hour // 3600) * 3600
                for i in range(8):
                    readings.append({"minute": base + i * 60, "pm25": 10 ** (40 - 8 * i)})
        result = night_air.analyze(readings, [], [], LOC, 48)
        self.assertTrue(result["available"])
        self.assertEqual(result["metrics"]["day_half_life_min"], 0.0)
        decay = next(c for c in result["checks"] if c["id"] == "decay")
        self.assertIn("day 0.0 min", decay["detail"])
        self.assertFalse(decay["pass"])  # zero decay is not evidence of slow night clean-up

    def test_zero_ratio_cannot_pass(self):
        """A clean room with 0 indoor PM2.5 must not score a ratio jump."""
        readings, outdoor = [], []
        for day in (DAY - 1, DAY):
            for i in range(24):
                h = day * 86400 + i * 3600
                readings.append({"minute": h, "pm25": 0.0})
                outdoor.append({"hour": h, "pm25": 100.0})
        result = night_air.analyze(readings, outdoor, [], LOC, 48)
        self.assertTrue(result["available"])
        self.assertEqual(result["metrics"]["ratio_early"], 0.0)
        self.assertEqual(result["metrics"]["ratio_late"], 0.0)
        ratio = next(c for c in result["checks"] if c["id"] == "ratio")
        self.assertFalse(ratio["pass"])

    def test_weather_hours_extend_event_range(self):
        """A sunset present only in weather data still drives the cooling check."""
        readings, outdoor, weather = [], [], []
        for day in (DAY - 1, DAY):
            ev = night_air.sun_event(LOC["latitude"], LOC["longitude"], day)
            for i in range(24):
                h = day * 86400 + i * 3600
                weather.append({
                    "hour": h,
                    "temp": 22.0 if h < ev["sunset"] else 11.0,
                    "rh": 60, "pressure": 1010, "wind_speed": 3, "wind_dir": 300,
                })
                if day == DAY:
                    readings.append({"minute": h, "pm25": 50.0})
                    outdoor.append({"hour": h, "pm25": 100.0})
        result = night_air.analyze(readings, outdoor, weather, LOC, 48)
        self.assertTrue(result["available"])
        self.assertIsNotNone(result["metrics"]["outdoor_cooling_c"])
        self.assertGreater(result["metrics"]["outdoor_cooling_c"], 0)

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

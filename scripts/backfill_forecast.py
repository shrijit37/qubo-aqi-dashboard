"""Backtest the shadow forecast against an existing readings database.

Development-only. Predictions use *past readings only*; later readings are used
solely for scoring, never for fitting. Without ``--write`` nothing is stored.
"""

from __future__ import annotations

import argparse
import sqlite3
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import forecast  # noqa: E402
from forecast_store import FORECAST_SCHEMA, ForecastStoreMixin  # noqa: E402


class LoggingStore(ForecastStoreMixin):
    def __init__(self, path: Path) -> None:
        if path == Path(":memory:"):
            raise ValueError("--db :memory: has no readings data; use a file database")
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row

    def prepare_for_writing(self) -> None:
        """Create/migrate forecast tables only for --write runs."""
        self.conn.executescript(FORECAST_SCHEMA)
        self.ensure_forecast_columns()

    def close(self) -> None:
        self.conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="test.sqlite3", help="SQLite readings database")
    parser.add_argument("--hours", type=float, default=168)
    parser.add_argument("--write", action="store_true", help="persist predictions in forecast_log")
    args = parser.parse_args()

    store = LoggingStore(Path(args.db))
    if args.write:
        store.prepare_for_writing()
    try:
        cutoff = int(time.time() - args.hours * 3600)
        rows = [
            {"minute": int(m), "avg_pm25": a, "pm25": p, "target": t}
            for m, p, a, t in store.conn.execute(
                "SELECT minute, pm25, avg_pm25, COALESCE(avg_pm25, pm25) "
                "FROM readings WHERE minute >= ? ORDER BY minute",
                (cutoff,),
            )
        ]
        # Score against the same per-minute series the model was fitted on.
        actual = {row["minute"]: row["target"] for row in rows}
        errors: dict[int, list[float]] = {}
        persistence: list[float] = []
        improvements = hits = 0

        for index in range(forecast.MIN_POINTS, len(rows)):
            minute = rows[index]["minute"]
            result = forecast.predict(rows[max(0, index - 120):index + 1], minute)
            if not result["available"]:
                continue
            if args.write:
                store.log_forecast(result)
            for point in result["points"]:
                value = actual.get(point["minute"])
                if value is None:
                    continue
                errors.setdefault(point["offset"], []).append(abs(point["pm25"] - value))
            a15 = actual.get(minute + 15 * 60)
            last = rows[index]["target"]
            if a15 is not None and last is not None:
                persistence.append(abs(last - a15))
            if result["improvement_min"] and result["target_aqi"]:
                before = forecast.pm25_to_aqi(actual.get(minute))
                if before is None or before <= result["target_aqi"]:
                    continue  # already in the better band: no crossing, no denominator
                improvements += 1
                # Score around the predicted minute, keeping one entry per
                # elapsed minute so a gap cannot look consecutive.
                aqis = [
                    forecast.pm25_to_aqi(actual.get(minute + k * 60))
                    for k in range(result["improvement_min"], result["improvement_min"] + 11)
                ]
                if any(
                    a is not None and b is not None
                    and a <= result["target_aqi"] and b <= result["target_aqi"]
                    for a, b in zip(aqis, aqis[1:])
                ):
                    hits += 1

        if not errors:
            print("No readable forecasts in this window.")
            return
        print(f"Forecast points scored: {sum(len(v) for v in errors.values())}")
        for offset in sorted(errors):
            values = errors[offset]
            print(f"  {offset:>2} min: MAE {statistics.mean(values):5.1f} µg/m³  (n={len(values)})")
        print(f"Persistence 15-min MAE: {statistics.mean(persistence):.1f} µg/m³" if persistence else "")
        if improvements:
            print(f"Band improvements: {hits}/{improvements} actually occurred ({hits / improvements:.0%})")
        print("Predictions written to forecast_log." if args.write else "Dry run — nothing written.")
    finally:
        store.close()


if __name__ == "__main__":
    main()

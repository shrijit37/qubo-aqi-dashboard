#!/usr/bin/env python3
"""Offline day-split evaluation of the room model and policy proposals.

Pure standard library. Reads either the dashboard SQLite database or the CSV
export, builds clean minute transitions (sample_count >= 3, same on/speed,
gaps <= 2 minutes, outdoor PM2.5 available), trains the online mass-balance
model on earlier days only, and evaluates one-step / 15-minute prediction
accuracy on later held-out days.

Important honesty note: the historical data is observational and (so far) was
collected at one fixed manual fan speed. This script reports predictive
accuracy and how often the learned recommendation would differ from the rule
baseline, but it cannot prove causal policy performance or constraint
satisfaction. A learned policy only becomes eligible for shadow/canary after
multi-speed exploration data exists.

Examples:
    python scripts/evaluate_control.py --db test.sqlite3
    python scripts/evaluate_control.py --csv /tmp/prod_export.csv --json
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from control import decide_learned, decide_rule  # noqa: E402
from room_model import OnlineRoomModel  # noqa: E402

SPEEDS = (1, 2, 3)


def finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


def utc_day(minute: int) -> str:
    return datetime.fromtimestamp(int(minute), timezone.utc).date().isoformat()


def _base_row(
    minute: int,
    pm: Any,
    sample_count: Any,
    source: Any,
    is_on: Any,
    fan_speed: Any,
    outdoor: Any,
) -> dict[str, Any] | None:
    pm_value = finite(pm)
    if pm_value is None or pm_value < 0:
        return None
    try:
        speed = int(fan_speed) if fan_speed is not None and not isinstance(fan_speed, bool) else None
        samples = int(sample_count) if sample_count is not None else 1
    except (TypeError, ValueError):
        speed = None
        samples = 0
    return {
        "minute": int(minute),
        "pm": pm_value,
        "sample_count": max(0, samples),
        "source": str(source or ""),
        "is_on": truthy(is_on),
        "fan_speed": speed,
        "outdoor": finite(outdoor) if finite(outdoor) is not None and finite(outdoor) >= 0 else None,
    }


def load_db(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"database not found: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        outdoor: dict[int, float] = {}
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        if "outdoor" in tables:
            for row in conn.execute("SELECT hour, pm25 FROM outdoor"):
                value = finite(row[1])
                if value is not None and value >= 0:
                    outdoor[int(row[0]) // 3600 * 3600] = value
        rows: list[dict[str, Any]] = []
        for row in conn.execute(
            "SELECT minute, avg_pm25, pm25, sample_count, source, is_on, fan_speed "
            "FROM readings ORDER BY minute ASC"
        ):
            minute = int(row["minute"])
            pm = row["avg_pm25"] if finite(row["avg_pm25"]) is not None else row["pm25"]
            parsed = _base_row(
                minute,
                pm,
                row["sample_count"],
                row["source"],
                row["is_on"],
                row["fan_speed"],
                outdoor.get(minute // 3600 * 3600),
            )
            if parsed is not None:
                rows.append(parsed)
        return _dedupe(rows)
    finally:
        conn.close()


def parse_timestamp(value: str) -> int:
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def load_csv(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"CSV not found: {path}")
    rows: list[dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8") as handle:
        for raw in csv.DictReader(handle):
            try:
                minute = parse_timestamp(raw.get("time", ""))
            except (TypeError, ValueError):
                continue
            pm = raw.get("avg_pm25")
            if finite(pm) is None:
                pm = raw.get("indoor_pm25")
            parsed = _base_row(
                minute,
                pm,
                raw.get("sample_count", 1),
                raw.get("source"),
                raw.get("is_on"),
                raw.get("fan_speed"),
                raw.get("outdoor_pm25"),
            )
            if parsed is not None:
                rows.append(parsed)
    return _dedupe(rows)


def _dedupe(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_minute: dict[int, dict[str, Any]] = {}
    for row in rows:
        by_minute[int(row["minute"])] = row
    return [by_minute[minute] for minute in sorted(by_minute)]


def build_transitions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    transitions: list[dict[str, Any]] = []
    for previous, current in zip(rows, rows[1:]):
        gap = int(current["minute"]) - int(previous["minute"])
        if gap not in (60, 120):
            continue
        if not (previous["is_on"] and current["is_on"]):
            continue
        if previous["fan_speed"] not in SPEEDS or previous["fan_speed"] != current["fan_speed"]:
            continue
        if previous["sample_count"] < 3 or current["sample_count"] < 3:
            continue
        outdoor = previous["outdoor"]
        if outdoor is None:
            continue
        transitions.append({
            "prev_minute": int(previous["minute"]),
            "minute": int(current["minute"]),
            "dt_min": gap // 60,
            "pm": float(previous["pm"]),
            "pm_next": float(current["pm"]),
            "outdoor": float(outdoor),
            "speed": int(previous["fan_speed"]),
            "day": utc_day(int(current["minute"])),
        })
    return transitions


def split_by_day(transitions: list[dict[str, Any]]) -> tuple[list[str], list[str], list, list]:
    days = sorted({tr["day"] for tr in transitions})
    if len(days) < 2:
        return days, [], list(transitions), []
    split = max(1, int(len(days) * 0.7))
    if split >= len(days):
        split = len(days) - 1
    train_days = days[:split]
    test_days = days[split:]
    train_set, test_set = set(train_days), set(test_days)
    train = [tr for tr in transitions if tr["day"] in train_set]
    test = [tr for tr in transitions if tr["day"] in test_set]
    return train_days, test_days, train, test


def fit_model(train: list[dict[str, Any]], min_updates: int, min_per_speed: int) -> OnlineRoomModel:
    model = OnlineRoomModel(
        ready_min_updates=min_updates, ready_min_per_speed=min_per_speed
    )
    for tr in train:
        model.update(
            tr["pm"], tr["pm_next"], tr["outdoor"], tr["speed"],
            dt_min=float(tr["dt_min"]), minute=tr["minute"],
        )
    return model


def error_metrics(pairs: list[tuple[float, float, float]]) -> dict[str, Any]:
    """pairs of (predicted, persistence, actual)."""
    if not pairs:
        return {"count": 0, "mae": None, "rmse": None, "persistence_mae": None,
                "persistence_rmse": None, "model_beats_persistence": None}
    model_abs = [abs(pred - actual) for pred, _base, actual in pairs]
    base_abs = [abs(base - actual) for _pred, base, actual in pairs]
    mae = sum(model_abs) / len(model_abs)
    rmse = math.sqrt(sum(err * err for err in model_abs) / len(model_abs))
    base_mae = sum(base_abs) / len(base_abs)
    base_rmse = math.sqrt(sum(err * err for err in base_abs) / len(base_abs))
    return {
        "count": len(pairs),
        "mae": round(mae, 3),
        "rmse": round(rmse, 3),
        "persistence_mae": round(base_mae, 3),
        "persistence_rmse": round(base_rmse, 3),
        "model_beats_persistence": mae < base_mae,
    }


def evaluate_predictions(
    model: OnlineRoomModel,
    transitions: list[dict[str, Any]],
    test: list[dict[str, Any]],
    test_days: list[str],
    horizon: int = 15,
) -> dict[str, Any]:
    one_step: list[tuple[float, float, float]] = []
    for tr in test:
        path = model.predict_path(
            tr["pm"], tr["outdoor"], tr["speed"],
            minutes=tr["dt_min"],
        )
        if path:
            one_step.append((path[-1], tr["pm"], tr["pm_next"]))

    by_prev = {tr["prev_minute"]: tr for tr in transitions}
    test_day_set = set(test_days)
    horizon_pairs: list[tuple[float, float, float]] = []
    for start in test:
        if start["dt_min"] != 1:
            continue
        current = start
        steps = 1
        valid = True
        while steps < horizon:
            following = by_prev.get(current["minute"])
            if (
                following is None
                or following["dt_min"] != 1
                or following["speed"] != start["speed"]
                or following["day"] not in test_day_set
            ):
                valid = False
                break
            current = following
            steps += 1
        if not valid or current["minute"] - start["prev_minute"] != horizon * 60:
            continue
        path = model.predict_path(
            start["pm"], start["outdoor"], start["speed"], minutes=horizon
        )
        if path:
            horizon_pairs.append((path[-1], start["pm"], current["pm_next"]))

    return {
        "one_minute": error_metrics(one_step),
        f"{horizon}_minute": error_metrics(horizon_pairs),
    }


def evaluate_policy(
    model: OnlineRoomModel,
    test: list[dict[str, Any]],
    *,
    target: float,
    hard_cap: float,
) -> dict[str, Any]:
    if not test:
        return {"compared": 0, "reason": "no_held_out_transitions"}
    if not model.ready():
        return {"compared": 0, "reason": "model_not_ready"}
    rule_hist: Counter[int] = Counter()
    learned_hist: Counter[int] = Counter()
    within_one = 0
    compared = 0
    actual_exceed = 0
    for tr in test:
        rule = decide_rule(
            tr["pm"], tr["speed"], target, 3, hard_cap_pm25=hard_cap
        )
        learned = decide_learned(
            model, tr["pm"], tr["outdoor"], target, 3,
            horizon_minutes=30, margin=3.0, hard_cap_pm25=hard_cap,
        )
        rule_speed = rule.get("speed")
        learned_speed = learned.get("speed")
        if isinstance(rule_speed, int):
            rule_hist[rule_speed] += 1
        if isinstance(learned_speed, int):
            learned_hist[learned_speed] += 1
        if isinstance(rule_speed, int) and isinstance(learned_speed, int):
            compared += 1
            if abs(rule_speed - learned_speed) <= 1:
                within_one += 1
        if tr["pm_next"] > target:
            actual_exceed += 1

    def mean_speed(hist: Counter[int]) -> float | None:
        total = sum(hist.values())
        if total == 0:
            return None
        return round(sum(speed * count for speed, count in hist.items()) / total, 3)

    return {
        "compared": compared,
        "within_one_speed": within_one,
        "within_one_speed_rate": round(within_one / compared, 3) if compared else None,
        "rule_mean_speed": mean_speed(rule_hist),
        "learned_mean_speed": mean_speed(learned_hist),
        "rule_speed_counts": {str(speed): rule_hist.get(speed, 0) for speed in SPEEDS},
        "learned_speed_counts": {str(speed): learned_hist.get(speed, 0) for speed in SPEEDS},
        "held_out_actual_exceed_target_rate": (
            round(actual_exceed / len(test), 3) if test else None
        ),
    }


def evaluate(
    rows: list[dict[str, Any]],
    *,
    target: float = 40.0,
    hard_cap: float = 55.0,
    min_train_updates: int = 60,
    min_train_per_speed: int = 15,
    horizon: int = 15,
) -> dict[str, Any]:
    transitions = build_transitions(rows)
    train_days, test_days, train, test = split_by_day(transitions)
    all_speeds = sorted({row["fan_speed"] for row in rows if row["fan_speed"] in SPEEDS})
    valid_speed_counts = Counter(tr["speed"] for tr in transitions)
    train_speed_counts = Counter(tr["speed"] for tr in train)

    report: dict[str, Any] = {
        "rows": len(rows),
        "date_start": utc_day(rows[0]["minute"]) if rows else None,
        "date_end": utc_day(rows[-1]["minute"]) if rows else None,
        "rows_sample_count_ge_3": sum(1 for row in rows if row["sample_count"] >= 3),
        "sources": dict(Counter(row["source"] for row in rows)),
        "recorded_speeds": {str(speed): sum(
            1 for row in rows if row["fan_speed"] == speed
        ) for speed in SPEEDS},
        "valid_transitions": len(transitions),
        "valid_speed_counts": {str(speed): valid_speed_counts.get(speed, 0) for speed in SPEEDS},
        "train_days": train_days,
        "test_days": test_days,
        "train_transitions": len(train),
        "test_transitions": len(test),
        "train_speed_counts": {str(speed): train_speed_counts.get(speed, 0) for speed in SPEEDS},
        "model": None,
        "predictions": None,
        "policy_comparison": None,
        "warnings": [],
        "verdict": "insufficient_data",
        "reasons": [],
    }

    if not rows:
        report["reasons"].append("no_readings")
        return report
    if len(all_speeds) < 2:
        report["warnings"].append(
            "observational_single_action: valid transitions cover speeds "
            f"{all_speeds or ['none']}; counterfactual policy performance cannot be inferred"
        )
    missing_speeds = [speed for speed in SPEEDS if valid_speed_counts.get(speed, 0) == 0]
    if missing_speeds:
        report["reasons"].append(f"missing_valid_transition_speeds:{missing_speeds}")
    if len(train_days) < 1 or len(test_days) < 1:
        report["reasons"].append("fewer_than_two_days_with_valid_transitions")
        report["warnings"].append(
            "day_split_requires_valid_transitions_on_at_least_two_dates"
        )
        return report

    model = fit_model(train, min_train_updates, min_train_per_speed)
    report["model"] = model.params()
    report["predictions"] = evaluate_predictions(
        model, transitions, test, test_days, horizon=horizon
    )
    report["policy_comparison"] = evaluate_policy(
        model, test, target=target, hard_cap=hard_cap
    )

    if not model.ready():
        report["reasons"].append(
            "model_not_ready: needs "
            f">={min_train_updates} train updates and >={min_train_per_speed} per speed, "
            f"got {model.n_updates} total / {dict(zip(SPEEDS, model.n_by_speed))}"
        )
    if report["reasons"]:
        report["verdict"] = "insufficient_data"
    else:
        report["verdict"] = "evaluated_observational"
        report["warnings"].append(
            "policy_comparison_is_observational: constraint satisfaction under a "
            "counterfactual learned policy requires multi-speed exploration data"
        )
    return report


def format_text(report: dict[str, Any]) -> str:
    lines = [
        "Control model evaluation (day-split, pure stdlib)",
        f"Rows: {report['rows']} ({report['date_start']} .. {report['date_end']}), "
        f"sample_count>=3: {report['rows_sample_count_ge_3']}",
        f"Sources: {report['sources']}",
        f"Recorded speeds: {report['recorded_speeds']}",
        f"Valid transitions: {report['valid_transitions']} "
        f"by speed {report['valid_speed_counts']}",
        f"Train days: {report['train_days']} ({report['train_transitions']} transitions, "
        f"speeds {report['train_speed_counts']})",
        f"Held-out days: {report['test_days']} ({report['test_transitions']} transitions)",
    ]
    model = report.get("model")
    if model:
        lines.extend([
            f"Model {model['version']} ready={model['ready']}: "
            f"updates={model['n_updates']} per_speed={model['n_by_speed']}",
            f"  a={model['a']} k={model['k']} source={model['source']} "
            f"residual_ewma={model['residual_ewma']}",
        ])
    predictions = report.get("predictions")
    if predictions:
        for label in predictions:
            metrics = predictions[label]
            if metrics["count"]:
                lines.append(
                    f"Prediction {label}: n={metrics['count']} "
                    f"MAE={metrics['mae']} (persistence {metrics['persistence_mae']}), "
                    f"RMSE={metrics['rmse']} (persistence {metrics['persistence_rmse']})"
                )
            else:
                lines.append(f"Prediction {label}: no complete windows")
    policy = report.get("policy_comparison") or {}
    if policy.get("compared"):
        lines.append(
            "Policy replay (observational): "
            f"compared={policy['compared']} "
            f"within_one_speed={policy['within_one_speed_rate']} "
            f"mean speed rule={policy['rule_mean_speed']} learned={policy['learned_mean_speed']} "
            f"rule counts={policy['rule_speed_counts']} "
            f"learned counts={policy['learned_speed_counts']}"
        )
    elif policy:
        lines.append(f"Policy replay: skipped ({policy.get('reason')})")
    for warning in report["warnings"]:
        lines.append(f"WARNING: {warning}")
    for reason in report["reasons"]:
        lines.append(f"INSUFFICIENT: {reason}")
    lines.append(f"Verdict: {report['verdict']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--db", type=Path, help="SQLite database path")
    source.add_argument("--csv", type=Path, help="CSV export path")
    parser.add_argument("--target", type=float, default=40.0)
    parser.add_argument("--hard-cap", type=float, default=55.0)
    parser.add_argument("--min-train-updates", type=int, default=60)
    parser.add_argument("--min-train-per-speed", type=int, default=15)
    parser.add_argument("--horizon", type=int, default=15)
    parser.add_argument("--json", action="store_true", help="Print JSON report")
    args = parser.parse_args(argv)

    try:
        rows = load_db(args.db) if args.db else load_csv(args.csv)
    except (OSError, sqlite3.Error, json.JSONDecodeError) as exc:
        print(f"error loading data: {exc}", file=sys.stderr)
        return 2
    report = evaluate(
        rows,
        target=args.target,
        hard_cap=args.hard_cap,
        min_train_updates=args.min_train_updates,
        min_train_per_speed=args.min_train_per_speed,
        horizon=args.horizon,
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(format_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

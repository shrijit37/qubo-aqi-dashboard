import importlib.util
import tempfile
import unittest
from pathlib import Path


def load_evaluation_module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_control.py"
    spec = importlib.util.spec_from_file_location("evaluate_control", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


evaluation = load_evaluation_module()


def synthetic_rows():
    rows = []
    base_day = 1_800_028_800  # aligned to UTC midnight
    true_k = {1: 0.02, 2: 0.06, 3: 0.11}
    for day in range(5):
        day_start = base_day + day * 86400
        c = 60.0
        for speed in (1, 2, 3):
            block_start = day_start + speed * 7200
            for step in range(12):
                minute = block_start + step * 60
                rows.append({
                    "minute": minute,
                    "pm": c,
                    "sample_count": 3,
                    "source": "test",
                    "is_on": True,
                    "fan_speed": speed,
                    "outdoor": 80.0,
                })
                c = max(0.0, c + 0.04 * (80.0 - c) - true_k[speed] * c + 0.4)
    return rows


class EvaluateControlTests(unittest.TestCase):
    def test_empty_data_is_insufficient(self):
        report = evaluation.evaluate([])
        self.assertEqual(report["verdict"], "insufficient_data")
        self.assertIn("no_readings", report["reasons"])

    def test_single_speed_data_is_reported_insufficient(self):
        rows = []
        base = 1_800_028_800
        for step in range(240):
            rows.append({
                "minute": base + step * 60,
                "pm": 50.0 + step * 0.01,
                "sample_count": 3,
                "source": "test",
                "is_on": True,
                "fan_speed": 3,
                "outdoor": 70.0,
            })
        report = evaluation.evaluate(rows)
        self.assertEqual(report["verdict"], "insufficient_data")
        self.assertTrue(any("missing_valid_transition_speeds" in r for r in report["reasons"]))
        self.assertTrue(any("observational_single_action" in w for w in report["warnings"]))

    def test_day_split_trains_and_evaluates_ready_model(self):
        rows = synthetic_rows()
        report = evaluation.evaluate(
            rows, min_train_updates=60, min_train_per_speed=15, horizon=5
        )
        self.assertEqual(report["verdict"], "evaluated_observational")
        self.assertEqual(len(report["train_days"]), 3)
        self.assertEqual(len(report["test_days"]), 2)
        self.assertTrue(report["model"]["ready"])
        self.assertGreater(report["predictions"]["one_minute"]["count"], 0)
        self.assertGreater(report["policy_comparison"]["compared"], 0)
        self.assertIn("within_one_speed_rate", report["policy_comparison"])
        self.assertTrue(
            any("policy_comparison_is_observational" in w for w in report["warnings"])
        )
        text = evaluation.format_text(report)
        self.assertIn("Verdict: evaluated_observational", text)

    def test_csv_loader_parses_export_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "export.csv"
            path.write_text(
                "time,indoor_pm25,outdoor_pm25,avg_pm25,sample_count,source,is_on,fan_speed\n"
                "2026-12-02T04:39:00+00:00,210.0,175.1,211.5,2,mqtt,1,3\n"
                "2026-12-02T04:40:00+00:00,214.0,175.1,211.23,21,mqtt,1,3\n"
                "bad-time,1,2,3,4,rest,0,1\n",
                encoding="utf-8",
            )
            rows = evaluation.load_csv(path)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["sample_count"], 2)
        self.assertAlmostEqual(rows[1]["pm"], 211.23)
        self.assertEqual(rows[0]["outdoor"], 175.1)

    def test_horizon_error_metrics(self):
        metrics = evaluation.error_metrics([(10.0, 12.0, 11.0), (13.0, 12.0, 14.0)])
        self.assertEqual(metrics["count"], 2)
        self.assertAlmostEqual(metrics["mae"], 1.0)
        self.assertAlmostEqual(metrics["persistence_mae"], 1.5)
        self.assertTrue(metrics["model_beats_persistence"])
        empty = evaluation.error_metrics([])
        self.assertEqual(empty["count"], 0)
        self.assertIsNone(empty["mae"])


if __name__ == "__main__":
    unittest.main()

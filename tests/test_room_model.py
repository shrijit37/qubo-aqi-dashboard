import math
import random
import unittest

from control import decide_learned
from room_model import OnlineRoomModel, MODEL_VERSION


def clamp(value, low, high):
    return max(low, min(high, value))


def synthetic_model(steps_per_speed=80, seed=7):
    rng = random.Random(seed)
    true_a = 0.04
    true_k = {1: 0.02, 2: 0.06, 3: 0.11}
    true_s = 0.4
    model = OnlineRoomModel(forgetting=0.9995, ready_min_updates=60, ready_min_per_speed=15)
    c = 60.0
    outdoor = 80.0
    minute = 0
    for step in range(steps_per_speed * 3):
        speed = (step // steps_per_speed) + 1
        if step % 17 == 0:
            outdoor = rng.uniform(15.0, 110.0)
        c_next = c + true_a * (outdoor - c) - true_k[speed] * c + true_s
        c_next = clamp(c_next, 0.0, 300.0)
        assert model.update(c, c_next, outdoor, speed, minute=minute)
        minute += 60
        c = c_next
    return model


class OnlineRoomModelTests(unittest.TestCase):
    def test_has_expected_defaults(self):
        model = OnlineRoomModel()
        params = model.params()
        self.assertEqual(params["version"], MODEL_VERSION)
        self.assertFalse(params["ready"])
        self.assertEqual(params["n_updates"], 0)
        self.assertEqual(params["n_by_speed"], {"1": 0, "2": 0, "3": 0})

    def test_rls_recovers_known_mass_balance_parameters(self):
        model = synthetic_model()
        params = model.params()
        self.assertTrue(params["ready"])
        self.assertGreaterEqual(params["n_updates"], 240)
        self.assertEqual(params["n_by_speed"], {"1": 80, "2": 80, "3": 80})
        self.assertAlmostEqual(params["a"], 0.04, delta=0.015)
        self.assertAlmostEqual(params["k"]["1"], 0.02, delta=0.015)
        self.assertAlmostEqual(params["k"]["2"], 0.06, delta=0.015)
        self.assertAlmostEqual(params["k"]["3"], 0.11, delta=0.015)
        self.assertAlmostEqual(params["source"], 0.4, delta=0.4)
        self.assertLess(params["k"]["1"], params["k"]["2"])
        self.assertLess(params["k"]["2"], params["k"]["3"])

    def test_learning_gates_invalid_transitions(self):
        model = OnlineRoomModel()
        self.assertFalse(model.update(50, 45, 60, 0))
        self.assertFalse(model.update(50, 45, 60, 4))
        self.assertFalse(model.update(50, 45, 60, 1, dt_min=0.5))
        self.assertFalse(model.update(50, 45, 60, 1, dt_min=3.0))
        self.assertFalse(model.update(-1, 45, 60, 1))
        self.assertFalse(model.update(50, None, 60, 1))
        self.assertFalse(model.update(50, 45, -5, 1))
        self.assertTrue(model.update(50, 45, 60, 1, minute=100))
        # Same or older minute is rejected so a restart/replay cannot double fit.
        self.assertFalse(model.update(45, 40, 60, 1, minute=100))
        self.assertFalse(model.update(45, 40, 60, 1, minute=90))
        self.assertEqual(model.n_updates, 1)
        self.assertEqual(model.n_by_speed, [1, 0, 0])

    def test_projection_enforces_rate_and_source_bounds_and_monotonic_k(self):
        model = OnlineRoomModel()
        model.theta = [0.5, 0.5, 0.1, 0.2, 500.0]
        model.n_by_speed = [10, 10, 10]
        a, k, s = model.projected_theta()
        self.assertEqual(a, 0.25)
        self.assertEqual(s, 15.0)
        self.assertLessEqual(k[0], k[1])
        self.assertLessEqual(k[1], k[2])
        self.assertTrue(all(0.0 <= value <= 0.60 for value in k))

        model.theta = [-1.0, -0.5, -0.2, -0.1, -20.0]
        a, k, s = model.projected_theta()
        self.assertEqual((a, k, s), (0.0, [0.0, 0.0, 0.0], -2.0))

    def test_persistence_roundtrip_and_version_guard(self):
        model = synthetic_model(steps_per_speed=25)
        data = model.to_dict()
        restored = OnlineRoomModel.from_dict(data, ready_min_updates=10, ready_min_per_speed=5)
        restored_data = restored.to_dict()
        for key in ("version", "forgetting", "theta", "P", "n_updates", "n_by_speed",
                    "residual_ewma", "last_update_minute"):
            self.assertEqual(restored_data[key], data[key])
        self.assertEqual(restored.ready_min_updates, 10)
        self.assertEqual(restored.ready_min_per_speed, 5)
        self.assertTrue(restored.ready())
        self.assertEqual(restored.theta, model.theta)
        self.assertEqual(restored.P, model.P)

        fresh = OnlineRoomModel.from_dict({**data, "version": "unknown"})
        self.assertEqual(fresh.n_updates, 0)
        fresh = OnlineRoomModel.from_dict({"version": MODEL_VERSION, "theta": [1, 2], "P": []})
        self.assertEqual(fresh.n_updates, 0)
        fresh = OnlineRoomModel.from_dict(
            {**data, "theta": [float("nan")] * 5}
        )
        self.assertEqual(fresh.n_updates, 0)

    def test_ready_requires_every_speed_and_minimum_updates(self):
        model = OnlineRoomModel(ready_min_updates=6, ready_min_per_speed=2)
        for _ in range(6):
            self.assertTrue(model.update(50, 45, 60, 1))
        self.assertFalse(model.ready())
        for _ in range(2):
            self.assertTrue(model.update(50, 40, 60, 2))
        self.assertFalse(model.ready())
        for _ in range(2):
            self.assertTrue(model.update(50, 30, 60, 3))
        self.assertTrue(model.ready())

    def test_predictions_are_finite_pessimistic_and_not_ready_blocks_learned(self):
        model = synthetic_model()
        path = model.predict_path(60, 80, 1, minutes=30)
        self.assertEqual(len(path), 30)
        self.assertTrue(all(0.0 <= value <= 500.0 for value in path))
        point = model.predictions(60, 80, horizon_minutes=30)
        worst = model.worst_case(60, 80, 1, horizon_minutes=30, z=1.0)
        self.assertIsNotNone(worst)
        self.assertGreaterEqual(worst, point[1]["point_30m"] - 0.01)
        self.assertGreaterEqual(point[3]["point_30m"], 0.0)

        untrained = OnlineRoomModel()
        decision = decide_learned(untrained, 20, 15, 40, 3)
        self.assertEqual(decision["speed"], None)
        self.assertEqual(decision["reason"], "model_not_ready")
        # Hard cap still applies even before the model is ready.
        capped = decide_learned(untrained, 60, 15, 40, 2)
        self.assertEqual(capped["speed"], 3)
        self.assertEqual(capped["reason"], "hard_cap")
        # Learned policy never exceeds the configured max speed unless the
        # hard cap forces speed 3.
        learned = decide_learned(model, 50, 200, 20, 2)
        self.assertIn(learned["speed"], (1, 2))
        self.assertLessEqual(learned["speed"], 2)
        self.assertEqual(learned["reason"], "no_speed_meets_target")

    def test_predict_path_handles_bad_inputs(self):
        model = synthetic_model(steps_per_speed=5)
        self.assertEqual(model.predict_path(50, 50, 0), [])
        self.assertEqual(model.predict_path(float("nan"), 50, 1), [])
        self.assertEqual(model.predict_path(50, None, 1), [])
        self.assertIsNone(model.worst_case(float("inf"), 50, 1))
        self.assertTrue(all(math.isfinite(v) for v in model.predict_path(500, 500, 1, minutes=60)))


if __name__ == "__main__":
    unittest.main()

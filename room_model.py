"""Online single-room PM2.5 mass-balance model.

Pure standard library so it runs inside the dashboard container. The model is

    C_{t+1} = C_t + a * (C_out,t - C_t) - k_v * C_t + s

where ``a`` is the outdoor-air ingress fraction per minute, ``k_v`` is the
filtration decay rate at fan speed ``v`` (1..3), and ``s`` is an indoor source
term (µg/m³ per minute). Parameters are learned online with recursive least
squares (RLS) with a slow forgetting factor and weak zero-mean priors. The
model never sees rows flagged invalid by the caller (sample_count < 3, gaps
over 2 minutes, off/unclean states).

Predictions used by the controller are *pessimistic*: outdoor ingress is
inflated, filtration decay is reduced, and the source term is raised by their
parameter uncertainty. An unobserved speed therefore looks unattractive rather
than falsely clean, and the policy falls back to the rule baseline until the
model has seen enough valid transitions at every speed.
"""

from __future__ import annotations

import math
from typing import Any

MODEL_VERSION = "room-rls-v1"
SPEEDS = (1, 2, 3)
N_FEATURES = 5  # [a, k1, k2, k3, s]

# Physical bounds applied only for prediction/persistence (the RLS state keeps
# its unconstrained estimate so constraints do not bias the next innovation).
A_MAX = 0.25
K_MAX = 0.60
SOURCE_MIN = -2.0
SOURCE_MAX = 15.0

# Initial covariance: fairly broad so a handful of blocks can identify rates,
# but finite so unobserved coefficients cannot run away.
PRIOR_VARIANCE = (0.01, 0.02, 0.02, 0.02, 4.0)
MAX_COV_DIAG = (0.25, 0.25, 0.25, 0.25, 25.0)
DEFAULT_FORGETTING = 0.9995


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _isotonic_increasing(values: list[float], weights: list[float]) -> list[float]:
    """Pool adjacent violators so k1 <= k2 <= k3 without inventing new levels."""
    blocks: list[list[float]] = []  # [weighted_sum, weight, count]
    for value, weight in zip(values, weights):
        weight = max(weight, 1e-9)
        blocks.append([value * weight, weight, 1])
        while len(blocks) > 1:
            left, right = blocks[-2], blocks[-1]
            if left[0] / left[1] <= right[0] / right[1]:
                break
            blocks[-2:] = [[left[0] + right[0], left[1] + right[1], left[2] + right[2]]]
    out: list[float] = []
    for total, weight, count in blocks:
        out.extend([total / weight] * int(count))
    return out


class OnlineRoomModel:
    """Recursive-least-squares room dynamics learner."""

    def __init__(
        self,
        *,
        forgetting: float = DEFAULT_FORGETTING,
        ready_min_updates: int = 60,
        ready_min_per_speed: int = 15,
    ) -> None:
        self.forgetting = _clamp(float(forgetting), 0.9, 1.0)
        self.ready_min_updates = int(ready_min_updates)
        self.ready_min_per_speed = int(ready_min_per_speed)
        self.theta: list[float] = [0.0] * N_FEATURES
        self.P: list[list[float]] = [
            [PRIOR_VARIANCE[i] if i == j else 0.0 for j in range(N_FEATURES)]
            for i in range(N_FEATURES)
        ]
        self.n_updates = 0
        self.n_by_speed: list[int] = [0, 0, 0]
        self.residual_ewma: float | None = None
        self.last_update_minute: int | None = None

    # -- learning ----------------------------------------------------------- #

    @staticmethod
    def feature_vector(pm: float, outdoor: float, speed: int, dt_min: float = 1.0) -> list[float]:
        x = [0.0] * N_FEATURES
        x[0] = dt_min * (outdoor - pm)
        x[speed] = -dt_min * pm  # indices 1..3 are k1..k3
        x[4] = dt_min
        return x

    def update(
        self,
        pm: float,
        pm_next: float,
        outdoor: float,
        speed: int,
        *,
        dt_min: float = 1.0,
        minute: int | None = None,
    ) -> bool:
        """Learn from one valid minute transition. Returns True if applied."""
        if speed not in SPEEDS:
            return False
        dt = _finite(dt_min)
        if dt is None or dt < 1.0 or dt > 2.0:
            return False
        c = _finite(pm)
        c_next = _finite(pm_next)
        c_out = _finite(outdoor)
        if c is None or c_next is None or c_out is None:
            return False
        if c < 0 or c_next < 0 or c_out < 0 or c > 1000 or c_next > 1000 or c_out > 1000:
            return False
        if minute is not None:
            minute = int(minute)
            if self.last_update_minute is not None and minute <= self.last_update_minute:
                return False

        x = self.feature_vector(c, c_out, speed, dt)
        y = c_next - c
        theta = self.theta
        P = self.P
        Px = [sum(P[i][j] * x[j] for j in range(N_FEATURES)) for i in range(N_FEATURES)]
        xPx = sum(x[i] * Px[i] for i in range(N_FEATURES))
        denom = self.forgetting + xPx
        if denom <= 0 or not math.isfinite(denom):
            return False
        gain = [Px[i] / denom for i in range(N_FEATURES)]
        prediction = sum(x[i] * theta[i] for i in range(N_FEATURES))
        error = y - prediction
        if not math.isfinite(error):
            return False
        new_theta = [theta[i] + gain[i] * error for i in range(N_FEATURES)]
        new_P = [
            [
                (P[i][j] - gain[i] * Px[j]) / self.forgetting
                for j in range(N_FEATURES)
            ]
            for i in range(N_FEATURES)
        ]
        # Symmetrise and cap diagonal variance to tame numerical drift/fogetting
        # on speeds that have not been observed recently.
        for i in range(N_FEATURES):
            for j in range(i + 1, N_FEATURES):
                average = 0.5 * (new_P[i][j] + new_P[j][i])
                new_P[i][j] = new_P[j][i] = average
            if not math.isfinite(new_P[i][i]) or new_P[i][i] <= 0:
                new_P[i][i] = PRIOR_VARIANCE[i]
        for i in range(N_FEATURES):
            cap = MAX_COV_DIAG[i]
            if new_P[i][i] > cap:
                scale = math.sqrt(cap / new_P[i][i])
                # Congruence scaling of row/column i preserves positive
                # semi-definiteness (unlike clipping one diagonal entry).
                for j in range(N_FEATURES):
                    new_P[i][j] *= scale
                    new_P[j][i] *= scale
                new_P[i][i] = cap
        if not all(math.isfinite(v) for v in new_theta):
            return False

        self.theta = new_theta
        self.P = new_P
        self.n_updates += 1
        self.n_by_speed[speed - 1] += 1
        previous = self.residual_ewma
        self.residual_ewma = abs(error) if previous is None else (0.95 * previous + 0.05 * abs(error))
        if minute is not None:
            self.last_update_minute = minute
        return True

    # -- interpretation ----------------------------------------------------- #

    def projected_theta(self) -> tuple[float, list[float], float]:
        """Return (a, [k1,k2,k3], s) projected onto physical constraints."""
        a = _clamp(self.theta[0], 0.0, A_MAX)
        k_raw = [self.theta[i] for i in SPEEDS]
        k = [_clamp(value, 0.0, K_MAX) for value in k_raw]
        weights = [float(n + 1) for n in self.n_by_speed]
        k = [_clamp(v, 0.0, K_MAX) for v in _isotonic_increasing(k, weights)]
        s = _clamp(self.theta[4], SOURCE_MIN, SOURCE_MAX)
        return a, k, s

    def ready(self) -> bool:
        return (
            self.n_updates >= self.ready_min_updates
            and all(count >= self.ready_min_per_speed for count in self.n_by_speed)
        )

    def parameter_sigmas(self) -> tuple[float, list[float], float]:
        scale = max(1.0, self.residual_ewma or 0.0)
        diag = [math.sqrt(max(self.P[i][i], 0.0)) * scale for i in range(N_FEATURES)]
        return diag[0], [diag[1], diag[2], diag[3]], diag[4]

    def params(self) -> dict[str, Any]:
        a, k, s = self.projected_theta()
        sigma_a, sigma_k, sigma_s = self.parameter_sigmas()
        return {
            "version": MODEL_VERSION,
            "ready": self.ready(),
            "n_updates": self.n_updates,
            "n_by_speed": {"1": self.n_by_speed[0], "2": self.n_by_speed[1], "3": self.n_by_speed[2]},
            "a": round(a, 5),
            "k": {"1": round(k[0], 5), "2": round(k[1], 5), "3": round(k[2], 5)},
            "source": round(s, 5),
            "residual_ewma": round(self.residual_ewma, 3) if self.residual_ewma is not None else None,
            "sigma": {
                "a": round(sigma_a, 5),
                "k": {"1": round(sigma_k[0], 5), "2": round(sigma_k[1], 5), "3": round(sigma_k[2], 5)},
                "source": round(sigma_s, 5),
            },
            "last_update_minute": self.last_update_minute,
        }

    # -- prediction --------------------------------------------------------- #

    def predict_path(
        self,
        pm: float,
        outdoor: float,
        speed: int,
        *,
        minutes: int = 30,
        z: float = 0.0,
        pessimistic: bool = False,
    ) -> list[float]:
        """Simulate PM2.5 for ``minutes`` minutes at a fixed speed.

        With ``pessimistic=True`` (and ``z > 0``) ingress and source are raised
        and filtration decay is lowered by ``z`` parameter standard deviations.
        """
        if speed not in SPEEDS:
            return []
        c0 = _finite(pm)
        c_out = _finite(outdoor)
        if c0 is None or c_out is None:
            return []
        minutes = max(1, int(minutes))
        a, k_values, s = self.projected_theta()
        k = k_values[speed - 1]
        if pessimistic or z > 0:
            sigma_a, sigma_k, sigma_s = self.parameter_sigmas()
            if pessimistic:
                a = _clamp(a + z * sigma_a, 0.0, A_MAX + 0.25)
                k = _clamp(k - z * sigma_k[speed - 1], 0.0, K_MAX)
                s = _clamp(s + z * sigma_s, SOURCE_MIN, 50.0)
            else:
                a = _clamp(a + z * sigma_a, 0.0, A_MAX + 0.25)
                k = _clamp(k - z * sigma_k[speed - 1], 0.0, K_MAX)
                s = _clamp(s + z * sigma_s, SOURCE_MIN, 50.0)
        # Keep the update non-explosive even at the pessimistic bounds.
        total_rate = a + k
        if total_rate > 0.95:
            scale = 0.95 / total_rate
            a *= scale
            k *= scale
        path: list[float] = []
        c = max(0.0, c0)
        for _ in range(minutes):
            c = c + a * (max(0.0, c_out) - c) - k * c + s
            c = _clamp(c, 0.0, 500.0)
            path.append(c)
        return path

    def worst_case(
        self,
        pm: float,
        outdoor: float,
        speed: int,
        *,
        horizon_minutes: int = 30,
        z: float = 1.0,
    ) -> float | None:
        """Pessimistic concentration over the second half of the horizon.

        The first half is ignored so a high starting value does not make every
        speed fail the target; the controller cares whether the chosen speed
        brings air under target within 15–30 minutes.
        """
        path = self.predict_path(
            pm, outdoor, speed, minutes=horizon_minutes, z=z, pessimistic=True
        )
        if not path:
            return None
        start = max(0, len(path) // 2)
        return max(path[start:])

    def predictions(
        self,
        pm: float,
        outdoor: float,
        *,
        horizon_minutes: int = 30,
        z: float = 1.0,
    ) -> dict[int, dict[str, float]]:
        out: dict[int, dict[str, float]] = {}
        for speed in SPEEDS:
            point = self.predict_path(pm, outdoor, speed, minutes=horizon_minutes)
            worst = self.worst_case(pm, outdoor, speed, horizon_minutes=horizon_minutes, z=z)
            if point and worst is not None:
                out[speed] = {
                    "point_30m": round(point[-1], 2),
                    "worst_15_30m": round(worst, 2),
                }
        return out

    # -- persistence -------------------------------------------------------- #

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": MODEL_VERSION,
            "forgetting": self.forgetting,
            "ready_min_updates": self.ready_min_updates,
            "ready_min_per_speed": self.ready_min_per_speed,
            "theta": list(self.theta),
            "P": [list(row) for row in self.P],
            "n_updates": self.n_updates,
            "n_by_speed": list(self.n_by_speed),
            "residual_ewma": self.residual_ewma,
            "last_update_minute": self.last_update_minute,
        }

    @classmethod
    def from_dict(cls, data: Any, **overrides: Any) -> "OnlineRoomModel":
        model = cls(**overrides)
        if not isinstance(data, dict):
            return model
        if data.get("version") != MODEL_VERSION:
            return model
        try:
            theta = [float(v) for v in data["theta"]]
            P = [[float(v) for v in row] for row in data["P"]]
            if len(theta) != N_FEATURES or len(P) != N_FEATURES:
                return model
            if any(len(row) != N_FEATURES for row in P):
                return model
            if not all(math.isfinite(v) for v in theta):
                return model
            if not all(math.isfinite(v) for row in P for v in row):
                return model
            forgetting = float(data.get("forgetting", model.forgetting))
            if not 0.9 <= forgetting <= 1.0:
                return model
        except (KeyError, TypeError, ValueError):
            return model
        model.theta = theta
        model.P = P
        model.forgetting = forgetting
        try:
            model.n_updates = max(0, int(data.get("n_updates", 0)))
            counts = [max(0, int(v)) for v in data.get("n_by_speed", [0, 0, 0])]
            if len(counts) != 3:
                counts = [0, 0, 0]
            model.n_by_speed = counts
            ewma = data.get("residual_ewma")
            model.residual_ewma = None if ewma is None else max(0.0, float(ewma))
            minute = data.get("last_update_minute")
            model.last_update_minute = None if minute is None else int(minute)
        except (TypeError, ValueError):
            return cls(**overrides)
        return model

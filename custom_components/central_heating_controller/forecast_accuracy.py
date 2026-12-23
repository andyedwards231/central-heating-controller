"""Persistable scoring of the house model against what really happened."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite, sqrt

from .forecasting import ThermalForecaster

_HORIZONS = {"1h": timedelta(hours=1), "6h": timedelta(hours=6), "24h": timedelta(hours=24)}
_LONGEST_GAP = timedelta(minutes=30)
_MIN_WINDOWS = 24
_SCORES_PER_HORIZON = 168


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _utc(value: object) -> datetime | None:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    try:
        if value.utcoffset() is None:
            return None
        return value.astimezone(timezone.utc)
    except Exception:
        return None


@dataclass
class _Simulation:
    """A pretend house, started from the real one and left to run."""

    started: datetime
    temperature: float
    response: float


class ForecastAccuracyTracker:
    """Score how well the learned model predicts the real house.

    Every hour a simulation starts from the real room temperature. It then runs
    beside the house, following the thermostat setting and outdoor temperature
    that were really in force, and is compared with the room after 1, 6 and 24
    hours. Someone going out, a boost or a hand-turned dial changes both alike,
    so only errors in what was learned about the house are counted.

    ``to_dict`` and ``from_dict`` expose a versioned JSON-compatible snapshot
    for the integration's persistent storage.
    """

    def __init__(self) -> None:
        self._simulations: list[_Simulation] = []
        # Signed errors (actual minus predicted) with their observation time.
        self._scores: dict[str, deque[tuple[datetime, float]]] = {
            key: deque(maxlen=_SCORES_PER_HORIZON) for key in _HORIZONS
        }
        self._last_start_hour: int | None = None
        self._at: datetime | None = None

    @property
    def pending_count(self) -> int:
        """Number of simulations currently running."""
        return len(self._simulations)

    @property
    def sample_count(self) -> int:
        return sum(len(samples) for samples in self._scores.values())

    def simulated_since(self, started: datetime) -> float | None:
        """Temperature now in the simulation begun within an hour of a time."""
        for simulation in self._simulations:
            if timedelta(0) <= simulation.started - started < timedelta(hours=1):
                return simulation.temperature
        return None

    def observe(
        self, now: datetime, indoor_c: float | None, outdoor_c: float | None,
        target_c: float | None, model: ThermalForecaster,
    ) -> bool:
        """Move every simulation up to now and score the ones that are due."""
        current = _utc(now)
        indoor, outdoor, target = _finite(indoor_c), _finite(outdoor_c), _finite(target_c)
        if current is None or indoor is None or outdoor is None:
            return False
        if self._at is not None and current <= self._at:
            return False
        previous, self._at = self._at, current
        changed = False
        if previous is None or current - previous > _LONGEST_GAP:
            changed = bool(self._simulations)
            self._simulations = []
        else:
            minutes = int(current.timestamp() // 60) - int(previous.timestamp() // 60)
            for simulation in self._simulations:
                simulation.temperature, simulation.response = model.advance(
                    simulation.temperature, simulation.response, target, outdoor, minutes
                )
                for name, horizon in _HORIZONS.items():
                    if previous < simulation.started + horizon <= current:
                        self._scores[name].append((current, indoor - simulation.temperature))
                        changed = True
            self._simulations = [
                item for item in self._simulations if current - item.started < _HORIZONS["24h"]
            ]
        hour = int(current.timestamp() // 3600)
        if (model.identified and model.sample_count >= _MIN_WINDOWS
                and (self._last_start_hour is None or hour > self._last_start_hour)):
            self._last_start_hour = hour
            self._simulations.append(_Simulation(current, indoor, model.current_response))
            changed = True
        return changed

    def metrics(self) -> dict[str, dict[str, float | int | None]]:
        """Return rolling MAE, signed bias, RMSE and sample count per horizon."""
        result: dict[str, dict[str, float | int | None]] = {}
        for horizon, samples in self._scores.items():
            errors = [error for _, error in samples]
            result[horizon] = {
                "mae_c": sum(abs(error) for error in errors) / len(errors) if errors else None,
                "bias_c": sum(errors) / len(errors) if errors else None,
                "rmse_c": sqrt(sum(error * error for error in errors) / len(errors)) if errors else None,
                "count": len(errors),
            }
        return result

    def readiness_metrics(
        self, now: datetime, *, tolerance_c: float = 0.0
    ) -> dict[str, dict[str, float | int | str | None]]:
        """Return recent, non-future evidence used by the readiness gate.

        ``tolerance_c`` is half the thermostat's reporting step. A reading of
        19.5 from a half-degree thermostat means anything from 19.25 to 19.75,
        so a forecast inside that range has no measurable error.

        Only observations from the seven days ending at ``now`` are included.
        This method does not change the stored score cohorts, so callers can
        inspect a rolling window without affecting the existing lifetime-ish
        ``metrics()`` view or persisted data.
        """
        current = _utc(now)
        result: dict[str, dict[str, float | int | str | None]] = {}
        for horizon, samples in self._scores.items():
            recent = [
                (at, error)
                for at, error in samples
                if current is not None and current - timedelta(days=7) <= at <= current
            ]
            errors = [
                (1 if error > 0 else -1) * max(0.0, abs(error) - max(0.0, tolerance_c))
                for _, error in recent
            ]
            times = [at for at, _ in recent]
            result[horizon] = {
                "mae_c": sum(abs(error) for error in errors) / len(errors) if errors else None,
                "bias_c": sum(errors) / len(errors) if errors else None,
                "rmse_c": sqrt(sum(error * error for error in errors) / len(errors)) if errors else None,
                "count": len(errors),
                "distinct_dates": len({at.date() for at in times}),
                "span_hours": (max(times) - min(times)).total_seconds() / 3600 if len(times) >= 2 else 0.0,
                "latest_at": max(times).isoformat() if times else None,
            }
        return result

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-compatible snapshot of the simulations and scores."""
        return {
            "version": 2,
            "simulations": [
                [item.started.isoformat(), round(item.temperature, 4), round(item.response, 4)]
                for item in self._simulations
            ],
            "scores": {
                horizon: [[at.isoformat(), round(error, 4)] for at, error in samples]
                for horizon, samples in self._scores.items()
            },
            "last_start_hour": self._last_start_hour,
            "at": self._at.isoformat() if self._at else None,
        }

    @classmethod
    def from_dict(cls, value: object, *, now: datetime | None = None) -> ForecastAccuracyTracker:
        """Restore a validated snapshot, ignoring malformed or future records.

        Version 1 scored forecasts that could not know who would go out or turn
        the heating up, so its errors say little about the house. They are not
        carried over.
        """
        tracker = cls()
        current = _utc(now) if now is not None else None
        if now is not None and current is None:
            return tracker
        if not isinstance(value, dict) or value.get("version") != 2:
            return tracker

        def past(at: datetime | None) -> bool:
            return at is not None and (current is None or at <= current)

        hour = value.get("last_start_hour")
        if isinstance(hour, int) and not isinstance(hour, bool):
            if current is None or hour <= int(current.timestamp() // 3600):
                tracker._last_start_hour = hour
        at = _parse_datetime(value.get("at"))
        tracker._at = at if past(at) else None
        simulations = value.get("simulations")
        for row in simulations[-24:] if isinstance(simulations, list) else ():
            if not isinstance(row, list) or len(row) != 3:
                continue
            started, temperature, response = _parse_datetime(row[0]), _finite(row[1]), _finite(row[2])
            if (past(started) and temperature is not None and -50 <= temperature <= 100
                    and response is not None and 0 <= response <= 1):
                tracker._simulations.append(_Simulation(started, temperature, response))
        scores = value.get("scores")
        for horizon in _HORIZONS:
            rows = scores.get(horizon) if isinstance(scores, dict) else None
            for row in rows[-_SCORES_PER_HORIZON:] if isinstance(rows, list) else ():
                if not isinstance(row, list) or len(row) != 2:
                    continue
                observed, error = _parse_datetime(row[0]), _finite(row[1])
                if past(observed) and error is not None and abs(error) <= 200:
                    tracker._scores[horizon].append((observed, error))
        return tracker


def _parse_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return _utc(datetime.fromisoformat(value))
    except (TypeError, ValueError, OverflowError):
        return None

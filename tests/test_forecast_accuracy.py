"""Scoring the learned house against the real one."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from custom_components.central_heating_controller.forecast_accuracy import ForecastAccuracyTracker

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


class SteadyHouse:
    """A learned house that drifts by a fixed amount an hour, faster when heated."""

    identified = True
    sample_count = 100
    current_response = 0.0

    def __init__(self, drift=0.0, heat=0.0):
        self.drift, self.heat = drift, heat
        self.targets = []

    def advance(self, temperature, response, target, outdoor, minutes):
        self.targets.append(target)
        heating = target is not None and temperature < target
        return temperature + (self.heat if heating else self.drift) * minutes / 60, response


def run(tracker, model, *, hours, indoor=20.0, target=18.0, start=NOW, step=5):
    """Feed a room to the tracker every few minutes."""
    for minute in range(0, int(hours * 60) + 1, step):
        at = start + timedelta(minutes=minute)
        elapsed = minute / 60
        tracker.observe(at, indoor(elapsed) if callable(indoor) else indoor, 5.0,
                        target(elapsed) if callable(target) else target, model)


def test_each_horizon_is_scored_when_it_is_due_and_not_before() -> None:
    tracker, model = ForecastAccuracyTracker(), SteadyHouse(drift=-0.1)
    run(tracker, model, hours=55 / 60, target=10.0)
    assert tracker.metrics()["1h"]["count"] == 0
    run(tracker, model, hours=23, start=NOW + timedelta(hours=1), target=10.0)
    metrics = tracker.metrics()
    assert metrics["1h"]["count"] == 24
    assert metrics["6h"]["count"] == 19
    assert metrics["24h"]["count"] == 1
    # The room stayed put while the model expected it to cool.
    assert metrics["1h"]["mae_c"] == pytest.approx(0.1)
    assert metrics["6h"]["bias_c"] == pytest.approx(0.6)
    assert metrics["24h"]["rmse_c"] == pytest.approx(2.4)


def test_going_out_or_boosting_is_not_counted_as_a_wrong_forecast() -> None:
    """The simulation follows the setting that was really in force."""
    def target(hour):
        return 14.0 if 2 <= hour < 5 else 22.0 if hour >= 5 else 19.0

    def room(hour):
        return 20.0 if hour <= 5 else 20.0 + (hour - 5)

    tracker, model = ForecastAccuracyTracker(), SteadyHouse(heat=1.0)
    run(tracker, model, hours=7, indoor=room, target=target)
    assert tracker.metrics()["1h"]["count"] == 7
    assert tracker.metrics()["1h"]["mae_c"] == pytest.approx(0, abs=0.09)
    assert {14.0, 19.0, 22.0} <= set(model.targets)


def test_a_new_simulation_starts_each_hour_from_the_real_room() -> None:
    tracker, model = ForecastAccuracyTracker(), SteadyHouse(drift=-1.0)
    run(tracker, model, hours=3, target=10.0)
    assert tracker.pending_count == 4
    assert tracker.simulated_since(NOW) == pytest.approx(17.0)
    assert tracker.simulated_since(NOW + timedelta(hours=2)) == pytest.approx(19.0)
    assert tracker.simulated_since(NOW + timedelta(hours=12)) is None


@pytest.mark.parametrize(("name", "value"), [("identified", False), ("sample_count", 5)])
def test_nothing_is_scored_before_the_house_is_understood(name, value) -> None:
    tracker, model = ForecastAccuracyTracker(), SteadyHouse()
    setattr(model, name, value)
    run(tracker, model, hours=3)
    assert tracker.pending_count == 0
    assert tracker.sample_count == 0


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), True])
def test_a_missing_reading_is_never_scored(bad) -> None:
    tracker, model = ForecastAccuracyTracker(), SteadyHouse()
    run(tracker, model, hours=55 / 60)
    assert not tracker.observe(NOW + timedelta(hours=1), bad, 5.0, 18.0, model)
    assert not tracker.observe(NOW + timedelta(hours=1), 20.0, bad, 18.0, model)
    assert tracker.sample_count == 0
    # The next good reading catches up.
    assert tracker.observe(NOW + timedelta(hours=1, minutes=2), 20.0, 5.0, 18.0, model)
    assert tracker.metrics()["1h"]["count"] == 1


def test_a_long_gap_abandons_what_was_running_instead_of_guessing() -> None:
    tracker, model = ForecastAccuracyTracker(), SteadyHouse()
    run(tracker, model, hours=0.5)
    assert tracker.observe(NOW + timedelta(hours=2), 25.0, 5.0, 18.0, model)
    assert tracker.sample_count == 0
    assert tracker.pending_count == 1


def test_an_older_reading_is_ignored() -> None:
    tracker, model = ForecastAccuracyTracker(), SteadyHouse()
    run(tracker, model, hours=2)
    before = tracker.to_dict()
    assert not tracker.observe(NOW + timedelta(hours=1), 30.0, 5.0, 18.0, model)
    assert not tracker.observe(datetime(2026, 1, 2), 30.0, 5.0, 18.0, model)
    assert tracker.to_dict() == before


def test_what_is_kept_is_bounded() -> None:
    tracker, model = ForecastAccuracyTracker(), SteadyHouse()
    run(tracker, model, hours=24 * 9, step=15)
    assert tracker.pending_count == 24
    assert tracker.metrics()["1h"]["count"] == 168


def test_saving_and_loading_carries_on_exactly_where_it_was() -> None:
    tracker, model = ForecastAccuracyTracker(), SteadyHouse(drift=-0.2)
    run(tracker, model, hours=6.5)
    now = NOW + timedelta(hours=6.5)
    restored = ForecastAccuracyTracker.from_dict(json.loads(json.dumps(tracker.to_dict())), now=now)
    assert restored.to_dict() == tracker.to_dict()
    for each in (tracker, restored):
        run(each, model, hours=2, start=now + timedelta(minutes=5))
    assert restored.metrics()["6h"]["count"] == tracker.metrics()["6h"]["count"] == 3
    assert restored.metrics()["6h"]["mae_c"] == pytest.approx(tracker.metrics()["6h"]["mae_c"], abs=1e-3)


def test_scores_from_the_old_method_are_not_carried_over() -> None:
    restored = ForecastAccuracyTracker.from_dict({
        "version": 1, "pending": [],
        "scores": {"1h": [{"observed_at": NOW.isoformat(), "error_c": 2.0}]},
    }, now=NOW)
    assert restored.sample_count == 0


def test_damaged_or_future_records_are_dropped() -> None:
    later = (NOW + timedelta(hours=1)).isoformat()
    restored = ForecastAccuracyTracker.from_dict({
        "version": 2, "at": later, "last_start_hour": int(NOW.timestamp() // 3600) + 5,
        "simulations": [
            [later, 20.0, 0.1], [NOW.isoformat(), 1e308, 0.1], [NOW.isoformat(), 20.0, 5],
            [NOW.isoformat(), float("nan"), 0], ["yesterday", 20.0, 0.1], [NOW.isoformat()], "x",
            [NOW.isoformat(), 20.0, 0.1],
        ],
        "scores": {"1h": [[later, 1.0], [NOW.isoformat(), float("inf")], [NOW.isoformat(), 1e308],
                          [NOW.isoformat(), True], [NOW.isoformat(), 0.5]],
                   "6h": "nonsense", "bogus": [[NOW.isoformat(), 1.0]]},
    }, now=NOW)
    assert restored.pending_count == 1
    assert restored.sample_count == 1
    assert restored.observe(NOW, 20.0, 5.0, 18.0, SteadyHouse())
    for nonsense in (None, [], "x", {"version": 2, "scores": [], "simulations": {}}):
        assert ForecastAccuracyTracker.from_dict(nonsense, now=NOW).sample_count == 0


def test_readiness_looks_at_the_last_week_only_and_changes_nothing() -> None:
    tracker = ForecastAccuracyTracker()
    for horizon in ("1h", "6h", "24h"):
        tracker._scores[horizon].extend([
            (NOW - timedelta(days=8), 90.0), (NOW - timedelta(days=2), 1.0),
            (NOW - timedelta(hours=1), -2.0), (NOW + timedelta(minutes=1), 50.0),
        ])
    before = tracker.to_dict()
    assert tracker.readiness_metrics(NOW)["1h"] == {
        "mae_c": 1.5, "bias_c": -0.5, "rmse_c": pytest.approx(2.5 ** 0.5), "count": 2,
        "distinct_dates": 2, "span_hours": pytest.approx(47.0),
        "latest_at": (NOW - timedelta(hours=1)).isoformat(),
    }
    assert tracker.to_dict() == before
    assert tracker.metrics()["1h"]["count"] == 4


def test_a_coarse_thermostat_is_not_blamed_for_its_own_rounding() -> None:
    tracker = ForecastAccuracyTracker()
    tracker._scores["1h"].extend([(NOW, 0.2), (NOW, -0.25), (NOW, 0.75)])
    metrics = tracker.readiness_metrics(NOW, tolerance_c=0.25)["1h"]
    assert metrics["mae_c"] == pytest.approx(0.5 / 3)
    assert metrics["bias_c"] == pytest.approx(0.5 / 3)


def test_readiness_with_a_bad_clock_has_no_evidence() -> None:
    tracker = ForecastAccuracyTracker()
    tracker._scores["1h"].append((NOW, 1.0))
    assert tracker.readiness_metrics(datetime(2026, 1, 1))["1h"] == {
        "mae_c": None, "bias_c": None, "rmse_c": None, "count": 0,
        "distinct_dates": 0, "span_hours": 0.0, "latest_at": None,
    }

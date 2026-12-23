"""The weekly comfort times, and how early heating starts to meet them."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from custom_components.central_heating_controller.forecasting import ThermalForecaster
from custom_components.central_heating_controller.smart_schedule import (
    HeatingTimes,
    full_week,
    is_comfort_window,
    parse_weekly_schedule,
    plan_smart_schedule,
)

LONDON = ZoneInfo("Europe/London")
# Tuesday
MIDNIGHT = datetime(2026, 1, 20, tzinfo=LONDON)
WEEK = {"tuesday": [{"start": "07:00", "end": "09:00"}, {"start": "17:00", "end": "22:00"}],
        "wednesday": [{"start": "07:00", "end": "09:00"}]}


class SimpleHouse:
    """Warms 2°C an hour when heated and cools half a degree an hour when not."""

    sample_count = 100
    lag_learned = demand_model_learned = True

    def __init__(self, warming=2.0, cooling=0.5):
        self.warming, self.cooling = warming, cooling

    def forecast(self, start, indoor, outside, target, *, hours, step_minutes):
        at = start.astimezone(timezone.utc)
        end = at + timedelta(hours=hours)
        points = []
        while True:
            heating = indoor < target(at) - 1e-6
            points.append(SimpleNamespace(at=at, indoor_temperature=indoor,
                                          target_temperature=target(at), demand=float(heating)))
            if at >= end:
                return SimpleNamespace(points=tuple(points), confidence=0.9)
            step = min(timedelta(minutes=step_minutes), end - at)
            change = self.warming if heating else -self.cooling
            indoor += change * step.total_seconds() / 3600
            at += step


def times(week=WEEK, night=("23:00", "06:00")):
    return HeatingTimes.from_settings(week, *night)


def plan(now, indoor, house=None, week=WEEK, night=("23:00", "06:00"), **kwargs):
    return plan_smart_schedule(now, indoor, lambda _: 5.0, house or SimpleHouse(), times(week, night),
                               hours=kwargs.pop("hours", 24), **kwargs)


def test_unset_week_uses_the_default_times_and_an_empty_day_stays_empty() -> None:
    defaults = full_week({})
    assert defaults["monday"] == [{"start": "07:00", "end": "09:00"}, {"start": "17:00", "end": "22:00"}]
    assert defaults["sunday"] == [{"start": "08:00", "end": "11:00"}, {"start": "16:00", "end": "22:30"}]
    changed = full_week({"monday": []})
    assert changed["monday"] == []
    assert changed["tuesday"] == defaults["tuesday"]


def test_comfort_time_can_cross_midnight_and_the_end_of_the_week() -> None:
    schedule = parse_weekly_schedule({"sunday": [{"start": "22:30", "end": "06:15"}]})
    assert is_comfort_window(datetime(2026, 10, 25, 23, 0, tzinfo=LONDON), schedule)
    assert is_comfort_window(datetime(2026, 10, 26, 6, 14, tzinfo=LONDON), schedule)
    assert not is_comfort_window(datetime(2026, 10, 26, 6, 15, tzinfo=LONDON), schedule)


def test_comfort_times_follow_the_clock_on_the_wall_when_it_changes() -> None:
    schedule = parse_weekly_schedule({"sunday": [{"start": "01:00", "end": "02:30"}]})
    # Both occurrences of 01:30 during the autumn fold remain inside the window.
    for fold in (0, 1):
        assert is_comfort_window(datetime(2026, 10, 25, 1, 30, tzinfo=LONDON, fold=fold), schedule)


@pytest.mark.parametrize("value", [None, [], {"monday": "08:00"},
                                   {"monday": [{"start": "08:00", "end": "08:00"}]}])
def test_rejects_malformed_schedule(value) -> None:
    with pytest.raises(ValueError):
        parse_weekly_schedule(value)


def test_each_time_of_day_belongs_to_comfort_night_or_daytime() -> None:
    week = times()
    for hour, minute, expected in (
        (5, 59, "night"), (6, 0, "daytime"), (7, 0, "comfort"), (8, 59, "comfort"),
        (9, 0, "daytime"), (17, 0, "comfort"), (22, 0, "daytime"), (23, 0, "night"),
    ):
        assert week.period(MIDNIGHT.replace(hour=hour, minute=minute)) == expected
    # Comfort wins where it overlaps the night.
    late = times({"tuesday": [{"start": "22:00", "end": "24:00"}]})
    assert late.period(MIDNIGHT.replace(hour=23, minute=30)) == "comfort"


def test_heating_starts_as_late_as_it_can_and_still_be_warm_on_time() -> None:
    now = MIDNIGHT.replace(hour=4)
    result = plan(now, 17.5, night=("23:00", "07:00"))
    morning = result.warm_ups[0]
    assert (morning.ready_by.hour, morning.ready_by.minute) == (7, 0)
    # Cooling to 16.75°C by 05:30 leaves exactly enough time at 2°C an hour.
    assert 85 <= morning.minutes <= 95
    assert result.target_at(morning.start - timedelta(minutes=5)) == 16
    assert result.target_at(morning.start) == 20
    ready = next(point for point in result.points if point.at == morning.ready_by)
    assert ready.indoor_temperature >= 19.5
    assert result.feasible
    assert not result.provisional


def test_a_warm_house_needs_no_early_start() -> None:
    result = plan(MIDNIGHT.replace(hour=6, minute=30), 20.5, SimpleHouse(cooling=0.1))
    assert all(item.ready_by.hour != 7 or item.ready_by.day != 20 for item in result.warm_ups)


def test_each_period_gets_its_own_warm_up() -> None:
    result = plan(MIDNIGHT.replace(hour=5), 19.0)
    ready = {(item.ready_by.day, item.ready_by.hour): item.minutes for item in result.warm_ups}
    assert set(ready) == {(20, 7), (20, 17)}
    # Eight hours idle at 18°C needs only an hour; a cooler morning needs more.
    assert 30 <= ready[(20, 17)] <= 65


def test_impossible_deadline_is_attempted_and_reported() -> None:
    now = MIDNIGHT.replace(hour=6, minute=30)
    result = plan(now, 16.2, night=("23:00", "07:00"))
    assert result.warm_ups[0].minutes >= 25
    assert not result.feasible
    assert result.shortfall_kind == "comfort"
    assert 2 < result.comfort_shortfall_c < 3.5


def test_a_house_that_cannot_get_warm_does_not_heat_for_hours_for_nothing() -> None:
    """Heating that has reached its limit gains nothing from starting earlier."""

    class WeakBoiler(SimpleHouse):
        def forecast(self, start, indoor, outside, target, *, hours, step_minutes):
            result = super().forecast(start, indoor, outside,
                                      lambda at: min(target(at), 18.5), hours=hours,
                                      step_minutes=step_minutes)
            return result

    result = plan(MIDNIGHT.replace(hour=1), 16.0, WeakBoiler())
    assert 45 <= result.warm_ups[0].minutes <= 90
    assert not result.feasible


class SlowToFeel(SimpleHouse):
    """The same house, but heat takes about 20 minutes to be felt."""

    def forecast(self, start, indoor, outside, target, *, hours, step_minutes):
        at = start.astimezone(timezone.utc)
        end, felt, points = at + timedelta(hours=hours), 0.0, []
        while True:
            demand = min(1.0, max(0.0, 2 * (target(at) - indoor)))
            points.append(SimpleNamespace(at=at, indoor_temperature=indoor,
                                          target_temperature=target(at), demand=demand))
            if at >= end:
                return SimpleNamespace(points=tuple(points), confidence=0.9)
            for _ in range(5):
                felt += (demand - felt) / 20
                indoor += (self.warming * felt - self.cooling) / 60
            at += timedelta(minutes=5)


@pytest.mark.parametrize("minutes", [5, 18, 40, 75])
def test_when_it_is_already_late_heating_starts_at_once(minutes) -> None:
    now = MIDNIGHT + timedelta(hours=17, minutes=-minutes)
    result = plan(now, 18.2, SlowToFeel())
    assert result.warm_ups[0].start == now
    assert result.target_at(now) == 20.0
    assert not result.feasible


@pytest.mark.parametrize("warming", [3.0, 2.0, 1.2, 0.9])
def test_planning_again_every_five_minutes_never_keeps_putting_it_off(warming) -> None:
    """The room turns out to cool a little faster than each plan expects."""
    house, room, started = SlowToFeel(warming=warming), 18.6, None
    first = plan(MIDNIGHT + timedelta(hours=3), room, house, night=("23:00", "06:59")).warm_ups[0]
    now = MIDNIGHT + timedelta(hours=3)
    while started is None and now < first.ready_by:
        result = plan(now, room, house, night=("23:00", "06:59"))
        if result.target_at(now) == 20.0:
            started = now
        room -= 0.6 * 5 / 60
        now += timedelta(minutes=5)
    assert started is not None
    assert started <= first.start + timedelta(minutes=5)


def test_a_warm_up_under_way_is_not_abandoned_when_the_forecast_improves() -> None:
    now = MIDNIGHT.replace(hour=6)
    ready = MIDNIGHT.replace(hour=7)
    assert plan(now, 19.6, SimpleHouse(cooling=0.0)).target_at(now) == 18
    under_way = plan(now, 19.6, SimpleHouse(cooling=0.0), warming_for=ready)
    assert under_way.target_at(now) == 20
    assert under_way.warm_ups[0].ready_by == ready


def test_an_empty_house_stays_at_the_away_temperature_until_someone_is_due() -> None:
    now = MIDNIGHT.replace(hour=12)
    away = plan(now, 15.0, occupied_at=lambda _: False)
    assert away.warm_ups == ()
    assert {away.target_at(now + timedelta(hours=hour)) for hour in range(24)} == {14}
    # A cold empty house is what was asked for, not a problem.
    assert away.feasible and away.shortfall_kind is None

    home_at = now + timedelta(hours=3)
    coming = plan(now, 15.0, occupied_at=lambda _: False, arrival_at=home_at)
    assert coming.warm_ups[0].ready_by == home_at
    assert coming.target_at(home_at + timedelta(minutes=30)) == 20
    assert coming.target_at(home_at + timedelta(hours=1)) == 18


@pytest.mark.parametrize(("night", "kind", "shortfall"), [
    (("00:00", "23:59"), "night", 2), (("23:00", "06:00"), "daytime", 4)])
def test_shortfall_says_which_temperature_is_missed_most(night, kind, shortfall) -> None:
    now = MIDNIGHT.replace(hour=1)
    result = plan(now, 14.0, SimpleHouse(warming=0.0, cooling=0.0), week={"sunday": []}, night=night)
    assert not result.feasible
    assert result.comfort_shortfall_c == shortfall
    assert result.shortfall_kind == kind
    assert result.shortfall_at.tzinfo is now.tzinfo


def test_warm_up_is_measured_in_real_minutes_across_a_clock_change() -> None:
    # On 29 March 2026 London goes from 01:00 straight to 02:00.
    now = datetime(2026, 3, 29, 0, 0, tzinfo=LONDON)
    result = plan(now, 16.0, week={"sunday": [{"start": "03:00", "end": "05:00"}]})
    warm_up = result.warm_ups[0]
    assert (warm_up.ready_by.hour, warm_up.ready_by.minute) == (3, 0)
    real = warm_up.ready_by.astimezone(timezone.utc) - warm_up.start.astimezone(timezone.utc)
    assert timedelta(minutes=95) <= real <= timedelta(minutes=120)


def test_targets_follow_the_thermostats_own_steps() -> None:
    result = plan(MIDNIGHT.replace(hour=12), 19.0, comfort_temperature=20.3,
                  target_transform=lambda value: round(value * 2) / 2)
    assert result.target_at(MIDNIGHT.replace(hour=18)) == 20.5


def test_an_untrained_model_gives_a_provisional_plan() -> None:
    result = plan_smart_schedule(MIDNIGHT.replace(hour=5, minute=30), 18.0, lambda _: 7.0,
                                 ThermalForecaster(), times())
    assert result.provisional
    assert result.points
    assert result.total_demand_hours >= 0


def test_a_period_starting_between_five_minute_marks_starts_on_its_own_minute() -> None:
    result = plan(MIDNIGHT.replace(hour=5, minute=2), 16.0,
                  week={"tuesday": [{"start": "07:13", "end": "09:00"}]})
    assert (result.warm_ups[0].ready_by.hour, result.warm_ups[0].ready_by.minute) == (7, 13)


def test_bad_inputs_are_refused() -> None:
    now = MIDNIGHT
    with pytest.raises(ValueError, match="arrival_at"):
        plan(now, 19, arrival_at=datetime(2026, 1, 20, 13))
    with pytest.raises(ValueError, match="now must"):
        plan(datetime(2026, 1, 20), 19)
    with pytest.raises(ValueError, match="comfort_temperature"):
        plan(now, 19, comfort_temperature=float("nan"))
    with pytest.raises(ValueError, match="hours"):
        plan(now, 19, hours=12)

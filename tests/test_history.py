"""The daily record of what the heating did."""

import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from custom_components.central_heating_controller.history import HeatingHistory, expected_runs

LONDON = ZoneInfo("Europe/London")
DAY = date(2026, 1, 20)
MIDNIGHT = datetime(2026, 1, 20, tzinfo=timezone.utc)


def watch(history, start, minutes, demand, **kwargs):
    for minute in range(minutes + 1):
        history.observe(start + timedelta(minutes=minute), demand, **kwargs)


def test_adds_up_time_on_and_heat_asked_for() -> None:
    history = HeatingHistory(LONDON)
    watch(history, MIDNIGHT + timedelta(hours=6), 60, 0.5)
    watch(history, MIDNIGHT + timedelta(hours=7, minutes=1), 59, 0.0)
    day = history.day(DAY)
    # Half power for an hour is a boiler that ran for half of it.
    assert day.on_minutes == pytest.approx(30.5)
    assert day.demand_hours == pytest.approx(61 / 120)
    assert day.known_minutes == 120
    assert [(run.start.hour, run.end - run.start) for run in day.runs] == [(6, timedelta(minutes=61))]


def test_short_pauses_join_and_long_ones_split_heating_periods() -> None:
    history = HeatingHistory(LONDON)
    start = MIDNIGHT + timedelta(hours=6)
    for offset, minutes, demand in ((0, 30, True), (31, 10, False), (42, 20, True), (63, 40, False), (104, 20, True)):
        watch(history, start + timedelta(minutes=offset), minutes, demand)
    runs = history.day(DAY).runs
    assert len(runs) == 2
    # The pause is inside the period, but not counted as time on.
    assert (runs[0].end - runs[0].start) == timedelta(minutes=63)
    assert runs[0].on_minutes == pytest.approx(52)


def test_a_modulating_thermostat_barely_open_is_not_on() -> None:
    history = HeatingHistory(LONDON)
    watch(history, MIDNIGHT, 60, 0.03)
    assert history.day(DAY).on_minutes == 0
    assert history.day(DAY).demand_hours == pytest.approx(0.03)


def test_midnight_splits_heating_between_the_two_days() -> None:
    history = HeatingHistory(LONDON)
    summer = datetime(2026, 7, 1, 22, 30, tzinfo=timezone.utc)  # 23:30 in London
    watch(history, summer, 60, True)
    assert history.day(date(2026, 7, 1)).on_minutes == pytest.approx(30)
    assert history.day(date(2026, 7, 2)).on_minutes == pytest.approx(30)


def test_missing_readings_are_unknown_rather_than_off_or_on() -> None:
    history = HeatingHistory(LONDON)
    history.observe(MIDNIGHT, True)
    history.observe(MIDNIGHT + timedelta(minutes=16), True)  # Too long to assume.
    history.observe(MIDNIGHT + timedelta(minutes=20), None)
    history.observe(MIDNIGHT + timedelta(minutes=25), True)
    assert history.day(DAY).known_minutes == 4


def test_room_temperature_and_the_price_are_kept_with_the_day() -> None:
    history = HeatingHistory(LONDON)
    watch(history, MIDNIGHT + timedelta(hours=1), 25, False, indoor_c=18.456, rate=0.07)
    assert history.temperatures[DAY] == {60: 18.46, 70: 18.46, 80: 18.46}
    assert history.day(DAY).rate == 0.07
    history.observe(MIDNIGHT + timedelta(hours=2), False, rate=float("nan"))
    assert history.day(DAY).rate == 0.07


def test_only_two_weeks_are_kept_and_two_days_of_temperatures() -> None:
    history = HeatingHistory(LONDON)
    for day in range(30):
        watch(history, MIDNIGHT + timedelta(days=day), 10, True, indoor_c=20)
        history.note_outlook(MIDNIGHT + timedelta(days=day, minutes=10), 20)
    assert len(history.days) == 16
    assert len(history.temperatures) == len(history.outlooks) == 2


def test_saving_and_loading_carries_on_without_a_gap() -> None:
    history = HeatingHistory(LONDON)
    watch(history, MIDNIGHT + timedelta(hours=6), 30, 0.4, indoor_c=19, rate=0.07)
    history.note_outlook(MIDNIGHT + timedelta(hours=6), 18.9)
    now = MIDNIGHT + timedelta(hours=6, minutes=31)
    restored = HeatingHistory.from_dict(json.loads(json.dumps(history.to_dict())), LONDON, now)
    assert restored.to_dict() == history.to_dict()
    restored.observe(now, 0.4)
    assert restored.day(DAY).on_minutes == pytest.approx(31 * 0.4)
    assert len(restored.day(DAY).runs) == 1


def test_days_saved_by_2_0_0_are_corrected() -> None:
    """It counted gentle heating as fully on, which made the days look long."""
    start = MIDNIGHT + timedelta(hours=1)
    saved = {"version": 1, "last": None, "days": {"2026-01-20": {
        "known_minutes": 1440, "on_minutes": 660, "demand_hours": 2.2, "rate": 0.07,
        "runs": [[start.isoformat(), (start + timedelta(hours=11)).isoformat(), 660, 2.2]]}}}
    history = HeatingHistory.from_dict(saved, LONDON, MIDNIGHT + timedelta(hours=23))
    assert history.day(DAY).on_minutes == pytest.approx(132)
    assert history.day(DAY).demand_hours == 2.2


@pytest.mark.parametrize("bad", [
    None, [], {"version": 9}, {"version": 1, "days": []},
    {"version": 1, "days": {"nonsense": {}, "2026-01-20": 4}},
    {"version": 1, "days": {"2026-01-20": {"known_minutes": -5, "on_minutes": 0, "demand_hours": 0}}},
    {"version": 1, "days": {"2026-01-20": {"known_minutes": 9999, "on_minutes": 0, "demand_hours": 0}}},
    {"version": 1, "last": ["yesterday", 1], "temperatures": {"2026-01-20": [[2000, 20], ["a", 1], [10]]}},
])
def test_damaged_records_are_dropped(bad) -> None:
    history = HeatingHistory.from_dict(bad, LONDON, MIDNIGHT + timedelta(hours=12))
    assert history.days == {} and history.temperatures == {}


def test_recorded_states_fill_only_the_days_that_know_less() -> None:
    history = HeatingHistory(LONDON)
    now = MIDNIGHT + timedelta(days=1, hours=3)
    watch(history, now - timedelta(hours=3), 180, True, rate=0.07)
    before = history.day(date(2026, 1, 21)).on_minutes
    signal = [(MIDNIGHT + timedelta(hours=7), 1.0), (MIDNIGHT + timedelta(hours=9), 0.0),
              (MIDNIGHT + timedelta(hours=23, minutes=30), None),
              (now - timedelta(hours=1), 0.0), (now + timedelta(hours=1), 1.0)]
    assert history.fill_from(now, signal, [(MIDNIGHT + timedelta(hours=7), 18.0)])
    yesterday = history.day(DAY)
    # A recorded value holds until it changes, however long that is.
    assert yesterday.on_minutes == 120
    assert yesterday.known_minutes == 16.5 * 60
    assert history.temperatures[DAY] == {420: 18.0}
    assert history.day(date(2026, 1, 21)).on_minutes == before
    assert not history.fill_from(now, signal, [(MIDNIGHT + timedelta(hours=7), 18.0)])


def test_expected_heating_becomes_periods() -> None:
    points = [(MIDNIGHT + timedelta(minutes=5 * index), 0.5 if index < 12 else 0.0) for index in range(25)]
    end = MIDNIGHT + timedelta(hours=2)
    run, = expected_runs(points, MIDNIGHT, end)
    assert run.on_minutes == pytest.approx(30)
    assert run.end - run.start == timedelta(hours=1)
    late, = expected_runs(points, MIDNIGHT + timedelta(minutes=48), end)
    assert late.on_minutes == pytest.approx(6)
    assert expected_runs(points, MIDNIGHT + timedelta(hours=1), end) == []
    assert expected_runs([], MIDNIGHT, end) == []

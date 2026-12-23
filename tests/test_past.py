"""Looking back: when the boiler ran on a past day, and why."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from homeassistant.core import State

from custom_components.central_heating_controller.const import DOMAIN
from custom_components.central_heating_controller.past import async_past_day
from tests.test_entities import _entry, _set_states

LONDON = ZoneInfo("Europe/London")
DAY = datetime(2026, 1, 20, tzinfo=LONDON)
PERSON, STATUS, CLIMATE = "person.andy", f"sensor.{DOMAIN}_status", "climate.hallway"


def _states(entity, *rows):
    """Recorded states from (hour, state, attributes)."""
    states = []
    for hour, value, attributes in rows:
        at = DAY + timedelta(hours=hour)
        states.append(State(entity, value, attributes, last_changed=at, last_reported=at, last_updated=at))
    return states


def _heat(hour, on, target=20.0, inside=18.0):
    return hour, "heat", {"hvac_action": "heating" if on else "idle", "temperature": target,
                          "current_temperature": inside}


def _why(hour, status, reason, target):
    return hour, status, {"reason": reason, "effective_target_temperature": target}


@pytest.fixture
async def coordinator(hass, hass_storage, freezer):
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(DAY + timedelta(hours=36))
    _set_states(hass)
    hass.states.async_set("zone.home", "0", {"friendly_name": "Home", "latitude": 51.5, "longitude": -0.1, "radius": 100})
    hass.states.async_set(PERSON, "home", {"friendly_name": "Andy"})
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry.runtime_data.coordinator
    await hass.config_entries.async_unload(entry.entry_id)


async def _look(coordinator, *, climate=(), status=(), person=(), day=DAY):
    recorded = {CLIMATE: _states(CLIMATE, *climate), STATUS: _states(STATUS, *status), PERSON: _states(PERSON, *person)}
    with patch("custom_components.central_heating_controller.coordinator.async_recorded_states",
               AsyncMock(return_value=recorded)) as asked:
        result = await async_past_day(coordinator, day.date())
    assert {CLIMATE, STATUS, PERSON} <= set(asked.await_args.args[1])
    return result


def _told(result):
    return [(datetime.fromtimestamp(p["start"], LONDON).strftime("%H:%M"),
             datetime.fromtimestamp(p["end"], LONDON).strftime("%H:%M"), p["minutes"],
             p["why"] and (p["why"]["kind"], p["why"]["target"], p["why"]["home"])) for p in result["periods"]]


async def test_each_period_says_why_and_who_was_home(coordinator):
    result = await _look(
        coordinator,
        climate=[_heat(0, False), _heat(7, True), _heat(10, False), _heat(17, True, 14.0), _heat(18, False, 14.0)],
        status=[_why(0, "low", "night", 16.0), _why(7, "high", "comfort_time", 20.0),
                _why(9, "low", "daytime", 17.0), _why(12, "away", "home_unoccupied", 14.0)],
        person=[(0, "home", {}), (12, "not_home", {})])
    assert _told(result) == [
        ("07:00", "09:00", 120, ("comfort", 20.0, ["Andy"])),
        ("09:00", "10:00", 60, ("daytime", 17.0, ["Andy"])),
        ("17:00", "18:00", 60, ("nobody_home", 14.0, [])),
    ]
    assert (result["start"], result["end"]) == (DAY.timestamp(), (DAY + timedelta(days=1)).timestamp())
    assert len(result["rows"]) == 289
    row = result["rows"][8 * 12]
    assert (row[0], row[1], row[3], row[4]) == ((DAY + timedelta(hours=8)).timestamp(), 18.0, 20.0, 1.0)
    assert result["rows"][11 * 12][4] == 0


async def test_an_unknown_location_is_owned_up_to(coordinator):
    """With no location at all the house is treated as occupied: say so."""
    result = await _look(coordinator, climate=[_heat(0, True), _heat(1, False)],
                         status=[_why(0, "high", "comfort_time", 20.0)], person=[(0, "unknown", {})])
    assert _told(result) == [("00:00", "01:00", 60, ("comfort", 20.0, None))]


@pytest.mark.parametrize(("status", "reason", "kind"), [
    ("heat_blast", "blast_active", "boost"), ("manual_override", "external_target_preserved", "by_hand"),
    ("pre_heating", "arrival_within_warmup", "arriving"), ("away", "away_mode_latched", "away"),
    ("low", "early_start", "early"), ("high", "intelligent_schedule", "comfort"),
    ("pre_heating", "intelligent_schedule", "arriving"),
    # Written by 1.x, still in the history after upgrading.
    ("high", "schedule_on", "comfort"), ("low", "schedule_off_or_unavailable", "daytime"),
])
async def test_every_recorded_reason_is_understood(coordinator, status, reason, kind):
    result = await _look(coordinator, climate=[_heat(0, True), _heat(1, False)],
                         status=[_why(0, status, reason, 20.0)], person=[(0, "home", {})])
    assert result["periods"][0]["why"]["kind"] == kind


async def test_an_unknown_reason_is_left_out_rather_than_guessed(coordinator):
    result = await _look(coordinator, climate=[_heat(0, True), _heat(1, False)],
                         status=[(0, "unavailable", {})], person=[(0, "home", {})])
    assert _told(result) == [("00:00", "01:00", 60, None)]


async def test_boiler_pauses_and_the_tail_of_a_period_do_not_make_new_ones(coordinator):
    result = await _look(
        coordinator,
        climate=[_heat(7, True), _heat(7.25, False), _heat(7.5, True), _heat(9.05, False), _heat(12, False)],
        status=[_why(7, "high", "comfort_time", 20.0), _why(9, "low", "daytime", 17.0)],
        person=[(0, "home", {})])
    assert _told(result) == [("07:00", "09:03", 108, ("comfort", 20.0, ["Andy"]))]
    # Nothing was recorded before seven, which is not the same as off.
    assert result["rows"][6 * 12][4] is None


async def test_today_stops_at_now(coordinator):
    today = DAY + timedelta(days=1)
    result = await _look(coordinator, climate=[_heat(24, True)], day=today)
    assert result["rows"][-1][0] == (today + timedelta(hours=12)).timestamp()
    assert result["periods"][0]["minutes"] == 720
    assert result["end"] == (today + timedelta(days=1)).timestamp()


async def test_without_home_assistants_history_the_own_record_is_used(coordinator):
    coordinator.history.days = {}
    coordinator.history.fill_from(DAY + timedelta(hours=24), [
        (DAY, 0.0), (DAY + timedelta(hours=7), 1.0), (DAY + timedelta(hours=8), 0.0)])
    result = await _look(coordinator)
    assert result["rows"] == []
    assert _told(result) == [("07:00", "08:00", 60, None)]


async def test_the_day_the_clocks_change_is_25_hours(coordinator, freezer):
    freezer.move_to(datetime(2026, 10, 26, 12, tzinfo=LONDON))
    day = datetime(2026, 10, 25, tzinfo=LONDON)
    result = await _look(coordinator, climate=[_heat(0, False)], day=day)
    assert result["end"] - result["start"] == 25 * 3600
    assert len(result["rows"]) == 25 * 12 + 1

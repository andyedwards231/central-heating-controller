"""The cost of heating is learnt from the gas readings Home Assistant already has."""

from datetime import timedelta
from unittest.mock import patch

import pytest

from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from custom_components.central_heating_controller.const import (
    CONF_GAS_CONSUMPTION, CONF_GAS_PREVIOUS_CONSUMPTION, CONF_GAS_RATE, CONF_HEATING_ACTIVITY,
)
from custom_components.central_heating_controller.dashboard import dashboard
from custom_components.central_heating_controller.diagnostics import async_get_config_entry_diagnostics
from custom_components.central_heating_controller.heating_cost import half_hours, recorded_demand
from pytest_homeassistant_custom_component.common import MockConfigEntry
from tests.test_entities import _entry, _set_states

HALF = timedelta(minutes=30)
GAS = {CONF_GAS_RATE: "sensor.rate", CONF_GAS_CONSUMPTION: "sensor.gas",
       CONF_GAS_PREVIOUS_CONSUMPTION: "sensor.gas_before", CONF_HEATING_ACTIVITY: "sensor.demand"}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations) -> None:
    """Start the database first: Home Assistant's own fixtures insist on it."""


def _octopus(day, *, estimated=True, count=48):
    """A day as Octopus's previous-day sensor lists it for a meter that counts m³."""
    rows = []
    for index in range(count):
        start = day + HALF * index
        kwh = 0.5 + 10 * (0.6 if 12 <= index < 18 else 0) / 2
        rows.append({"start": start.isoformat(), "end": (start + HALF).isoformat(),
                     "consumption_m3": round(kwh / 11.2, 3), "consumption_kwh": kwh})
    return {"unit_of_measurement": "kWh", "is_estimated": estimated, "charges": rows, "calorific_value": 39.5}


async def _start(hass, freezer, *, days=4, gas=_octopus, price="0.06"):
    """Record some days of demand and gas, then add the controller for the first time."""
    await hass.config.async_set_time_zone("UTC")
    now = dt_util.utcnow().replace(hour=9, minute=0, second=0, microsecond=0)
    midnight = now.replace(hour=0)
    for back in range(days, 0, -1):
        day = midnight - timedelta(days=back)
        for at, demand in ((day, 0), (day + HALF * 12, 60), (day + HALF * 18, 0)):
            freezer.move_to(at)
            hass.states.async_set("sensor.demand", str(demand), {"unit_of_measurement": "%"})
        freezer.move_to(day + timedelta(days=1, hours=8))
        if gas:
            hass.states.async_set("sensor.gas_before", "20", gas(day))
    freezer.move_to(now)
    hass.states.async_set("sensor.demand", "0", {"unit_of_measurement": "%"}, force_update=True)
    hass.states.async_set("sensor.gas", "1", {"unit_of_measurement": "kWh", "charges": []})
    if not gas:
        hass.states.async_set("sensor.gas_before", "20", {"unit_of_measurement": "kWh"})
    hass.states.async_set("sensor.rate", price, {"unit_of_measurement": "GBP/kWh"})
    _set_states(hass)
    await async_wait_recording_done(hass)
    entry = _entry()
    entry = MockConfigEntry(domain=entry.domain, version=2, title=entry.title,
                            data=dict(entry.data) | GAS, options=dict(entry.options))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def test_costs_are_known_at_once_from_recorded_readings(hass, hass_storage, freezer):
    """Converted readings count too: most UK meters count m³, so theirs always are."""
    entry = await _start(hass, freezer)
    coordinator = entry.runtime_data.coordinator
    fit = coordinator.heating_cost_model.calibration()
    assert fit["sample_count"] == 4 * 48 and fit["distinct_dates"] == 4
    assert fit["heat_kw"] == pytest.approx(10, rel=0.01)
    gas = dashboard(coordinator)["gas"]
    assert gas["known"] and gas["missing"] is None
    assert gas["yesterday"] == pytest.approx(3 * 0.6 * 10 * 0.06, abs=0.02)
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert report["gas"]["missing"] is None and report["gas"]["sample_count"] == 192
    assert "sensor." not in str(report["gas"])
    # Reading the same history again adds nothing.
    assert await coordinator.async_catch_up() is None
    assert coordinator.heating_cost_model.calibration()["sample_count"] == 192


async def test_starting_again_ignores_gas_from_before(hass, hass_storage, freezer):
    entry = await _start(hass, freezer)
    coordinator = entry.runtime_data.coordinator
    await coordinator.async_reset_learning()
    await coordinator.async_catch_up()
    assert coordinator.heating_cost_model.calibration()["sample_count"] == 0


@pytest.mark.parametrize(("changes", "missing"), [
    ({"days": 1}, "days"),
    ({"gas": None}, "readings"),
    ({"price": "unavailable"}, "price"),
    # Gas that never changes with the heating says nothing about its cost.
    ({"gas": lambda day: _octopus(day) | {"charges": [
        row | {"consumption_kwh": 0.0} for row in _octopus(day)["charges"]]}}, "unclear"),
])
async def test_the_screen_says_what_is_missing(hass, hass_storage, freezer, changes, missing):
    entry = await _start(hass, freezer, **changes)
    gas = dashboard(entry.runtime_data.coordinator)["gas"]
    assert (gas["known"], gas["missing"]) == (False, missing)


async def test_heating_goes_on_when_gas_history_cannot_be_read(hass, hass_storage, freezer):
    with patch("custom_components.central_heating_controller.coordinator.half_hours", side_effect=ValueError):
        entry = await _start(hass, freezer)
    assert entry.runtime_data.coordinator.data.result.target_temperature is not None


def test_half_hours_are_read_in_kwh_from_any_octopus_sensor():
    day = dt_util.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    row = {"start": day, "end": day + HALF, "consumption": 1.0}
    later = day + timedelta(hours=1)
    kwh = {"unit_of_measurement": "kWh", "charges": [row]}
    assert [item["consumption_kwh"] for item in half_hours(kwh, later)] == [1.0]
    cubic = {"unit_of_measurement": "m³", "calorific_value": 39.5, "charges": [row]}
    assert half_hours(cubic, later)[0]["consumption_kwh"] == pytest.approx(11.22, abs=0.01)
    # Without a way to convert it, cubic metres are never taken for kWh.
    assert half_hours(cubic | {"calorific_value": None}, later) == []
    # The half hour that has only just ended may still be filling up.
    assert half_hours(kwh, later - timedelta(minutes=1)) == []
    for charges in (None, "x", [None, 3, {}, {"start": "x", "end": "y"}, row | {"consumption": "a"}]):
        assert half_hours(kwh | {"charges": charges}, later) == []


def test_recorded_demand_is_held_and_never_guessed():
    start = dt_util.utcnow()
    at = lambda minutes: start + timedelta(minutes=minutes)  # noqa: E731
    hours = recorded_demand([(at(0), 1.0), (at(15), 0.0), (at(45), None), (at(60), 0.5)])
    assert hours(at(0), at(30)) == pytest.approx(0.25)
    assert hours(at(60), at(90)) == pytest.approx(0.25)
    assert hours(at(30), at(60)) is None and hours(at(-10), at(20)) is None

"""Learning from what Home Assistant already recorded."""

from datetime import datetime, timedelta, timezone
from math import exp, sin
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.core import State

from custom_components.central_heating_controller.const import CONF_HEATING_ACTIVITY
from custom_components.central_heating_controller.models import PersistentState
from custom_components.central_heating_controller.replay import replay
from tests.test_coordinator import _set_baseline_states, _setup_coordinator
from tests.test_temperature_forecast import _forecast_config, _set_forecast_states

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def recorded():
    """Four days of a real-looking house, recorded only when a reading changes."""
    signals = {"indoor": [], "outdoor": [], "target": [], "demand": []}
    room, response = 18.0, 0.0
    for minute in range(4 * 24 * 60):
        at = START + timedelta(minutes=minute)
        hour = minute / 60 % 24
        outside = 6 + 3 * sin(minute / 230)
        target = 20.0 if 7 <= hour < 9 or 17 <= hour < 22 else 17.0
        demand = round(min(1.0, max(0.0, 0.9 * (target - room))), 2)
        response += (demand - response) * (1 - exp(-1 / 20))
        room += (2.6 * response - 0.07 * (room - outside)) / 60
        for name, value in (("indoor", round(room, 1)), ("outdoor", round(outside, 1)),
                            ("target", target), ("demand", demand)):
            if not signals[name] or signals[name][-1][1] != value:
                signals[name].append((at, value))
    return signals


def test_a_few_days_of_history_teach_it_the_house(recorded) -> None:
    end = START + timedelta(days=4)
    model, accuracy, outlook = replay(START, end, timezone.utc, modulating=True, **recorded)
    assert model.ready
    assert model.sample_count > 100
    metrics = accuracy.readiness_metrics(end)
    assert metrics["1h"]["count"] >= 24
    assert metrics["1h"]["mae_c"] < 0.2
    assert metrics["6h"]["mae_c"] < 0.4
    # The Learning chart has yesterday to show straight away.
    assert len(outlook.outlooks[(end - timedelta(days=1)).date()]) >= 40


def test_history_with_nothing_in_it_teaches_nothing(recorded) -> None:
    empty = dict.fromkeys(("indoor", "outdoor", "target", "demand"), [])
    model, accuracy, outlook = replay(START, START + timedelta(hours=3), timezone.utc, modulating=False, **empty)
    assert (model.sample_count, accuracy.sample_count, outlook.outlooks) == (0, 0, {})
    unknown = recorded | {"demand": []}
    model, _, _ = replay(START, START + timedelta(hours=6), timezone.utc, modulating=True, **unknown)
    assert not model.ready


@pytest.fixture
async def services(hass, monkeypatch):
    hass.data["test_coordinators"] = []
    monkeypatch.setattr(type(hass.services), "async_call", AsyncMock())
    yield
    for coordinator in hass.data["test_coordinators"]:
        await coordinator.async_shutdown()


async def _catch_up(hass, recorded, state=None, *, history=None):
    """Start a controller four days in, with those days in Home Assistant's history."""
    _set_baseline_states(hass)
    _set_forecast_states(hass)
    hass.states.async_set("sensor.demand", "0", {"unit_of_measurement": "%"})
    coordinator, _ = await _setup_coordinator(
        hass, data=_forecast_config() | {CONF_HEATING_ACTIVITY: "sensor.demand"}, state=state)
    now = START + timedelta(days=4)

    def states(entity, name, make):
        return [State(entity, *make(value), last_changed=at, last_reported=at, last_updated=at)
                for at, value in recorded[name]]

    climate, rows = [], sorted(
        [(at, "current_temperature", value) for at, value in recorded["indoor"]]
        + [(at, "temperature", value) for at, value in recorded["target"]], key=lambda row: row[0])
    attributes = {"unit_of_measurement": "°C"}
    for at, name, value in rows:
        attributes = attributes | {name: value}
        climate.append(State("climate.hallway", "heat", attributes, last_changed=at, last_reported=at, last_updated=at))
    found = {
        "climate.hallway": climate,
        "sensor.demand": states("sensor.demand", "demand", lambda v: (str(v * 100), {"unit_of_measurement": "%"})),
        "sensor.outdoor_temperature": states(
            "sensor.outdoor_temperature", "outdoor", lambda v: (str(v), {"unit_of_measurement": "°C"})),
    } if history is None else history
    module = "custom_components.central_heating_controller.coordinator"
    with (patch(f"{module}.async_recorded_states", AsyncMock(return_value=found)),
          patch(f"{module}.dt_util.utcnow", return_value=now)):
        await coordinator.async_catch_up()
    return coordinator


async def test_a_fresh_start_learns_from_recorded_history(hass, services, recorded):
    coordinator = await _catch_up(hass, recorded)
    assert coordinator.thermal_model.ready
    assert coordinator.forecast_accuracy.sample_count > 24
    # Costs and hours on for the last days are there straight away too.
    assert coordinator.history.day((START + timedelta(days=2)).date()).on_minutes > 60
    assert coordinator.persistent_state.thermal_model["rows"]
    assert coordinator.persistent_state.smart_control_proven is False


async def test_learning_that_was_reset_is_not_filled_from_before(hass, services, recorded):
    since = START + timedelta(days=4) - timedelta(hours=2)
    coordinator = await _catch_up(hass, recorded, PersistentState(learning_since=since))
    assert not coordinator.thermal_model.ready
    assert coordinator.forecast_accuracy.sample_count == 0


async def test_no_history_or_damaged_history_changes_nothing(hass, services, recorded, caplog):
    coordinator = await _catch_up(hass, recorded, history={})
    assert coordinator.history.days == {} or not coordinator.thermal_model.ready
    await _catch_up(hass, recorded, history={"climate.hallway": [None]})
    assert "Could not read past heating" in caplog.text

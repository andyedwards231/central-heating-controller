"""Tests for Central Heating Controller entities."""

from datetime import datetime, timezone
from dataclasses import replace
import json
import math
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.number import ATTR_MAX, ATTR_MIN, ATTR_STEP
from homeassistant.components.sensor import (
    ATTR_OPTIONS,
    ATTR_STATE_CLASS,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_TEMPERATURE,
    ATTR_UNIT_OF_MEASUREMENT,
    UnitOfTemperature,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.central_heating_controller.const import (
    CONF_ACTIVE_HVAC_MODE,
    CONF_ARRIVAL_TIME,
    CONF_CLIMATE,
    CONF_DESTINATION,
    CONF_DESTINATION_HOME_VALUE,
    CONF_ECO_TEMP,
    CONF_FALLBACK_MINUTES,
    CONF_HIGH_TEMP,
    CONF_HOME_ZONE,
    CONF_LOW_TEMP,
    CONF_MAX_WARMUP_MINUTES,
    CONF_PERSONS,
    DOMAIN,
)
from custom_components.central_heating_controller.models import ControllerStatus, PersistentState
from tests.conftest import set_period

ENTITY_KEYS = (
    "auto_mode",
    "controller_mode",
    "heat_blast",
    "high_temperature",
    "low_temperature",
    "eco_temperature",
    "fallback_warmup_minutes",
    "maximum_warmup_minutes",
    "status",
    "effective_target_temperature",
    "learned_heating_rate",
    "preheat_start_time",
)


def _entry() -> MockConfigEntry:
    """Return a fully configured controller entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title="Central Heating Controller",
        data={
            CONF_CLIMATE: "climate.hallway",
            CONF_PERSONS: ["person.andy"],
            CONF_HOME_ZONE: "zone.home",
            CONF_DESTINATION: "sensor.destination",
            CONF_ARRIVAL_TIME: "sensor.eta",
        },
        options={
            CONF_ACTIVE_HVAC_MODE: "heat",
            CONF_HIGH_TEMP: 20.0,
            CONF_LOW_TEMP: 17.0,
            CONF_ECO_TEMP: 14.0,
            CONF_FALLBACK_MINUTES: 60,
            CONF_MAX_WARMUP_MINUTES: 180,
            CONF_DESTINATION_HOME_VALUE: None,
        },
    )


def _set_states(
    hass,
    *,
    climate_overrides: dict | None = None,
    omitted_climate_attributes: set[str] | None = None,
    include_climate: bool = True,
) -> None:
    """Set a stable occupied-low controller snapshot."""
    climate_attributes = {
        "current_temperature": 16.0,
        ATTR_TEMPERATURE: 17.0,
        "hvac_action": "idle",
        "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE,
        "hvac_modes": ["off", "heat"],
        "min_temp": 7.0,
        "max_temp": 35.0,
        "target_temp_step": 0.5,
        ATTR_UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
    }
    climate_attributes.update(climate_overrides or {})
    for attribute in omitted_climate_attributes or set():
        climate_attributes.pop(attribute, None)
    if include_climate:
        hass.states.async_set("climate.hallway", "heat", climate_attributes)
    else:
        hass.states.async_remove("climate.hallway")
    hass.states.async_set(
        "zone.home",
        "1",
        {
            "latitude": 51.5,
            "longitude": -0.1,
            "radius": 100,
            "friendly_name": "Home",
        },
    )
    hass.states.async_set("person.andy", "home", {"latitude": 51.5, "longitude": -0.1})
    set_period(hass, "daytime")
    hass.states.async_set("sensor.destination", "work")
    hass.states.async_set("sensor.eta", "unknown")


@pytest.fixture
async def controller_factory(hass):
    """Return a factory for fully set up controller entries."""

    async def set_hvac_mode(call) -> None:
        state = hass.states.get("climate.hallway")
        assert state is not None
        hass.states.async_set(
            state.entity_id,
            call.data["hvac_mode"],
            state.attributes,
            context=call.context,
        )

    async def set_temperature(call) -> None:
        state = hass.states.get("climate.hallway")
        assert state is not None
        hass.states.async_set(
            state.entity_id,
            state.state,
            dict(state.attributes) | {ATTR_TEMPERATURE: call.data[ATTR_TEMPERATURE]},
            context=call.context,
        )

    hass.services.async_register("climate", "set_hvac_mode", set_hvac_mode)
    hass.services.async_register("climate", "set_temperature", set_temperature)

    entries = []
    with (
        patch(
            "custom_components.central_heating_controller.storage.ControllerStore.async_load",
            AsyncMock(return_value=PersistentState()),
        ),
        patch(
            "custom_components.central_heating_controller.storage.ControllerStore.async_save",
            AsyncMock(),
        ),
    ):

        async def setup(
            *,
            climate_overrides: dict | None = None,
            omitted_climate_attributes: set[str] | None = None,
            include_climate: bool = True,
        ):
            _set_states(
                hass,
                climate_overrides=climate_overrides,
                omitted_climate_attributes=omitted_climate_attributes,
                include_climate=include_climate,
            )
            entry = _entry()
            entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            entries.append(entry)
            return entry, entry.runtime_data.coordinator

        yield setup

        for entry in entries:
            if entry.state is ConfigEntryState.LOADED:
                await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
async def controller(controller_factory):
    """Set up the ordinary controller fixture."""
    return await controller_factory()


def _entity_id(hass, entry, platform: str, key: str) -> str:
    """Resolve one entity by its required stable unique ID."""
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}")
    assert entity_id is not None
    return entity_id


async def test_entities_share_one_service_device_and_stable_unique_ids(hass, controller) -> None:
    """All entities belong to one service device and keep exact unique IDs."""
    entry, _coordinator = controller
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)

    entries = [
        entity_registry.async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}")
        for platform, key in (
            ("switch", "auto_mode"),
            ("select", "controller_mode"),
            ("button", "heat_blast"),
            ("number", "high_temperature"),
            ("number", "low_temperature"),
            ("number", "eco_temperature"),
            ("number", "fallback_warmup_minutes"),
            ("number", "maximum_warmup_minutes"),
            ("sensor", "status"),
            ("sensor", "effective_target_temperature"),
            ("sensor", "learned_heating_rate"),
            ("sensor", "preheat_start_time"),
        )
    ]

    assert all(entries)
    registry_entries = [entity_registry.async_get(entity_id) for entity_id in entries]
    assert {item.unique_id for item in registry_entries if item is not None} == {
        f"{entry.entry_id}_{key}" for key in ENTITY_KEYS
    }
    assert len({item.device_id for item in registry_entries if item is not None}) == 1
    device = device_registry.async_get(next(iter(registry_entries)).device_id)
    assert device is not None
    assert device.name == "Central Heating Controller"
    assert device.identifiers == {(DOMAIN, entry.entry_id)}
    assert device.entry_type is dr.DeviceEntryType.SERVICE


async def test_early_start_switch_waits_for_learning_and_can_be_turned_off(hass, controller):
    entry, _ = controller
    readiness_id = _entity_id(hass, entry, "sensor", "smart_heating_readiness")
    control_id = _entity_id(hass, entry, "switch", "smart_heating_control")
    assert readiness_id == "sensor.central_heating_controller_smart_heating_readiness"
    assert control_id == "switch.central_heating_controller_smart_heating_control"
    assert hass.states.get(control_id).state == "on"
    readiness = hass.states.get(readiness_id)
    assert readiness.state == "learning"
    assert readiness.attributes["ready"] is False
    assert readiness.attributes["control_state"] == "fallback"
    assert readiness.attributes["checks"]
    await hass.services.async_call("switch", "turn_off", {"entity_id": control_id}, blocking=True)
    assert hass.states.get(control_id).state == "off"
    assert hass.states.get(readiness_id).attributes["control_state"] == "preview"
    await hass.services.async_call("switch", "turn_on", {"entity_id": control_id}, blocking=True)
    assert hass.states.get(control_id).state == "on"


async def test_entity_states_availability_classes_units_and_attributes(hass, controller) -> None:
    """Entities publish modern state metadata and omit absent status details."""
    entry, _coordinator = controller

    assert hass.states.get(_entity_id(hass, entry, "switch", "auto_mode")).state == "on"
    assert hass.states.get(_entity_id(hass, entry, "select", "controller_mode")).state == "auto"
    assert hass.states.get(_entity_id(hass, entry, "button", "heat_blast")).state != "unavailable"


    expected_numbers = {
        "high_temperature": ("20.0", UnitOfTemperature.CELSIUS, 7.0, 35.0, 0.5),
        "low_temperature": ("17.0", UnitOfTemperature.CELSIUS, 7.0, 35.0, 0.5),
        "eco_temperature": ("14.0", UnitOfTemperature.CELSIUS, 7.0, 35.0, 0.5),
        "fallback_warmup_minutes": ("60.0", "min", 5.0, 360.0, 5.0),
        "maximum_warmup_minutes": ("180.0", "min", 5.0, 360.0, 5.0),
    }
    for key, (value, unit, minimum, maximum, step) in expected_numbers.items():
        state = hass.states.get(_entity_id(hass, entry, "number", key))
        assert state is not None
        assert state.state == value
        assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == unit
        assert state.attributes[ATTR_MIN] == minimum
        assert state.attributes[ATTR_MAX] == maximum
        assert state.attributes[ATTR_STEP] == step

    status = hass.states.get(_entity_id(hass, entry, "sensor", "status"))
    assert status is not None
    assert status.state == ControllerStatus.LOW
    assert status.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert status.attributes[ATTR_OPTIONS] == [item.value for item in ControllerStatus]
    assert status.attributes["reason"] == "daytime"
    assert status.attributes["climate_entity"] == "climate.hallway"
    assert "schedule_entity" not in status.attributes
    assert status.attributes["current_temperature"] == 16.0
    assert status.attributes["effective_target_temperature"] == 17.0
    assert status.attributes["current_heating_demand_percent"] == 0.0
    for absent in (
        "learned_heating_rate",
        "manual_override",
        "arrival_time",
        "preheat_start_time",
    ):
        assert absent not in status.attributes

    target = hass.states.get(_entity_id(hass, entry, "sensor", "effective_target_temperature"))
    assert target is not None
    assert target.state == "17.0"
    assert target.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.TEMPERATURE
    assert target.attributes[ATTR_STATE_CLASS] == SensorStateClass.MEASUREMENT
    assert target.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTemperature.CELSIUS

    assert (
        hass.states.get(_entity_id(hass, entry, "sensor", "learned_heating_rate")).state
        == "unavailable"
    )
    assert (
        hass.states.get(_entity_id(hass, entry, "sensor", "preheat_start_time")).state
        == "unavailable"
    )


async def test_mode_select_boost_and_comfort_time_services(hass, controller) -> None:
    """The mode selector and each action reach the controller they name."""
    entry, coordinator = controller
    mode_entity = _entity_id(hass, entry, "select", "controller_mode")
    coordinator.async_set_controller_mode = AsyncMock()
    await hass.services.async_call("select", "select_option", {
        "entity_id": mode_entity, "option": "away"
    }, blocking=True)
    coordinator.async_set_controller_mode.assert_awaited_once_with("away")

    coordinator.async_start_blast = AsyncMock()
    await hass.services.async_call(DOMAIN, "boost", {"minutes": 30}, blocking=True)
    await hass.services.async_call(DOMAIN, "boost", {"entity_id": mode_entity}, blocking=True)
    assert [call.args for call in coordinator.async_start_blast.await_args_list] == [(30,), (60,)]
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, "boost", {"minutes": 0}, blocking=True)

    coordinator.async_update_comfort_times = AsyncMock()
    changes = {
        "weekly_schedule": {"monday": [{"start": "06:30", "end": "08:00"}]},
        "night_start": "23:00", "night_end": "07:00", "night_temperature": 16.0,
    }
    await hass.services.async_call(DOMAIN, "set_comfort_times", changes, blocking=True)
    coordinator.async_update_comfort_times.assert_awaited_once_with(changes)

    with pytest.raises(HomeAssistantError, match="entity_id must identify"):
        await hass.services.async_call(
            DOMAIN, "set_comfort_times",
            {"entity_id": "sensor.not_a_controller", **changes}, blocking=True,
        )

    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError, match="not loaded"):
        await hass.services.async_call(DOMAIN, "boost", {}, blocking=True)


async def test_comfort_times_are_checked_before_they_are_saved(hass, controller) -> None:
    """A bad change is refused in plain words and leaves the settings alone."""
    entry, coordinator = controller
    week = {"monday": [{"start": "06:30", "end": "08:00"}]}
    await coordinator.async_update_comfort_times(
        {"weekly_schedule": week, "night_temperature": 15.5, "comfort_temperature": 21.0})
    before = dict(entry.options)
    assert json.loads(before["smart_comfort_schedule"]) == week
    assert before["smart_night_temperature"] == 15.5
    assert before[CONF_HIGH_TEMP] == 21.0

    for changes, message in (
        ({"weekly_schedule": {"monday": [{"start": "18:00", "end": "17:00"}]}}, "can't overlap"),
        ({"weekly_schedule": {"monday": [{"start": "06:00", "end": "08:00"},
                                         {"start": "07:00", "end": "09:00"}]}}, "can't overlap"),
        ({"weekly_schedule": {"someday": []}}, "can't overlap"),
        ({"night_start": "7:00"}, "different start and end"),
        ({"night_start": "07:00", "night_end": "07:00"}, "different start and end"),
        ({"night_temperature": 22.0}, "Night can't be warmer than comfort"),
        ({"comfort_temperature": 16.0}, "Comfort can't be cooler than daytime"),
        ({"daytime_temperature": 60.0}, "can't be set to that temperature"),
        ({"daytime_temperature": 17.3}, "can't be set that finely"),
    ):
        with pytest.raises(HomeAssistantError, match=message):
            await coordinator.async_update_comfort_times(changes)
        assert dict(entry.options) == before


async def test_temperature_numbers_allow_thermostat_to_omit_target_step(
    hass, controller_factory
) -> None:
    """A thermostat without a target step offers half-degree controller settings."""
    entry, _coordinator = await controller_factory(omitted_climate_attributes={"target_temp_step"})

    for key in (CONF_HIGH_TEMP, CONF_LOW_TEMP, CONF_ECO_TEMP):
        state = hass.states.get(_entity_id(hass, entry, "number", key))
        assert state is not None
        assert state.state != "unavailable"
        assert state.attributes[ATTR_STEP] == 0.5


async def test_temperature_numbers_render_safely_when_climate_is_missing(
    hass, controller_factory
) -> None:
    """Missing thermostat state leaves safe unavailable setting entities."""
    entry, _coordinator = await controller_factory(include_climate=False)

    for key in (CONF_HIGH_TEMP, CONF_LOW_TEMP, CONF_ECO_TEMP):
        state = hass.states.get(_entity_id(hass, entry, "number", key))
        assert state is not None
        assert state.state == "unavailable"
        assert math.isfinite(state.attributes[ATTR_MIN])
        assert math.isfinite(state.attributes[ATTR_MAX])
        assert state.attributes[ATTR_MIN] <= 14.0
        assert state.attributes[ATTR_MAX] >= 20.0


@pytest.mark.parametrize(
    "climate_overrides",
    (
        {"min_temp": "cold"},
        {"max_temp": float("inf")},
        {"target_temp_step": "small"},
    ),
    ids=("malformed-minimum", "malformed-maximum", "malformed-step"),
)
async def test_temperature_numbers_render_safely_with_malformed_capabilities(
    hass, controller_factory, climate_overrides
) -> None:
    """Malformed thermostat capabilities never break number state publication."""
    entry, _coordinator = await controller_factory(climate_overrides=climate_overrides)

    for key in (CONF_HIGH_TEMP, CONF_LOW_TEMP, CONF_ECO_TEMP):
        state = hass.states.get(_entity_id(hass, entry, "number", key))
        assert state is not None
        assert state.state == "unavailable"
        assert math.isfinite(state.attributes[ATTR_MIN])
        assert math.isfinite(state.attributes[ATTR_MAX])
        assert state.attributes[ATTR_MIN] <= 14.0
        assert state.attributes[ATTR_MAX] >= 20.0


async def test_temperature_number_metadata_tracks_runtime_capability_transitions(
    hass, controller
) -> None:
    """Capability-only climate changes invalidate and restore number metadata."""
    entry, _coordinator = controller
    climate = hass.states.get("climate.hallway")
    assert climate is not None
    high_entity = _entity_id(hass, entry, "number", CONF_HIGH_TEMP)

    malformed_attributes = dict(climate.attributes) | {"min_temp": "cold"}
    hass.states.async_set(climate.entity_id, climate.state, malformed_attributes)
    await hass.async_block_till_done()

    malformed = hass.states.get(high_entity)
    assert malformed is not None
    assert malformed.state == "unavailable"
    assert malformed.attributes[ATTR_MIN] <= 14.0
    assert malformed.attributes[ATTR_MAX] >= 20.0

    restored_attributes = dict(climate.attributes) | {
        "min_temp": 50.0,
        "max_temp": 90.0,
        "target_temp_step": 1.0,
        ATTR_UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT,
    }
    hass.states.async_set(climate.entity_id, climate.state, restored_attributes)
    await hass.async_block_till_done()

    restored = hass.states.get(high_entity)
    assert restored is not None
    assert restored.state != "unavailable"
    assert restored.attributes[ATTR_MIN] == 10.0
    assert restored.attributes[ATTR_MAX] == 32.3
    assert restored.attributes[ATTR_STEP] == 1.0
    assert restored.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTemperature.CELSIUS

    invalid_unit_attributes = restored_attributes | {ATTR_UNIT_OF_MEASUREMENT: "degrees-ish"}
    hass.states.async_set(climate.entity_id, climate.state, invalid_unit_attributes)
    await hass.async_block_till_done()

    invalid_unit = hass.states.get(high_entity)
    assert invalid_unit is not None
    assert invalid_unit.state == "unavailable"
    assert invalid_unit.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTemperature.CELSIUS


async def test_invalid_thermostat_temperature_unit_is_never_published(
    hass, controller_factory
) -> None:
    """Malformed thermostat units make temperature controls safely unavailable."""
    entry, _coordinator = await controller_factory(
        climate_overrides={ATTR_UNIT_OF_MEASUREMENT: "degrees-ish"}
    )

    for key in (CONF_HIGH_TEMP, CONF_LOW_TEMP, CONF_ECO_TEMP):
        state = hass.states.get(_entity_id(hass, entry, "number", key))
        assert state is not None
        assert state.state == "unavailable"
        assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] != "degrees-ish"

    target = hass.states.get(_entity_id(hass, entry, "sensor", "effective_target_temperature"))
    assert target is not None
    assert target.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTemperature.CELSIUS


async def test_auto_and_heat_blast_services(hass, controller) -> None:
    """Auto immediately re-evaluates and Heat Blast remains safely pressable."""
    entry, coordinator = controller
    auto_entity = _entity_id(hass, entry, "switch", "auto_mode")
    blast_entity = _entity_id(hass, entry, "button", "heat_blast")
    status_entity = _entity_id(hass, entry, "sensor", "status")

    await hass.services.async_call("switch", "turn_off", {"entity_id": auto_entity}, blocking=True)
    await hass.async_block_till_done()
    assert coordinator.persistent_state.auto_mode is False
    assert hass.states.get(auto_entity).state == "off"
    assert hass.states.get(status_entity).state == ControllerStatus.OFF
    assert hass.states.get(blast_entity).state != "unavailable"

    await hass.services.async_call("button", "press", {"entity_id": blast_entity}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(status_entity).state == ControllerStatus.HEAT_BLAST

    await hass.services.async_call(DOMAIN, "stop_boost", {}, blocking=True)
    await hass.async_block_till_done()
    assert coordinator.persistent_state.blast_until is None
    assert hass.states.get(status_entity).state == ControllerStatus.OFF

    await hass.services.async_call("switch", "turn_on", {"entity_id": auto_entity}, blocking=True)
    await hass.async_block_till_done()
    assert coordinator.persistent_state.auto_mode is True
    assert hass.states.get(status_entity).state == ControllerStatus.LOW

    await hass.services.async_call("button", "press", {"entity_id": blast_entity}, blocking=True)
    await hass.async_block_till_done()
    assert coordinator.persistent_state.blast_until is not None
    assert hass.states.get(status_entity).state == ControllerStatus.HEAT_BLAST


async def test_all_number_services_delegate_to_shared_setting_update(hass, controller) -> None:
    """Every number writes its option through the coordinator validation boundary."""
    entry, coordinator = controller
    reload_entry = AsyncMock()
    original_update = coordinator.async_update_setting
    coordinator.async_update_setting = AsyncMock(wraps=original_update)
    changes = (
        (CONF_HIGH_TEMP, 21.0),
        (CONF_LOW_TEMP, 18.0),
        (CONF_ECO_TEMP, 15.0),
        (CONF_FALLBACK_MINUTES, 90),
        (CONF_MAX_WARMUP_MINUTES, 240),
    )

    with patch.object(type(hass.config_entries), "async_reload", reload_entry):
        for key, value in changes:
            await hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": _entity_id(hass, entry, "number", key), "value": value},
                blocking=True,
            )
            await hass.async_block_till_done()

    assert entry.options | {} == {
        CONF_ACTIVE_HVAC_MODE: "heat",
        CONF_HIGH_TEMP: 21.0,
        CONF_LOW_TEMP: 18.0,
        CONF_ECO_TEMP: 15.0,
        CONF_FALLBACK_MINUTES: 90,
        CONF_MAX_WARMUP_MINUTES: 240,
        CONF_DESTINATION_HOME_VALUE: None,
    }
    assert [call.args for call in coordinator.async_update_setting.await_args_list] == list(changes)


async def test_number_service_updates_without_replacing_entities(hass, controller) -> None:
    """Real services keep entities and the same coordinator while applying values."""
    entry, old_coordinator = controller
    low_entity = _entity_id(hass, entry, "number", CONF_LOW_TEMP)

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": low_entity, "value": 18.0},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.coordinator is old_coordinator
    assert entry.options[CONF_LOW_TEMP] == 18.0
    assert _entity_id(hass, entry, "number", CONF_LOW_TEMP) == low_entity
    assert hass.states.get(low_entity).state == "18.0"


async def test_half_degree_comfort_edits_keep_dashboard_entities_and_learning(hass, controller_factory):
    """Editing High in a Low period still publishes the value without any unload."""
    entry, coordinator = await controller_factory(omitted_climate_attributes={"target_temp_step"})
    high_entity = _entity_id(hass, entry, "number", CONF_HIGH_TEMP)
    status_entity = _entity_id(hass, entry, "sensor", "status")
    thermal_model = coordinator.thermal_model
    lost_entities = []
    def observe(event):
        if event.data.get("entity_id") in (high_entity, status_entity):
            state = event.data.get("new_state")
            if state is None or state.state == "unavailable":
                lost_entities.append(event.data["entity_id"])
    remove = hass.bus.async_listen("state_changed", observe)
    try:
        for value in (20.5, 21, 20.5, 20):
            await hass.services.async_call("number", "set_value",
                {"entity_id": high_entity, "value": value}, blocking=True)
            await hass.async_block_till_done()
            assert float(hass.states.get(high_entity).state) == value
            assert entry.runtime_data.coordinator is coordinator
            assert coordinator.thermal_model is thermal_model
            assert hass.states.get(status_entity).state == "low"
    finally:
        remove()
    assert lost_entities == []


async def test_source_changes_still_reload_after_runtime_temperature_edit(hass, controller):
    """The no-reload exemption cannot swallow later configuration/source changes."""
    entry, coordinator = controller
    await coordinator.async_update_setting(CONF_HIGH_TEMP, 20.5)
    await hass.async_block_till_done()
    reload_entry = AsyncMock()
    with patch.object(type(hass.config_entries), "async_reload", reload_entry):
        hass.config_entries.async_update_entry(entry, options=dict(entry.options) | {
            "outdoor_temperature_entity": "sensor.new_outdoor_sensor",
        })
        await hass.async_block_till_done()
    reload_entry.assert_awaited_once_with(entry.entry_id)


@pytest.mark.parametrize(
    ("key", "invalid_value"),
    (
        (CONF_HIGH_TEMP, 16.0),
        (CONF_LOW_TEMP, 21.0),
        (CONF_ECO_TEMP, 18.0),
        (CONF_FALLBACK_MINUTES, 185),
    ),
)
async def test_invalid_cross_number_values_raise_without_updating_options(
    hass, controller, key, invalid_value
) -> None:
    """Cross-value ordering errors surface and leave config options untouched."""
    entry, _coordinator = controller
    before = dict(entry.options)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": _entity_id(hass, entry, "number", key), "value": invalid_value},
            blocking=True,
        )

    assert entry.options == before


async def test_dynamic_sensor_availability_and_status_details(hass, controller) -> None:
    """Derived sensors follow coordinator trust, target, and timed-journey data."""
    entry, coordinator = controller
    status_id = _entity_id(hass, entry, "sensor", "status")
    target_id = _entity_id(hass, entry, "sensor", "effective_target_temperature")
    rate_id = _entity_id(hass, entry, "sensor", "learned_heating_rate")
    preheat_id = _entity_id(hass, entry, "sensor", "preheat_start_time")
    arrival = datetime(2026, 6, 28, 19, 0, tzinfo=timezone.utc)
    start = datetime(2026, 6, 28, 18, 0, tzinfo=timezone.utc)

    data = coordinator.data
    coordinator.persistent_state.manual_override_target = 18.5
    coordinator.async_set_updated_data(
        type(data)(
            result=type(data.result)(
                ControllerStatus.MANUAL_OVERRIDE,
                18.5,
                None,
                "external_target_preserved",
            ),
            current_temperature=16.5,
            learned_rate=1.25,
            learned_trusted=True,
            arrival_time=arrival,
            preheat_start_time=start,
            warmup_minutes=60,
        )
    )
    await hass.async_block_till_done()

    status = hass.states.get(status_id)
    assert status is not None
    assert status.state == ControllerStatus.MANUAL_OVERRIDE
    assert status.attributes["manual_override"] is True
    assert status.attributes["learned_heating_rate"] == 1.25
    assert status.attributes["arrival_time"] == arrival
    assert status.attributes["preheat_start_time"] == start
    assert hass.states.get(target_id).state == "18.5"
    assert hass.states.get(rate_id).state == "1.25"
    assert hass.states.get(rate_id).attributes[ATTR_STATE_CLASS] == SensorStateClass.MEASUREMENT
    assert hass.states.get(rate_id).attributes[ATTR_UNIT_OF_MEASUREMENT] == "°C/h"
    assert hass.states.get(preheat_id).state == start.isoformat()
    assert hass.states.get(preheat_id).attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.TIMESTAMP

    coordinator.async_set_updated_data(
        type(data)(
            result=type(data.result)(
                ControllerStatus.OFF,
                None,
                "off",
                "auto_mode_off",
            ),
            current_temperature=None,
            learned_rate=1.25,
            learned_trusted=False,
            arrival_time=None,
            preheat_start_time=None,
            warmup_minutes=60,
        )
    )
    await hass.async_block_till_done()

    assert hass.states.get(target_id).state == "unavailable"
    assert hass.states.get(rate_id).state == "unavailable"
    assert hass.states.get(preheat_id).state == "unavailable"
    assert "learned_heating_rate" not in hass.states.get(status_id).attributes


def test_entity_translations_are_complete_and_aligned() -> None:
    """Source and English translations expose identical modern entity keys."""
    strings = json.loads(
        Path("custom_components/central_heating_controller/strings.json").read_text()
    )
    english = json.loads(
        Path("custom_components/central_heating_controller/translations/en.json").read_text()
    )

    assert strings["entity"] == english["entity"]
    assert set(strings["entity"]) == {"switch", "button", "number", "sensor", "select"}
    assert set(strings["entity"]["sensor"]["status"]["state"]) == {
        item.value for item in ControllerStatus
    }


async def test_default_entity_ids_match_documented_dashboard_entities(hass, controller) -> None:
    """Fresh installations expose the IDs used by the bundled card and README."""
    entry, _ = controller
    for platform, keys in (
        ("number", (CONF_FALLBACK_MINUTES, CONF_MAX_WARMUP_MINUTES)),
        ("sensor", ("preheat_start_time",)),
    ):
        for key in keys:
            assert _entity_id(hass, entry, platform, key) == f"{platform}.{DOMAIN}_{key}"


async def test_cost_sensor_keeps_learning_diagnostics_visible_without_a_cost(hass, controller) -> None:
    """An unknown estimate remains available so Home Assistant publishes diagnostics."""
    entry, coordinator = controller
    entity_id = _entity_id(hass, entry, "sensor", "predicted_heating_cost_today")
    calibration = {
        "reason": "insufficient_samples",
        "sample_count": 0,
        "observation_count": 12,
        "first_observation": "2026-10-23T08:00:00+00:00",
        "last_observation": "2026-10-23T09:00:00+00:00",
    }
    coordinator.async_set_updated_data(replace(coordinator.data, heating_cost={
        "today": {"cost_gbp": None, "reason": "insufficient_samples", "calibration": calibration}
    }))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "unknown"
    assert state.attributes["reason"] == "insufficient_samples"
    assert state.attributes["calibration"] == calibration


async def test_auto_switch_can_be_turned_off_while_thermostat_unavailable(
    hass, controller_factory
) -> None:
    """Users can disable control before a missing thermostat returns."""
    entry, coordinator = await controller_factory(include_climate=False)
    entity_id = _entity_id(hass, entry, "switch", "auto_mode")
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": entity_id}, blocking=True,
    )
    await hass.async_block_till_done()
    assert coordinator.persistent_state.auto_mode is False
    assert hass.states.get(entity_id).state == "off"

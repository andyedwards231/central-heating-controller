"""Tests for controller persistence and coordination."""

import asyncio
from datetime import datetime, timedelta, timezone
import math
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import ATTR_LATITUDE, ATTR_LONGITUDE, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, CoreState, EVENT_HOMEASSISTANT_STARTED
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.central_heating_controller import (
    async_remove_entry,
    async_setup_entry,
    async_unload_entry,
    async_update_listener,
)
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
    OPT_RESET_LEARNING_REQUESTED,
)
from custom_components.central_heating_controller.coordinator import ControllerCoordinator
from custom_components.central_heating_controller.models import (
    ControllerRuntimeData,
    ControllerStatus,
    PersistentState,
)
from custom_components.central_heating_controller.storage import ControllerStore
from tests.conftest import set_period


NOW = datetime(2026, 6, 28, 17, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def service_call_mock(hass, monkeypatch) -> AsyncMock:
    """Replace the slotted service registry method for each test."""
    service_call = AsyncMock()
    monkeypatch.setattr(type(hass.services), "async_call", service_call)
    return service_call


@pytest.fixture(autouse=True)
async def cleanup_coordinators(hass):
    """Shut down coordinators created directly by unit-style tests."""
    hass.data["test_coordinators"] = []
    yield
    for coordinator in hass.data["test_coordinators"]:
        await coordinator.async_shutdown()


def _entry(*, data: dict | None = None, options: dict | None = None) -> MockConfigEntry:
    """Return a fully configured test entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={
            CONF_CLIMATE: "climate.hallway",
            CONF_PERSONS: ["person.andy", "person.alex"],
            CONF_HOME_ZONE: "zone.home",
            CONF_DESTINATION: "sensor.destination",
            CONF_ARRIVAL_TIME: "sensor.eta",
        }
        | (data or {}),
        options={
            CONF_ACTIVE_HVAC_MODE: "heat",
            CONF_HIGH_TEMP: 20.0,
            CONF_LOW_TEMP: 17.0,
            CONF_ECO_TEMP: 14.0,
            CONF_FALLBACK_MINUTES: 60,
            CONF_MAX_WARMUP_MINUTES: 180,
            CONF_DESTINATION_HOME_VALUE: None,
        }
        | (options or {}),
    )


def _set_baseline_states(hass) -> None:
    """Populate ordinary occupied-low input states."""
    hass.states.async_set(
        "climate.hallway",
        "off",
        {"current_temperature": 16.0, "temperature": 15.0, "hvac_action": "idle"},
    )
    hass.states.async_set(
        "zone.home",
        "1",
        {ATTR_LATITUDE: 51.5, ATTR_LONGITUDE: -0.1, "radius": 100, "friendly_name": "Home"},
    )
    hass.states.async_set("person.andy", "home", {ATTR_LATITUDE: 51.5, ATTR_LONGITUDE: -0.1})
    hass.states.async_set("person.alex", "not_home")
    set_period(hass, "daytime")
    hass.states.async_set("sensor.destination", "work")
    hass.states.async_set("sensor.eta", "unknown")


async def _setup_coordinator(
    hass, *, data=None, state: PersistentState | None = None, options=None
):
    """Create a coordinator with deterministic storage and service calls."""
    entry = _entry(data=data, options=options)
    entry.add_to_hass(hass)
    coordinator = ControllerCoordinator(hass, entry)
    coordinator.store.async_load = AsyncMock(return_value=state or PersistentState())
    coordinator.store.async_save = AsyncMock()
    with (
        patch(
            "custom_components.central_heating_controller.coordinator.dt_util.utcnow",
            return_value=NOW,
        ),
        patch.object(
            coordinator,
            "async_config_entry_first_refresh",
            side_effect=coordinator.async_refresh,
        ),
    ):
        await coordinator.async_setup()
    hass.data["test_coordinators"].append(coordinator)
    return coordinator, entry


async def test_storage_round_trip_serializes_only_persistent_fields(hass) -> None:
    """Valid state round-trips through Home Assistant storage."""
    store = ControllerStore(hass, "entry-1")
    state = PersistentState(
        auto_mode=False,
        blast_until=datetime(2026, 6, 28, 18, 0, tzinfo=timezone(timedelta(hours=1))),
        manual_override_target=18.5,
        manual_override_fingerprint=(True, None, "home", 17.0),
        learned_rate=1.25,
        learned_sample_count=4,
    )
    save = AsyncMock()
    store._store.async_save = save

    await store.async_save(state)

    assert save.await_args.args[0] == {
        "forced_away": False, "away_seen_absent": [], "away_selected_at": None,
        "auto_mode": False,
        "early_start": True,
        "early_start_proven": False,
        "blast_until": "2026-06-28T17:00:00+00:00",
        "blast_target": None,
        "manual_override_target": 18.5,
        "manual_override_fingerprint": [True, None, "home", 17.0],
        "learned_rate": 1.25,
        "learned_sample_count": 4,
        "thermal_model": {},
        "forecast_accuracy": {},
        "heating_cost": {},
        "history": {},
        "learning_since": None,
    }
    assert "pending_target" not in save.await_args.args[0]


async def test_storage_load_validates_fields_independently(hass) -> None:
    """One corrupt field does not discard other valid stored values."""
    store = ControllerStore(hass, "entry-1")
    store._store.async_load = AsyncMock(
        return_value={
            "auto_mode": "yes",
            "blast_until": "2026-06-28T18:00:00+01:00",
            "manual_override_target": math.inf,
            "manual_override_fingerprint": [True, {"not": "primitive"}],
            "learned_rate": 1.5,
            "learned_sample_count": 3,
        }
    )

    state = await store.async_load()

    assert state == PersistentState(
        auto_mode=True,
        blast_until=datetime(2026, 6, 28, 17, 0, tzinfo=timezone.utc),
        manual_override_target=None,
        manual_override_fingerprint=None,
        learned_rate=1.5,
        learned_sample_count=3,
    )


@pytest.mark.parametrize(
    "stored",
    [
        None,
        [],
        {"learned_rate": 1.0, "learned_sample_count": 0},
        {"learned_rate": None, "learned_sample_count": 2},
        {"learned_rate": 11.0, "learned_sample_count": 2},
        {"learned_rate": True, "learned_sample_count": 2},
        {"learned_rate": 1.0, "learned_sample_count": True},
        {"blast_until": "2026-06-28T17:00:00"},
    ],
)
async def test_storage_corrupt_data_never_raises(hass, stored) -> None:
    """Malformed storage safely falls back to defaults."""
    store = ControllerStore(hass, "entry-1")
    store._store.async_load = AsyncMock(return_value=stored)

    state = await store.async_load()

    assert state == PersistentState()


async def test_storage_logs_safe_corruption_context(hass, caplog) -> None:
    """Storage corruption is observable without logging stored contents."""
    store = ControllerStore(hass, "entry-1")
    caplog.set_level("DEBUG", logger="custom_components.central_heating_controller.storage")
    store._store.async_load = AsyncMock(return_value=None)
    assert await store.async_load() == PersistentState()
    assert caplog.text == ""

    store._store.async_load = AsyncMock(side_effect=RuntimeError("private raw payload"))

    assert await store.async_load() == PersistentState()
    assert "private raw payload" not in caplog.text
    assert "load" in caplog.text.lower()

    caplog.clear()
    store._store.async_load = AsyncMock(return_value=["private raw payload"])
    assert await store.async_load() == PersistentState()
    assert "private raw payload" not in caplog.text
    assert "root" in caplog.text.lower()

    caplog.clear()
    store._store.async_load = AsyncMock(
        return_value={"auto_mode": "private raw payload", "blast_until": "not-a-date"}
    )
    assert await store.async_load() == PersistentState()
    assert "private raw payload" not in caplog.text
    assert "auto_mode" in caplog.text
    assert "blast_until" in caplog.text


async def test_occupied_schedule_high_commands_mode_then_temperature(hass) -> None:
    """An occupied schedule-high snapshot commands exact climate services in order."""
    _set_baseline_states(hass)
    set_period(hass, "comfort")

    coordinator, _ = await _setup_coordinator(hass)

    assert coordinator.data.status is ControllerStatus.HIGH
    assert [call.args for call in hass.services.async_call.await_args_list] == [
        ("climate", "set_hvac_mode", {"entity_id": "climate.hallway", "hvac_mode": "heat"}),
        ("climate", "set_temperature", {"entity_id": "climate.hallway", "temperature": 20.0}),
    ]
    assert all(
        call.kwargs["blocking"] is True and isinstance(call.kwargs["context"], Context)
        for call in hass.services.async_call.await_args_list
    )


@pytest.mark.parametrize(
    ("person_state", "period", "destination", "eta", "expected"),
    [
        ("home", "daytime", "work", "unknown", ControllerStatus.LOW),
        ("not_home", "comfort", "work", "unknown", ControllerStatus.AWAY),
        ("not_home", "comfort", "home", "2026-06-28T19:00:00+00:00", ControllerStatus.AWAY),
        ("not_home", "comfort", "home", "2026-06-28T17:30:00+00:00", ControllerStatus.PREHEATING),
        ("not_home", "comfort", "home", "malformed", ControllerStatus.AWAY),
        ("not_home", "comfort", "work", "malformed", ControllerStatus.AWAY),
        ("home", "night", "work", "unknown", ControllerStatus.LOW),
    ],
)
async def test_snapshot_policy_states(
    hass, person_state, period, destination, eta, expected
) -> None:
    """Snapshot inputs produce low, away, and timed travel policy states."""
    _set_baseline_states(hass)
    hass.states.async_set("person.andy", person_state)
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    set_period(hass, period)
    hass.states.async_set("sensor.destination", destination)
    hass.states.async_set("sensor.eta", eta)

    coordinator, _ = await _setup_coordinator(hass)

    assert coordinator.data.status is expected


async def test_occupancy_conservative_and_coordinate_containment(hass) -> None:
    """Unknown people are conservative, while usable coordinates establish home."""
    _set_baseline_states(hass)
    hass.states.async_set("person.andy", STATE_UNKNOWN)
    hass.states.async_set("person.alex", STATE_UNAVAILABLE)
    coordinator, _ = await _setup_coordinator(hass)
    assert coordinator.data.status is ControllerStatus.LOW

    hass.states.async_set("person.andy", "not_home", {ATTR_LATITUDE: 51.5, ATTR_LONGITUDE: -0.1})
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    await coordinator.async_refresh()
    assert coordinator.data.status is ControllerStatus.LOW

    hass.states.async_remove("zone.home")
    await coordinator.async_refresh()
    assert coordinator.data.status is ControllerStatus.LOW


async def test_one_valid_away_person_with_unknown_person_is_away(hass) -> None:
    """At least one usable away person makes all-nonhome occupancy unoccupied."""
    _set_baseline_states(hass)
    hass.states.async_set("person.andy", "work")
    hass.states.async_set("person.alex", STATE_UNKNOWN)

    coordinator, _ = await _setup_coordinator(hass)

    assert coordinator.data.status is ControllerStatus.AWAY


async def test_unavailable_climate_publishes_without_commands(hass) -> None:
    """A missing or unavailable thermostat publishes Unavailable and does nothing."""
    _set_baseline_states(hass)
    hass.states.async_set("climate.hallway", STATE_UNAVAILABLE)

    coordinator, _ = await _setup_coordinator(hass)

    assert coordinator.data.status is ControllerStatus.UNAVAILABLE
    hass.services.async_call.assert_not_awaited()


@pytest.mark.parametrize(
    ("missing_entities", "person_state", "destination", "expected"),
    [
        (("zone.home",), "work", "work", ControllerStatus.HIGH),
        (("person.andy", "person.alex"), "work", "work", ControllerStatus.HIGH),
        (("sensor.destination",), "work", "home", ControllerStatus.AWAY),
    ],
)
async def test_missing_input_fallbacks(
    hass, missing_entities, person_state, destination, expected
) -> None:
    """Missing inputs use the precise conservative control fallback."""
    _set_baseline_states(hass)
    set_period(hass, "comfort")
    hass.states.async_set("person.andy", person_state)
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    hass.states.async_set("sensor.destination", destination)
    hass.states.async_set("sensor.eta", "2026-06-28T17:30:00+00:00")
    for entity_id in missing_entities:
        hass.states.async_remove(entity_id)

    coordinator, _ = await _setup_coordinator(hass)

    assert coordinator.data.status is expected


async def test_missing_climate_commands_nothing_and_reports_unavailable(hass) -> None:
    """A removed thermostat is unavailable and never receives commands."""
    _set_baseline_states(hass)
    hass.states.async_remove("climate.hallway")

    coordinator, _ = await _setup_coordinator(hass)

    assert coordinator.data.status is ControllerStatus.UNAVAILABLE
    hass.services.async_call.assert_not_awaited()


async def test_missing_entity_issues_are_created_and_deleted_without_ids(hass) -> None:
    """Repairs identify human input labels and disappear when inputs recover."""
    _set_baseline_states(hass)
    for entity_id in (
        "climate.hallway",
        "person.andy",
        "zone.home",
        "sensor.destination",
        "sensor.eta",
    ):
        hass.states.async_remove(entity_id)

    coordinator, entry = await _setup_coordinator(hass)
    registry = ir.async_get(hass)
    expected_keys = {
        CONF_CLIMATE,
        CONF_PERSONS,
        CONF_HOME_ZONE,
        CONF_DESTINATION,
        CONF_ARRIVAL_TIME,
    }

    for key in expected_keys:
        issue = registry.async_get_issue(DOMAIN, f"{entry.entry_id}_{key}")
        assert issue is not None
        assert issue.severity is ir.IssueSeverity.WARNING
        assert issue.is_fixable is False
        assert issue.translation_key == "missing_entity"
        assert issue.translation_placeholders is not None
        placeholders = repr(issue.translation_placeholders)
        assert "climate.hallway" not in placeholders
        assert "person.andy" not in placeholders
        assert "sensor.destination" not in placeholders
        assert "sensor.eta" not in placeholders

    _set_baseline_states(hass)
    await coordinator.async_refresh()

    for key in expected_keys:
        assert registry.async_get_issue(DOMAIN, f"{entry.entry_id}_{key}") is None


async def test_unconfigured_arrival_entity_never_creates_issue(hass) -> None:
    """An omitted optional ETA input is not treated as a broken entity."""
    _set_baseline_states(hass)
    hass.states.async_set("person.andy", "work")
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    hass.states.async_set("sensor.destination", "home")
    data = {CONF_ARRIVAL_TIME: None}

    coordinator, entry = await _setup_coordinator(hass, data=data)

    assert coordinator.data.status is ControllerStatus.PREHEATING
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"{entry.entry_id}_{CONF_ARRIVAL_TIME}"
        )
        is None
    )


async def test_configured_missing_arrival_disables_preheat_and_creates_issue(hass) -> None:
    """A removed configured ETA disables travel preheat until it is restored."""
    _set_baseline_states(hass)
    hass.states.async_set("person.andy", "work")
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    hass.states.async_set("sensor.destination", "home")
    hass.states.async_remove("sensor.eta")

    coordinator, entry = await _setup_coordinator(hass)

    assert coordinator.data.status is ControllerStatus.AWAY
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"{entry.entry_id}_{CONF_ARRIVAL_TIME}"
        )
        is not None
    )


@pytest.mark.parametrize(
    "eta_state",
    [STATE_UNKNOWN, STATE_UNAVAILABLE, "malformed", "", NOW.isoformat(),
     (NOW - timedelta(minutes=1)).isoformat()],
)
async def test_configured_existing_invalid_arrival_blocks_preheat(
    hass, eta_state
) -> None:
    """An existing ETA entity needs a valid future arrival to permit preheating."""
    _set_baseline_states(hass)
    hass.states.async_set("person.andy", "work")
    hass.states.async_set("person.alex", STATE_UNKNOWN)
    hass.states.async_set("sensor.destination", "home")
    hass.states.async_set("sensor.eta", eta_state)

    coordinator, entry = await _setup_coordinator(hass)

    assert coordinator.data.status is ControllerStatus.AWAY
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"{entry.entry_id}_{CONF_ARRIVAL_TIME}"
        )
        is None
    )


async def test_empty_person_collection_is_conservatively_occupied_and_repaired(hass) -> None:
    """Legacy empty people config follows schedule and reports the broken input."""
    _set_baseline_states(hass)
    set_period(hass, "comfort")
    hass.states.async_set("sensor.destination", "work")

    coordinator, entry = await _setup_coordinator(hass, data={CONF_PERSONS: []})

    assert coordinator.data.status is ControllerStatus.HIGH
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"{entry.entry_id}_{CONF_PERSONS}"
        )
        is not None
    )


async def test_restored_entity_event_resolves_issue_and_refreshes_policy(hass) -> None:
    """Restoring a subscribed input automatically repairs and re-evaluates."""
    _set_baseline_states(hass)
    hass.states.async_remove("zone.home")
    hass.states.async_set("person.andy", "work")
    hass.states.async_set("person.alex", "work")
    hass.states.async_set("sensor.destination", "work")
    coordinator, entry = await _setup_coordinator(hass)
    registry = ir.async_get(hass)
    issue_id = f"{entry.entry_id}_{CONF_HOME_ZONE}"
    assert coordinator.data.status is ControllerStatus.LOW
    assert registry.async_get_issue(DOMAIN, issue_id) is not None

    hass.states.async_set("zone.home", "0", {ATTR_LATITUDE: 51.5, ATTR_LONGITUDE: -0.1, "radius": 100})
    await hass.async_block_till_done()

    assert coordinator.data.status is ControllerStatus.AWAY
    assert registry.async_get_issue(DOMAIN, issue_id) is None


async def test_reconfigured_entity_resolves_existing_issue(hass) -> None:
    """Pointing a broken config key at a valid entity removes its repair issue."""
    _set_baseline_states(hass)
    hass.states.async_remove("sensor.destination")
    hass.states.async_set("sensor.replacement", "work")
    coordinator, entry = await _setup_coordinator(hass)
    registry = ir.async_get(hass)
    issue_id = f"{entry.entry_id}_{CONF_DESTINATION}"
    assert registry.async_get_issue(DOMAIN, issue_id) is not None

    hass.config_entries.async_update_entry(
        entry,
        options=dict(entry.options) | {CONF_DESTINATION: "sensor.replacement"},
    )
    await coordinator.async_refresh()

    assert registry.async_get_issue(DOMAIN, issue_id) is None


async def test_entry_removal_deletes_all_repair_issues(hass) -> None:
    """Removing a config entry leaves no orphaned repair notifications."""
    _set_baseline_states(hass)
    for entity_id in (
        "climate.hallway",
        "person.andy",
        "zone.home",
        "sensor.destination",
        "sensor.eta",
    ):
        hass.states.async_remove(entity_id)
    _, entry = await _setup_coordinator(hass)
    registry = ir.async_get(hass)
    issue_ids = {
        f"{entry.entry_id}_{key}"
        for key in (
            CONF_CLIMATE,
            CONF_PERSONS,
            CONF_HOME_ZONE,
            CONF_DESTINATION,
            CONF_ARRIVAL_TIME,
        )
    }
    assert all(registry.async_get_issue(DOMAIN, issue_id) for issue_id in issue_ids)

    await async_remove_entry(hass, entry)

    assert all(
        registry.async_get_issue(DOMAIN, issue_id) is None for issue_id in issue_ids
    )


async def test_redundant_commands_are_suppressed_independently(hass) -> None:
    """Already-correct mode and target each suppress their corresponding service."""
    _set_baseline_states(hass)
    hass.states.async_set(
        "climate.hallway",
        "heat",
        {"current_temperature": 16.0, "temperature": 17.0, "hvac_action": "idle"},
    )
    coordinator, _ = await _setup_coordinator(hass)
    hass.services.async_call.assert_not_awaited()

    hass.states.async_set(
        "climate.hallway",
        "off",
        {"current_temperature": 16.0, "temperature": 17.0, "hvac_action": "idle"},
    )
    await coordinator.async_refresh()
    assert hass.services.async_call.await_args_list[-1].args == (
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.hallway", "hvac_mode": "heat"},
    )


async def test_service_failure_clears_pending_and_retries(hass, freezer) -> None:
    """A failed service is contained and is attempted again on the next refresh."""
    freezer.move_to(NOW)
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    freezer.tick(11)
    hass.services.async_call.reset_mock()
    hass.services.async_call.side_effect = HomeAssistantError("offline")

    await coordinator.async_refresh()
    await coordinator.async_refresh()

    # A rejected mode must not be followed by a setpoint write in the old mode.
    assert hass.services.async_call.await_count == 2
    assert all(call.args[1] == "set_hvac_mode" for call in hass.services.async_call.await_args_list)
    failed_context_ids = {
        call.kwargs["context"].id for call in hass.services.async_call.await_args_list
    }
    assert failed_context_ids.isdisjoint(
        record.context.id for record in coordinator._hvac_command_records
    )
    assert failed_context_ids.isdisjoint(
        record.context.id for record in coordinator._target_command_records
    )


async def test_blast_auto_and_expiry_actions(hass) -> None:
    """A boost restarts, works with heating off, and clears itself when it ends."""
    _set_baseline_states(hass)
    climate = hass.states.get("climate.hallway")
    hass.states.async_set("climate.hallway", climate.state, dict(climate.attributes) | {
        "min_temp": 5, "max_temp": 30, "target_temp_step": 0.5,
        "supported_features": 1, "hvac_modes": ["off", "heat"]})
    coordinator, _ = await _setup_coordinator(hass)

    with patch(
        "custom_components.central_heating_controller.coordinator.dt_util.utcnow",
        return_value=NOW,
    ):
        await coordinator.async_start_blast()
    first = coordinator.persistent_state.blast_until
    with patch(
        "custom_components.central_heating_controller.coordinator.dt_util.utcnow",
        return_value=NOW + timedelta(minutes=5),
    ):
        await coordinator.async_start_blast()
        assert coordinator.persistent_state.blast_until > first
        await coordinator.async_refresh()
        assert coordinator.data.status is ControllerStatus.HEAT_BLAST
        assert coordinator.data.result.target_temperature == 21.0
    with patch(
        "custom_components.central_heating_controller.coordinator.dt_util.utcnow",
        return_value=NOW + timedelta(hours=2),
    ):
        await coordinator.async_refresh()

    assert coordinator.persistent_state.blast_until is None
    await coordinator.async_set_auto_mode(False)
    assert coordinator.data.status is ControllerStatus.OFF
    await coordinator.async_start_blast(30)
    assert coordinator.data.status is ControllerStatus.HEAT_BLAST
    assert coordinator.data.result.hvac_mode == "heat"
    await coordinator.async_stop_blast()
    assert coordinator.data.status is ControllerStatus.OFF
    for minutes in (0, 241, True, "60"):
        with pytest.raises(HomeAssistantError):
            await coordinator.async_start_blast(minutes)


async def test_learning_accepts_sample_and_persists(hass, freezer) -> None:
    """Thermal observations persist without updating the archived rate learner."""
    from tests.test_temperature_forecast import _forecast_config, _set_forecast_states
    freezer.move_to(NOW)
    _set_baseline_states(hass)
    _set_forecast_states(hass)
    hass.states.async_set(
        "climate.hallway",
        "heat",
        {"current_temperature": 16.0, "temperature": 20.0, "hvac_action": "heating"},
    )
    coordinator, _ = await _setup_coordinator(hass, data=_forecast_config(),
        state=PersistentState(learned_rate=1.25, learned_sample_count=4))
    coordinator.store.async_save.reset_mock()
    freezer.move_to(NOW + timedelta(minutes=30))
    hass.states.async_set(
        "climate.hallway",
        "heat",
        {"current_temperature": 16.5, "temperature": 20.0, "hvac_action": "heating"},
    )

    with patch(
        "custom_components.central_heating_controller.coordinator.dt_util.utcnow",
        return_value=NOW + timedelta(minutes=30),
    ):
        await coordinator.async_refresh()

    assert coordinator.thermal_model.sample_count >= 1
    assert coordinator.persistent_state.thermal_model["rows"]
    assert coordinator.persistent_state.learned_rate == 1.25
    assert coordinator.persistent_state.learned_sample_count == 4
    coordinator.store.async_save.assert_awaited()


async def test_reset_marker_and_explicit_reset(hass) -> None:
    """Setup consumes the reset marker before listeners and explicit reset persists."""
    _set_baseline_states(hass)
    options = {OPT_RESET_LEARNING_REQUESTED: True}
    coordinator, entry = await _setup_coordinator(
        hass, state=PersistentState(learned_rate=1.0, learned_sample_count=3), options=options
    )

    assert OPT_RESET_LEARNING_REQUESTED not in entry.options
    assert coordinator.persistent_state.learned_rate is None
    coordinator.persistent_state.learned_rate = 2.0
    coordinator.persistent_state.learned_sample_count = 4
    await coordinator.async_reset_learning()
    assert coordinator.persistent_state.learned_rate is None
    assert coordinator.persistent_state.learned_sample_count == 0


async def test_shutdown_removes_all_state_listeners(hass) -> None:
    """Coordinator shutdown invokes every event unsubscribe callback."""
    _set_baseline_states(hass)
    unsubs = [Mock() for _ in range(8)]
    with patch(
        "custom_components.central_heating_controller.coordinator.async_track_state_change_event",
        side_effect=unsubs,
    ) as track:
        coordinator, _ = await _setup_coordinator(hass)
        await coordinator.async_shutdown()

    assert track.call_count == 6
    for unsub in unsubs[:6]:
        unsub.assert_called_once_with()


async def test_auto_off_commands_only_hvac_off(hass) -> None:
    """Strict Off never accompanies its HVAC command with a target write."""
    _set_baseline_states(hass)
    hass.states.async_set(
        "climate.hallway",
        "heat",
        {"current_temperature": 16.0, "temperature": 17.0, "hvac_action": "idle"},
    )
    coordinator, _ = await _setup_coordinator(hass)
    hass.services.async_call.reset_mock()

    await coordinator.async_set_auto_mode(False)

    assert [call.args for call in hass.services.async_call.await_args_list] == [
        ("climate", "set_hvac_mode", {"entity_id": "climate.hallway", "hvac_mode": "off"})
    ]
    assert isinstance(hass.services.async_call.await_args.kwargs["context"], Context)


async def test_update_setting_uses_shared_capability_validation(hass) -> None:
    """Runtime settings use config-flow range, ordering, and step validation."""
    from homeassistant.components.climate import ClimateEntityFeature

    _set_baseline_states(hass)
    hass.states.async_set(
        "climate.hallway",
        "heat",
        {
            "current_temperature": 16.0,
            "temperature": 17.0,
            "hvac_action": "idle",
            "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE,
            "hvac_modes": ["off", "heat"],
            "min_temp": 7.0,
            "max_temp": 35.0,
            "target_temp_step": 0.5,
        },
    )
    coordinator, entry = await _setup_coordinator(hass)

    with pytest.raises(HomeAssistantError):
        await coordinator.async_update_setting(CONF_LOW_TEMP, 21.0)
    await coordinator.async_update_setting(CONF_LOW_TEMP, 18.0)

    assert entry.options[CONF_LOW_TEMP] == 18.0


async def test_update_setting_refreshes_in_place_without_reload(hass) -> None:
    """A numeric edit updates control without removing the dashboard's entities."""
    from homeassistant.components.climate import ClimateEntityFeature

    _set_baseline_states(hass)
    hass.states.async_set(
        "climate.hallway",
        "heat",
        {
            "current_temperature": 16.0,
            "temperature": 17.0,
            "hvac_action": "idle",
            "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE,
            "hvac_modes": ["off", "heat"],
            "min_temp": 7.0,
            "max_temp": 35.0,
            "target_temp_step": 0.5,
        },
    )
    coordinator, entry = await _setup_coordinator(hass)
    entry.runtime_data = ControllerRuntimeData(coordinator)
    entry.add_update_listener(async_update_listener)
    hass.services.async_call.reset_mock()
    reload_entry = AsyncMock()

    with patch.object(type(hass.config_entries), "async_reload", reload_entry):
        await coordinator.async_update_setting(CONF_LOW_TEMP, 18.0)
        await hass.async_block_till_done()

    reload_entry.assert_not_awaited()
    assert coordinator.data.result.target_temperature == 18.0
    assert coordinator.pending_target == 18.0


async def test_state_event_requests_refresh(hass) -> None:
    """A subscribed state event requests a coordinator refresh."""
    _set_baseline_states(hass)
    actions = []

    def track(_hass, _entity_id, action):
        actions.append(action)
        return Mock()

    with patch(
        "custom_components.central_heating_controller.coordinator.async_track_state_change_event",
        side_effect=track,
    ):
        coordinator, _ = await _setup_coordinator(hass)
    coordinator.async_refresh = AsyncMock()

    actions[0](Mock())
    await hass.async_block_till_done()

    coordinator.async_refresh.assert_awaited_once_with()


async def test_entry_setup_forwards_and_reload_listener_runs(hass) -> None:
    """Entry setup publishes runtime data, forwards platforms, and reloads on update."""
    _set_baseline_states(hass)
    entry = _entry()
    entry.add_to_hass(hass)
    coordinator = Mock(async_setup=AsyncMock(), async_shutdown=AsyncMock(), async_catch_up=AsyncMock())
    forward = AsyncMock()
    reload_entry = AsyncMock()

    with (
        patch(
            "custom_components.central_heating_controller.ControllerCoordinator",
            return_value=coordinator,
        ),
        patch.object(type(hass.config_entries), "async_forward_entry_setups", forward),
        patch.object(type(hass.config_entries), "async_reload", reload_entry),
    ):
        assert await async_setup_entry(hass, entry) is True
        await async_update_listener(hass, entry)

    coordinator.async_setup.assert_awaited_once_with()
    assert entry.runtime_data.coordinator is coordinator
    forward.assert_awaited_once()
    reload_entry.assert_awaited_once_with(entry.entry_id)


async def test_entry_unload_shuts_down_only_after_platform_success(hass) -> None:
    """Successful platform unload shuts down and clears coordinator runtime data."""
    entry = _entry()
    entry.add_to_hass(hass)
    coordinator = Mock(async_shutdown=AsyncMock())
    runtime_data = ControllerRuntimeData(coordinator)
    entry.runtime_data = runtime_data
    unload = AsyncMock(return_value=True)

    with patch.object(type(hass.config_entries), "async_unload_platforms", unload):
        assert await async_unload_entry(hass, entry) is True

    coordinator.async_shutdown.assert_awaited_once_with()
    assert entry.runtime_data is runtime_data


@pytest.mark.parametrize(
    ("current_target", "target_step", "expected_calls"),
    [
        (17.24, 0.5, 0),
        (17.26, 0.5, 1),
        (17.005, 0, 0),
        (17.02, -1, 1),
    ],
)
async def test_target_step_half_tolerance_controls_target_write(
    hass, current_target, target_step, expected_calls
) -> None:
    """Half a valid thermostat step is the target redundancy tolerance."""
    _set_baseline_states(hass)
    hass.states.async_set(
        "climate.hallway",
        "heat",
        {
            "current_temperature": 16.0,
            "temperature": current_target,
            "target_temp_step": target_step,
            "hvac_action": "idle",
        },
    )

    await _setup_coordinator(hass)

    assert hass.services.async_call.await_count == expected_calls


async def test_person_coordinates_override_stale_home_state(hass) -> None:
    """Usable coordinates outside the zone override a stale home state."""
    _set_baseline_states(hass)
    hass.states.async_set("person.andy", "home", {ATTR_LATITUDE: 52.0, ATTR_LONGITUDE: -1.0})
    hass.states.async_set("person.alex", STATE_UNKNOWN)

    coordinator, _ = await _setup_coordinator(hass)

    assert coordinator.data.status is ControllerStatus.AWAY


async def test_changed_state_notifies_once_before_service_call(hass) -> None:
    """A changed snapshot reaches listeners once before climate I/O starts."""
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    while coordinator._event_unsubscribers:
        coordinator._event_unsubscribers.pop()()
    events = []
    remove_listener = coordinator.async_add_listener(
        lambda: events.append(("listener", coordinator.data.status))
    )

    async def service_call(*_args, **_kwargs):
        events.append(("service", coordinator.data.status))

    hass.services.async_call.side_effect = service_call
    set_period(hass, "comfort")

    await coordinator.async_refresh()

    remove_listener()
    assert events == [
        ("listener", ControllerStatus.HIGH),
        ("service", ControllerStatus.HIGH),
    ]


async def test_startup_publishes_without_commanding_until_running(hass) -> None:
    """Setup evaluates during startup but defers climate writes until running."""
    _set_baseline_states(hass)
    hass.set_state(CoreState.starting)

    coordinator, _ = await _setup_coordinator(hass)

    assert coordinator.data.status is ControllerStatus.LOW
    hass.services.async_call.assert_not_awaited()

    hass.set_state(CoreState.running)
    await coordinator.async_refresh()
    assert hass.services.async_call.await_count == 2


async def test_unexpected_service_failure_notifies_failure_and_recovery(hass) -> None:
    """Early publication never hides coordinator failure or recovery notifications."""
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    while coordinator._event_unsubscribers:
        coordinator._event_unsubscribers.pop()()
    observations = []
    remove_listener = coordinator.async_add_listener(
        lambda: observations.append((coordinator.data.status, coordinator.last_update_success))
    )
    set_period(hass, "comfort")
    hass.services.async_call.side_effect = RuntimeError("unexpected")

    await coordinator.async_refresh()

    assert observations == [
        (ControllerStatus.HIGH, True),
        (ControllerStatus.HIGH, False),
    ]
    hass.services.async_call.side_effect = None
    await coordinator.async_refresh()
    remove_listener()
    assert observations[-1] == (ControllerStatus.HIGH, True)


async def test_shutdown_waits_for_evaluation_and_stops_followup_target(hass, freezer) -> None:
    """Unload waits for active mode I/O and prevents the old target write."""
    freezer.move_to(NOW)
    _set_baseline_states(hass)
    coordinator, entry = await _setup_coordinator(hass)
    entry.runtime_data = ControllerRuntimeData(coordinator)
    freezer.tick(11)
    hass.services.async_call.reset_mock()
    mode_started = asyncio.Event()
    release_mode = asyncio.Event()
    services = []

    async def blocked_service(_domain, service, _data, *, blocking, context=None):
        services.append(service)
        if service == "set_hvac_mode":
            mode_started.set()
            await release_mode.wait()

    hass.services.async_call.side_effect = blocked_service
    refresh = asyncio.create_task(coordinator.async_refresh())
    await mode_started.wait()
    unload_platforms = AsyncMock(return_value=True)
    with patch.object(type(hass.config_entries), "async_unload_platforms", unload_platforms):
        unload = asyncio.create_task(async_unload_entry(hass, entry))
        await asyncio.sleep(0)
        assert not unload.done()
        release_mode.set()
        await refresh
        assert await unload is True

    assert services == ["set_hvac_mode"]
    hass.services.async_call.side_effect = None
    hass.services.async_call.reset_mock()
    replacement, _ = await _setup_coordinator(hass)
    assert replacement.data.status is ControllerStatus.LOW
    assert hass.services.async_call.await_count == 2


async def test_first_refresh_failure_cleans_state_subscriptions(hass) -> None:
    """Coordinator setup failure removes every acquired listener and timer."""
    _set_baseline_states(hass)
    entry = _entry()
    entry.add_to_hass(hass)
    coordinator = ControllerCoordinator(hass, entry)
    coordinator.store.async_load = AsyncMock(return_value=PersistentState())
    unsubs = [Mock() for _ in range(6)]

    with (
        patch(
            "custom_components.central_heating_controller.coordinator.async_track_state_change_event",
            side_effect=unsubs,
        ),
        patch.object(
            coordinator,
            "async_config_entry_first_refresh",
            AsyncMock(side_effect=RuntimeError("refresh failed")),
        ),
        pytest.raises(RuntimeError, match="refresh failed"),
    ):
        await coordinator.async_setup()

    assert coordinator._shutdown_requested is True
    for unsub in unsubs:
        unsub.assert_called_once_with()


async def test_forward_failure_rolls_back_platforms_and_coordinator(hass) -> None:
    """Platform forwarding failure leaves an inert runtime without masking the error."""
    entry = _entry()
    entry.add_to_hass(hass)
    coordinator = Mock(async_setup=AsyncMock(), async_shutdown=AsyncMock(), async_catch_up=AsyncMock())
    forward = AsyncMock(side_effect=RuntimeError("forward failed"))
    unload = AsyncMock(return_value=True)

    with (
        patch(
            "custom_components.central_heating_controller.ControllerCoordinator",
            return_value=coordinator,
        ),
        patch.object(type(hass.config_entries), "async_forward_entry_setups", forward),
        patch.object(type(hass.config_entries), "async_unload_platforms", unload),
        pytest.raises(RuntimeError, match="forward failed"),
    ):
        await async_setup_entry(hass, entry)

    coordinator.async_shutdown.assert_awaited_once_with()
    unload.assert_awaited_once()
    assert entry.runtime_data.coordinator is coordinator


async def test_started_event_refreshes_without_polling_listener(hass) -> None:
    """A pre-running setup commands immediately when Home Assistant starts."""
    _set_baseline_states(hass)
    hass.set_state(CoreState.starting)
    coordinator, _ = await _setup_coordinator(hass)
    hass.services.async_call.assert_not_awaited()

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    assert coordinator.data.status is ControllerStatus.LOW
    assert hass.services.async_call.await_count == 2


async def test_reset_marker_remains_when_storage_save_fails(hass) -> None:
    """A failed durable reset retains its one-shot marker for setup retry."""
    _set_baseline_states(hass)
    entry = _entry(options={OPT_RESET_LEARNING_REQUESTED: True})
    entry.add_to_hass(hass)
    coordinator = ControllerCoordinator(hass, entry)
    coordinator.store.async_load = AsyncMock(
        return_value=PersistentState(learned_rate=1.0, learned_sample_count=3)
    )
    coordinator.store.async_save = AsyncMock(side_effect=RuntimeError("disk full"))

    with pytest.raises(RuntimeError, match="disk full"):
        await coordinator.async_setup()

    assert entry.options[OPT_RESET_LEARNING_REQUESTED] is True


async def test_cancelled_refresh_does_not_suppress_next_changed_snapshot(hass) -> None:
    """Genuine cancellation clears early-publication duplicate suppression."""
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    while coordinator._event_unsubscribers:
        coordinator._event_unsubscribers.pop()()
    observations = []
    remove_listener = coordinator.async_add_listener(
        lambda: observations.append(coordinator.data.status)
    )
    service_started = asyncio.Event()

    async def blocked_service(*_args, **_kwargs):
        service_started.set()
        await asyncio.Event().wait()

    hass.services.async_call.side_effect = blocked_service
    set_period(hass, "comfort")
    refresh = asyncio.create_task(coordinator.async_refresh())
    await service_started.wait()
    assert observations == [ControllerStatus.HIGH]

    refresh.cancel()
    with pytest.raises(asyncio.CancelledError):
        await refresh

    hass.services.async_call.side_effect = None
    set_period(hass, "daytime")
    await coordinator.async_refresh()
    remove_listener()
    assert observations == [ControllerStatus.HIGH, ControllerStatus.LOW]


async def test_unchanged_setting_refreshes_current_coordinator_without_reload(hass) -> None:
    """A no-op option write republishes cleared runtime state locally."""
    from homeassistant.components.climate import ClimateEntityFeature

    _set_baseline_states(hass)
    hass.states.async_set(
        "climate.hallway",
        "heat",
        {
            "current_temperature": 16.0,
            "temperature": 17.0,
            "hvac_action": "idle",
            "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE,
            "hvac_modes": ["off", "heat"],
            "min_temp": 7.0,
            "max_temp": 35.0,
            "target_temp_step": 0.5,
        },
    )
    coordinator, entry = await _setup_coordinator(hass)
    entry.add_update_listener(async_update_listener)
    hass.states.async_set(
        "climate.hallway",
        "heat",
        dict(hass.states.get("climate.hallway").attributes) | {"temperature": 18.5},
    )
    await hass.async_block_till_done()
    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    hass.services.async_call.reset_mock()
    reload_entry = AsyncMock()

    with patch.object(type(hass.config_entries), "async_reload", reload_entry):
        await coordinator.async_update_setting(CONF_LOW_TEMP, 17.0)
        await hass.async_block_till_done()

    reload_entry.assert_not_awaited()
    assert coordinator.persistent_state.manual_override_target is None
    assert coordinator.data.status is ControllerStatus.LOW
    assert hass.services.async_call.await_args.args == (
        "climate",
        "set_temperature",
        {"entity_id": "climate.hallway", "temperature": 17.0},
    )


def _set_synchronised_climate(hass, target: float = 17.0, **attributes) -> None:
    """Set an available thermostat already matching the ordinary low policy."""
    hass.states.async_set(
        "climate.hallway",
        "heat",
        {
            "current_temperature": 16.0,
            "temperature": target,
            "target_temp_step": 0.5,
            "hvac_action": "idle",
        }
        | attributes,
    )


async def test_own_target_acknowledgement_clears_pending_without_override(hass) -> None:
    """The thermostat echo of our target write is an acknowledgement."""
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    assert coordinator.pending_target == 17.0

    _set_synchronised_climate(hass)
    await hass.async_block_till_done()

    assert coordinator.pending_target is None
    assert coordinator.persistent_state.manual_override_target is None
    assert coordinator.data.status is ControllerStatus.LOW


async def test_own_hvac_acknowledgement_clears_pending_without_override(hass) -> None:
    """The thermostat echo of our HVAC write does not become an override."""
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    assert coordinator.pending_hvac_mode == "heat"
    old = hass.states.get("climate.hallway")
    assert old is not None

    hass.states.async_set("climate.hallway", "heat", dict(old.attributes))
    await hass.async_block_till_done()

    assert coordinator.pending_hvac_mode is None
    assert coordinator.persistent_state.manual_override_target is None


async def test_external_target_creates_and_persists_manual_override(hass) -> None:
    """An external finite target captures the target and stable policy fingerprint."""
    _set_baseline_states(hass)
    _set_synchronised_climate(hass)
    coordinator, _ = await _setup_coordinator(hass)
    # The setup clock is months behind the real one; keep the routine save out of it.
    coordinator._history_saved_at = dt_util.utcnow()
    coordinator.store.async_save.reset_mock()

    _set_synchronised_climate(hass, 18.5)
    await hass.async_block_till_done()

    expected = (True, "daytime", False, False, 20.0, 17.0, 14.0, "heat", 16.0)
    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    assert coordinator.persistent_state.manual_override_target == 18.5
    assert coordinator.persistent_state.manual_override_fingerprint == expected
    coordinator.store.async_save.assert_awaited_once_with(coordinator.persistent_state)


async def test_external_target_preserves_unacknowledged_command_provenance(hass) -> None:
    """An external target does not retire an older command that may still echo."""
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    assert coordinator.pending_target == 17.0

    _set_synchronised_climate(hass, 18.5)
    await hass.async_block_till_done()

    assert coordinator.pending_target == 17.0
    assert coordinator.persistent_state.manual_override_target == 18.5
    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE


async def test_external_hvac_only_change_is_corrected_without_override(hass) -> None:
    """Changing only HVAC mode invokes policy correction, not target capture."""
    _set_baseline_states(hass)
    _set_synchronised_climate(hass)
    coordinator, _ = await _setup_coordinator(hass)
    hass.services.async_call.reset_mock()
    old = hass.states.get("climate.hallway")
    assert old is not None

    hass.states.async_set("climate.hallway", "off", dict(old.attributes))
    await hass.async_block_till_done()

    assert coordinator.persistent_state.manual_override_target is None
    assert [call.args for call in hass.services.async_call.await_args_list] == [
        ("climate", "set_hvac_mode", {"entity_id": "climate.hallway", "hvac_mode": "heat"})
    ]
    assert isinstance(hass.services.async_call.await_args.kwargs["context"], Context)


@pytest.mark.parametrize("mode", ["auto_off", "blast"])
async def test_external_target_is_ignored_outside_normal_auto_policy(hass, mode) -> None:
    """Strict Off and Heat blast cannot be replaced by a manual override."""
    _set_baseline_states(hass)
    _set_synchronised_climate(hass)
    coordinator, _ = await _setup_coordinator(hass)
    if mode == "auto_off":
        await coordinator.async_set_auto_mode(False)
    else:
        await coordinator.async_start_blast()

    _set_synchronised_climate(hass, 18.5)
    await hass.async_block_till_done()

    assert coordinator.persistent_state.manual_override_target is None
    assert coordinator.data.status is (
        ControllerStatus.OFF if mode == "auto_off" else ControllerStatus.HEAT_BLAST
    )


async def _create_override(hass, target: float = 18.5):
    _set_baseline_states(hass)
    _set_synchronised_climate(hass)
    coordinator, _ = await _setup_coordinator(hass)
    _set_synchronised_climate(hass, target)
    await hass.async_block_till_done()
    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    coordinator.store.async_save.reset_mock()
    hass.services.async_call.reset_mock()
    return coordinator


@pytest.mark.parametrize("change", ["temperature", "action", "minute", "eta"])
async def test_non_policy_changes_retain_manual_override(hass, change) -> None:
    """Transient thermostat, time, and raw ETA changes retain an override."""
    coordinator = await _create_override(hass)
    if change == "temperature":
        _set_synchronised_climate(hass, 18.5, current_temperature=16.5)
        await hass.async_block_till_done()
    elif change == "action":
        _set_synchronised_climate(hass, 18.5, hvac_action="heating")
        await hass.async_block_till_done()
    elif change == "eta":
        hass.states.async_set("sensor.eta", "2026-06-28T20:00:00+00:00")
        await hass.async_block_till_done()
    else:
        with patch(
            "custom_components.central_heating_controller.coordinator.dt_util.utcnow",
            return_value=NOW + timedelta(minutes=1),
        ):
            await coordinator.async_refresh()

    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    assert coordinator.persistent_state.manual_override_target == 18.5
    coordinator.store.async_save.assert_not_awaited()


@pytest.mark.parametrize("change", ["schedule", "occupancy", "destination", "preheat"])
async def test_policy_fingerprint_changes_clear_override(hass, change) -> None:
    """Every policy-relevant state transition ends a manual override."""
    if change == "preheat":
        _set_baseline_states(hass)
        hass.states.async_set("person.andy", "work")
        hass.states.async_set("sensor.destination", "home")
        hass.states.async_set("sensor.eta", "2026-06-28T18:30:00+00:00")
        _set_synchronised_climate(hass, 14.0)
        coordinator, _ = await _setup_coordinator(hass)
        with patch(
            "custom_components.central_heating_controller.coordinator.dt_util.utcnow",
            return_value=NOW,
        ):
            _set_synchronised_climate(hass, 18.5)
            await hass.async_block_till_done()
        assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
        coordinator.store.async_save.reset_mock()
        hass.services.async_call.reset_mock()
        with patch(
            "custom_components.central_heating_controller.coordinator.dt_util.utcnow",
            return_value=NOW,
        ):
            hass.states.async_set("sensor.eta", "2026-06-28T17:30:00+00:00")
            await hass.async_block_till_done()
    else:
        coordinator = await _create_override(hass)
    if change == "schedule":
        set_period(hass, "comfort")
    elif change == "occupancy":
        hass.states.async_set("person.andy", "work")
    elif change == "destination":
        hass.states.async_set("sensor.destination", "home")
    await hass.async_block_till_done()
    with patch(
        "custom_components.central_heating_controller.coordinator.dt_util.utcnow",
        return_value=NOW,
    ):
        await coordinator.async_refresh()

    assert coordinator.data.status is not ControllerStatus.MANUAL_OVERRIDE
    assert coordinator.persistent_state.manual_override_target is None
    coordinator.store.async_save.assert_awaited()
    expected_target = {
        "schedule": 20.0,
        "occupancy": 14.0,
        "destination": 17.0,
        "preheat": 20.0,
    }[change]
    assert (
        "climate",
        "set_temperature",
        {"entity_id": "climate.hallway", "temperature": expected_target},
    ) in [call.args for call in hass.services.async_call.await_args_list]


async def test_person_change_without_aggregate_occupancy_change_retains_override(hass) -> None:
    """Movement by one person keeps override when someone remains home."""
    coordinator = await _create_override(hass)
    hass.states.async_set("person.alex", "home")
    await hass.async_block_till_done()
    coordinator.store.async_save.reset_mock()

    hass.states.async_set("person.andy", "work")
    await hass.async_block_till_done()

    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    coordinator.store.async_save.assert_not_awaited()


@pytest.mark.parametrize("live_target", [18.6, 18.8])
async def test_override_target_tolerance_on_refresh(hass, live_target) -> None:
    """Half-step target tolerance retains near values and rejects larger drift."""
    coordinator = await _create_override(hass)
    while coordinator._event_unsubscribers:
        coordinator._event_unsubscribers.pop()()
    _set_synchronised_climate(hass, live_target)

    await coordinator.async_refresh()

    if live_target == 18.6:
        assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    else:
        assert coordinator.data.status is ControllerStatus.LOW
        assert coordinator.persistent_state.manual_override_target is None


@pytest.mark.parametrize("mismatch", [None, "target", "fingerprint"])
async def test_restart_restores_override_only_when_target_and_fingerprint_match(
    hass, mismatch
) -> None:
    """Restart restoration validates both the live target and policy fingerprint."""
    _set_baseline_states(hass)
    _set_synchronised_climate(hass, 18.0 if mismatch == "target" else 18.5)
    fingerprint = (
        True,
        "comfort" if mismatch == "fingerprint" else "daytime",
        False,
        False,
        20.0,
        17.0,
        14.0,
        "heat",
        16.0,
    )
    state = PersistentState(
        manual_override_target=18.5,
        manual_override_fingerprint=fingerprint,
    )

    coordinator, _ = await _setup_coordinator(hass, state=state)

    assert coordinator.data.status is (
        ControllerStatus.MANUAL_OVERRIDE if mismatch is None else ControllerStatus.LOW
    )
    assert coordinator.persistent_state.manual_override_target == (
        18.5 if mismatch is None else None
    )


async def test_unavailable_restart_retains_override_then_validates_recovery(hass) -> None:
    """Unavailable startup retains durable override until a live target returns."""
    _set_baseline_states(hass)
    hass.states.async_set("climate.hallway", STATE_UNAVAILABLE)
    state = PersistentState(
        manual_override_target=18.5,
        manual_override_fingerprint=(True, False, False, False, 20.0, 17.0, 14.0, "heat"),
    )
    coordinator, _ = await _setup_coordinator(hass, state=state)
    assert coordinator.data.status is ControllerStatus.UNAVAILABLE
    assert coordinator.persistent_state.manual_override_target == 18.5

    _set_synchronised_climate(hass, 17.0)
    await hass.async_block_till_done()

    assert coordinator.data.status is ControllerStatus.LOW
    assert coordinator.persistent_state.manual_override_target is None


@pytest.mark.parametrize("future", [True, False])
async def test_restart_restores_only_future_heat_blast(hass, future) -> None:
    """Future blast deadlines survive restart while expired deadlines are cleaned."""
    _set_baseline_states(hass)
    _set_synchronised_climate(hass)
    deadline = NOW + (timedelta(minutes=10) if future else -timedelta(minutes=1))
    coordinator, _ = await _setup_coordinator(hass, state=PersistentState(blast_until=deadline))

    assert coordinator.data.status is (
        ControllerStatus.HEAT_BLAST if future else ControllerStatus.LOW
    )
    assert coordinator.persistent_state.blast_until == (deadline if future else None)


async def test_shutdown_drains_queued_external_events_and_blocks_followup_work(hass) -> None:
    """Unload persists accepted events in order and rejects callbacks after shutdown."""
    _set_baseline_states(hass)
    _set_synchronised_climate(hass)
    coordinator, _ = await _setup_coordinator(hass)
    save_started = asyncio.Event()
    release_save = asyncio.Event()
    saved_targets = []

    async def blocked_first_save(state):
        saved_targets.append(state.manual_override_target)
        if len(saved_targets) == 1:
            save_started.set()
            await release_save.wait()

    coordinator.store.async_save.side_effect = blocked_first_save
    hass.services.async_call.reset_mock()
    _set_synchronised_climate(hass, 18.5)
    await save_started.wait()
    _set_synchronised_climate(hass, 19.0)
    await asyncio.sleep(0)
    assert coordinator._event_worker is not None
    assert len(coordinator._event_tasks) == 1
    assert len(coordinator._event_queue) == 1

    shutdown = asyncio.create_task(coordinator.async_shutdown())
    await asyncio.sleep(0)
    assert not shutdown.done()
    release_save.set()
    await shutdown

    assert saved_targets[-1] == 19.0
    assert coordinator.persistent_state.manual_override_target == 19.0

    saves_after_shutdown = len(saved_targets)
    calls_after_shutdown = hass.services.async_call.await_count
    _set_synchronised_climate(hass, 19.5)
    await hass.async_block_till_done()
    assert len(saved_targets) == saves_after_shutdown
    assert hass.services.async_call.await_count == calls_after_shutdown


async def test_enabling_auto_clears_restored_manual_override(hass) -> None:
    """An explicit Auto enable durably resumes ordinary automated policy."""
    _set_baseline_states(hass)
    _set_synchronised_climate(hass, 18.5)
    state = PersistentState(
        auto_mode=False,
        manual_override_target=18.5,
        manual_override_fingerprint=(True, False, False, False, 20.0, 17.0, 14.0, "heat"),
    )
    coordinator, _ = await _setup_coordinator(hass, state=state)
    assert coordinator.data.status is ControllerStatus.OFF
    coordinator.store.async_save.reset_mock()

    await coordinator.async_set_auto_mode(True)

    assert coordinator.data.status is ControllerStatus.LOW
    assert coordinator.persistent_state.manual_override_target is None
    assert coordinator.persistent_state.manual_override_fingerprint is None
    saved = coordinator.store.async_save.await_args.args[0]
    assert saved.manual_override_target is None
    assert saved.manual_override_fingerprint is None


async def test_delayed_own_target_echo_reasserts_manual_override(hass) -> None:
    """A delayed own target echo cannot replace a newer external override."""
    _set_baseline_states(hass)
    issued = []
    echo_reassert = False

    async def echoing_service(_domain, service, data, *, blocking, context=None):
        assert blocking is True
        issued.append((service, dict(data), context))
        if service == "set_temperature" and data["temperature"] == 18.5 and echo_reassert:
            old = hass.states.get("climate.hallway")
            assert old is not None
            hass.states.async_set(
                "climate.hallway",
                old.state,
                dict(old.attributes) | {"temperature": 18.5},
                context=context,
            )

    hass.services.async_call.side_effect = echoing_service
    coordinator, _ = await _setup_coordinator(hass)
    target_17_context = next(
        context
        for service, data, context in issued
        if service == "set_temperature" and data["temperature"] == 17.0
    )
    assert isinstance(target_17_context, Context)

    _set_synchronised_climate(hass, 18.5)
    await hass.async_block_till_done()
    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE

    echo_reassert = True
    old = hass.states.get("climate.hallway")
    assert old is not None
    hass.states.async_set(
        "climate.hallway",
        old.state,
        dict(old.attributes) | {"temperature": 17.0},
        context=target_17_context,
    )
    await hass.async_block_till_done()

    assert coordinator.persistent_state.manual_override_target == 18.5
    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    assert hass.states.get("climate.hallway").attributes["temperature"] == 18.5


async def test_contextless_delayed_own_target_echo_preserves_manual_override(hass) -> None:
    """A contextless delayed echo still acknowledges outstanding provenance."""
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    assert coordinator.pending_target == 17.0

    _set_synchronised_climate(hass, 18.5)
    await hass.async_block_till_done()
    assert coordinator.persistent_state.manual_override_target == 18.5
    hass.services.async_call.reset_mock()

    _set_synchronised_climate(hass, 17.0)
    await hass.async_block_till_done()

    assert coordinator.pending_target == 18.5
    assert all(record.value != 17.0 for record in coordinator._target_command_records)
    assert coordinator.persistent_state.manual_override_target == 18.5
    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    assert hass.services.async_call.await_args.args == (
        "climate",
        "set_temperature",
        {"entity_id": "climate.hallway", "temperature": 18.5},
    )


async def test_superseded_target_and_mode_echoes_use_command_ledger(hass) -> None:
    """Reordered echoes retire their own records without becoming external input."""
    _set_baseline_states(hass)
    issued = []

    async def delayed_service(_domain, service, data, *, blocking, context=None):
        issued.append((service, dict(data), context))

    hass.services.async_call.side_effect = delayed_service
    coordinator, _ = await _setup_coordinator(hass)
    target_17_context = next(
        context
        for service, data, context in issued
        if service == "set_temperature" and data["temperature"] == 17.0
    )
    heat_context = next(context for service, _data, context in issued if service == "set_hvac_mode")

    set_period(hass, "comfort")
    await coordinator.async_refresh()
    target_20_context = next(
        context
        for service, data, context in reversed(issued)
        if service == "set_temperature" and data["temperature"] == 20.0
    )
    old = hass.states.get("climate.hallway")
    assert old is not None
    hass.states.async_set(
        "climate.hallway",
        "heat",
        dict(old.attributes),
        force_update=True,
        context=heat_context,
    )
    hass.states.async_set(
        "climate.hallway",
        "heat",
        dict(old.attributes) | {"temperature": 15.0},
    )
    await coordinator.async_set_auto_mode(False)
    off_context = next(
        context
        for service, data, context in reversed(issued)
        if service == "set_hvac_mode" and data["hvac_mode"] == "off"
    )

    old = hass.states.get("climate.hallway")
    assert old is not None
    hass.states.async_set(
        "climate.hallway",
        "heat",
        dict(old.attributes) | {"temperature": 17.0},
        context=target_17_context,
    )
    hass.states.async_set(
        "climate.hallway",
        "heat",
        dict(old.attributes) | {"temperature": 20.0},
        context=target_20_context,
    )
    hass.states.async_set(
        "climate.hallway",
        "off",
        dict(old.attributes) | {"temperature": 20.0},
        context=off_context,
    )
    await hass.async_block_till_done()

    assert coordinator.persistent_state.manual_override_target is None
    remaining_target_contexts = {
        record.context.id for record in coordinator._target_command_records
    }
    assert not remaining_target_contexts & {
        target_17_context.id,
        target_20_context.id,
    }, remaining_target_contexts
    assert all(
        record.context.id not in {heat_context.id, off_context.id}
        for record in coordinator._hvac_command_records
    )


async def test_rapid_external_targets_reconcile_once_after_backlog(hass) -> None:
    """No policy command interleaves between queued external target changes."""
    _set_baseline_states(hass)
    _set_synchronised_climate(hass)
    coordinator, _ = await _setup_coordinator(hass)
    save_started = asyncio.Event()
    release_save = asyncio.Event()
    saves = 0
    commanded_targets = []

    async def blocked_first_save(_state):
        nonlocal saves
        saves += 1
        if saves == 1:
            save_started.set()
            await release_save.wait()

    async def echoing_service(_domain, service, data, *, blocking, context=None):
        if service != "set_temperature":
            return
        target = data["temperature"]
        commanded_targets.append(target)
        old = hass.states.get("climate.hallway")
        assert old is not None
        hass.states.async_set(
            "climate.hallway",
            old.state,
            dict(old.attributes) | {"temperature": target},
            context=context,
        )

    coordinator.store.async_save.side_effect = blocked_first_save
    hass.services.async_call.side_effect = echoing_service
    _set_synchronised_climate(hass, 18.5)
    await save_started.wait()
    _set_synchronised_climate(hass, 19.0)
    await asyncio.sleep(0)
    release_save.set()
    await hass.async_block_till_done()

    assert commanded_targets == []
    assert coordinator.persistent_state.manual_override_target == 19.0
    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE


async def test_schedule_round_trip_still_clears_manual_override(hass) -> None:
    """A hand-set target lasts until the next comfort time, then stays cleared."""
    coordinator = await _create_override(hass)
    set_period(hass, "comfort")
    await coordinator.async_refresh()
    assert coordinator.persistent_state.manual_override_target is None
    assert coordinator.data.status is ControllerStatus.HIGH

    set_period(hass, "daytime")
    await coordinator.async_refresh()
    assert coordinator.persistent_state.manual_override_target is None
    assert coordinator.data.status is ControllerStatus.LOW


async def test_override_save_failure_blocks_policy_until_durable_retry(hass) -> None:
    """An external override is never published before its durable save succeeds."""
    _set_baseline_states(hass)
    _set_synchronised_climate(hass)
    coordinator, _ = await _setup_coordinator(hass)
    coordinator._history_saved_at = dt_util.utcnow()
    coordinator.store.async_save.reset_mock()
    hass.services.async_call.reset_mock()
    attempts = 0
    stored = None

    async def flaky_save(state):
        nonlocal attempts, stored
        attempts += 1
        if attempts <= 2:
            raise RuntimeError("disk unavailable")
        stored = PersistentState(
            auto_mode=state.auto_mode,
            blast_until=state.blast_until,
            manual_override_target=state.manual_override_target,
            manual_override_fingerprint=state.manual_override_fingerprint,
            learned_rate=state.learned_rate,
            learned_sample_count=state.learned_sample_count,
        )

    coordinator.store.async_save.side_effect = flaky_save
    _set_synchronised_climate(hass, 18.5)
    await hass.async_block_till_done()

    assert attempts == 2
    assert coordinator.data.status is ControllerStatus.LOW
    hass.services.async_call.assert_not_awaited()

    await coordinator.async_refresh()
    assert attempts == 3
    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    assert stored is not None

    await coordinator.async_shutdown()
    replacement, _ = await _setup_coordinator(hass, state=stored)
    assert replacement.data.status is ControllerStatus.MANUAL_OVERRIDE


async def test_command_ledgers_are_bounded_and_expire(hass) -> None:
    """Transient command provenance is capped and expires without persistence."""
    _set_baseline_states(hass)
    with patch(
        "custom_components.central_heating_controller.coordinator.time.monotonic",
        return_value=1000.0,
    ) as monotonic:
        coordinator, _ = await _setup_coordinator(hass)
        for index in range(20):
            monotonic.return_value = 1000.0 + (index + 1) * 11
            await coordinator.async_refresh()

    assert len(coordinator._target_command_records) == 16
    assert len(coordinator._hvac_command_records) == 16
    with patch(
        "custom_components.central_heating_controller.coordinator.time.monotonic",
        return_value=1600.0,
    ):
        coordinator._prune_command_records(coordinator._target_command_records)
        coordinator._prune_command_records(coordinator._hvac_command_records)

    assert not coordinator._target_command_records
    assert not coordinator._hvac_command_records
    assert coordinator.pending_target is None
    assert coordinator.pending_hvac_mode is None


async def test_journey_eta_change_with_same_readiness_retains_override(hass) -> None:
    """Raw journey ETA movement retains override until readiness actually flips."""
    _set_baseline_states(hass)
    hass.states.async_set("person.andy", "work")
    hass.states.async_set("sensor.destination", "home")
    hass.states.async_set("sensor.eta", "2026-06-28T19:00:00+00:00")
    _set_synchronised_climate(hass, 14.0)
    coordinator, _ = await _setup_coordinator(hass)
    with patch(
        "custom_components.central_heating_controller.coordinator.dt_util.utcnow",
        return_value=NOW,
    ):
        _set_synchronised_climate(hass, 18.5)
        await hass.async_block_till_done()
        hass.states.async_set("sensor.eta", "2026-06-28T18:45:00+00:00")
        await hass.async_block_till_done()

    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    assert coordinator.persistent_state.manual_override_target == 18.5


async def test_rapid_person_handoff_with_continuous_occupancy_retains_override(hass) -> None:
    """Event-ordered person substitution avoids a false aggregate transition."""
    coordinator = await _create_override(hass)
    hass.states.async_set("person.alex", "home")
    hass.states.async_set("person.andy", "work")
    await hass.async_block_till_done()

    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    assert coordinator.persistent_state.manual_override_target == 18.5


@pytest.mark.parametrize("external_last", [True, False])
async def test_same_batch_override_action_respects_event_order(hass, external_last) -> None:
    """The final SET or CLEAR event determines the single reconciled policy."""
    coordinator = await _create_override(hass)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    original_classify = coordinator._async_classify_event
    classifications = 0

    async def blocked_first(event):
        nonlocal classifications
        classifications += 1
        if classifications == 1:
            first_started.set()
            await release_first.wait()
        await original_classify(event)

    coordinator._async_classify_event = blocked_first
    if external_last:
        hass.states.async_set("person.andy", "work")
        await first_started.wait()
        _set_synchronised_climate(hass, 19.0)
    else:
        _set_synchronised_climate(hass, 19.0)
        await first_started.wait()
        hass.states.async_set("person.andy", "work")
    await asyncio.sleep(0)
    release_first.set()
    await hass.async_block_till_done()

    if external_last:
        assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
        assert coordinator.persistent_state.manual_override_target == 19.0
        assert coordinator.persistent_state.manual_override_fingerprint == (
            False,
            "daytime",
            False,
            False,
            20.0,
            17.0,
            14.0,
            "heat",
            16.0,
        )
        hass.services.async_call.assert_not_awaited()
    else:
        assert coordinator.data.status is ControllerStatus.AWAY
        assert coordinator.persistent_state.manual_override_target is None
        assert [
            call.args[2]["temperature"]
            for call in hass.services.async_call.await_args_list
            if call.args[1] == "set_temperature"
        ] == [14.0]


async def test_user_context_same_as_live_command_value_is_external(hass) -> None:
    """A user target matching old command provenance replaces the manual target."""
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    _set_synchronised_climate(hass, 18.5)
    await hass.async_block_till_done()
    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    hass.services.async_call.reset_mock()

    old = hass.states.get("climate.hallway")
    assert old is not None
    hass.states.async_set(
        "climate.hallway",
        old.state,
        dict(old.attributes) | {"temperature": 17.0},
        context=Context(user_id="dashboard-user"),
    )
    await hass.async_block_till_done()

    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    assert coordinator.persistent_state.manual_override_target == 17.0
    assert all(
        call.args[2].get("temperature") != 18.5 for call in hass.services.async_call.await_args_list
    )


async def test_service_context_child_is_strong_target_acknowledgement(hass) -> None:
    """A climate state parented by our service context is a strong own echo."""
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    record = coordinator._target_command_records[-1]
    old = hass.states.get("climate.hallway")
    assert old is not None

    hass.states.async_set(
        "climate.hallway",
        "heat",
        dict(old.attributes) | {"temperature": 17.0},
        context=Context(parent_id=record.context.id),
    )
    await hass.async_block_till_done()

    assert coordinator.persistent_state.manual_override_target is None
    assert all(
        candidate.context.id != record.context.id
        for candidate in coordinator._target_command_records
    )


async def test_transient_classification_failure_retries_accepted_event(hass) -> None:
    """An accepted event remains queued until classification succeeds once."""
    coordinator = await _create_override(hass)
    original_classify = coordinator._async_classify_event
    attempts = 0
    retry_completed = asyncio.Event()

    async def fail_once(event):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient classification failure")
        await original_classify(event)
        retry_completed.set()

    coordinator._async_classify_event = fail_once
    hass.states.async_set("person.andy", "work")
    await asyncio.wait_for(retry_completed.wait(), timeout=1)
    await hass.async_block_till_done()

    assert attempts == 2
    assert coordinator.persistent_state.manual_override_target is None
    assert coordinator.data.status is ControllerStatus.AWAY


async def test_permanent_classification_failure_is_bounded_during_shutdown(
    hass, caplog
) -> None:
    """A poison event is dropped after bounded retries so shutdown completes."""
    coordinator = await _create_override(hass)
    original_classify = coordinator._async_classify_event
    attempts = 0

    async def always_fail(_event):
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(0.01)
        raise RuntimeError("permanent classification failure")

    coordinator._async_classify_event = always_fail
    hass.states.async_set("person.andy", "work")
    shutdown = asyncio.create_task(coordinator.async_shutdown())
    try:
        await asyncio.wait_for(asyncio.shield(shutdown), timeout=0.15)
    finally:
        coordinator._async_classify_event = original_classify
        if not shutdown.done():
            await asyncio.wait_for(shutdown, timeout=1)

    assert attempts == 3
    assert not coordinator._event_queue
    assert not coordinator._event_tasks
    assert "Dropping accepted state event after 3 classification attempts" in caplog.text


async def test_shutdown_restarts_failed_worker_to_drain_accepted_event(hass) -> None:
    """A worker failure cannot strand an already-admitted target during shutdown."""
    _set_baseline_states(hass)
    _set_synchronised_climate(hass)
    coordinator, _ = await _setup_coordinator(hass)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    original_classify = coordinator._async_classify_event
    classifications = 0

    async def fail_first(event):
        nonlocal classifications
        classifications += 1
        if classifications == 1:
            first_started.set()
            await release_first.wait()
            raise RuntimeError("classification failed")
        await original_classify(event)

    coordinator._async_classify_event = fail_first
    hass.states.async_set("person.andy", "work")
    await first_started.wait()
    _set_synchronised_climate(hass, 19.0)
    await asyncio.sleep(0)
    hass.services.async_call.reset_mock()

    shutdown = asyncio.create_task(coordinator.async_shutdown())
    await asyncio.sleep(0)
    release_first.set()
    await shutdown

    assert coordinator.persistent_state.manual_override_target == 19.0
    hass.services.async_call.assert_not_awaited()


async def test_shutdown_drains_policy_clear_without_emitting_commands(hass) -> None:
    """Accepted policy transitions persist during shutdown after commands stop."""
    coordinator = await _create_override(hass)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    original_classify = coordinator._async_classify_event

    async def blocked(event):
        first_started.set()
        await release_first.wait()
        await original_classify(event)

    coordinator._async_classify_event = blocked
    hass.states.async_set("person.andy", "work")
    await first_started.wait()
    hass.services.async_call.reset_mock()

    shutdown = asyncio.create_task(coordinator.async_shutdown())
    await asyncio.sleep(0)
    release_first.set()
    await shutdown

    assert coordinator.persistent_state.manual_override_target is None
    hass.services.async_call.assert_not_awaited()


async def test_irrelevant_zone_attribute_change_retains_override(hass) -> None:
    """A zone metadata-only event does not expire a manual target."""
    coordinator = await _create_override(hass)
    zone = hass.states.get("zone.home")
    assert zone is not None
    hass.states.async_set("zone.home", zone.state, dict(zone.attributes) | {"icon": "mdi:home"})
    await hass.async_block_till_done()

    assert coordinator.data.status is ControllerStatus.MANUAL_OVERRIDE
    assert coordinator.persistent_state.manual_override_target == 18.5


async def test_zone_radius_change_that_changes_occupancy_clears_override(hass) -> None:
    """A meaningful zone boundary change expires the manual target."""
    _set_baseline_states(hass)
    hass.states.async_set(
        "person.andy",
        "home",
        {ATTR_LATITUDE: 51.5005, ATTR_LONGITUDE: -0.1},
    )
    _set_synchronised_climate(hass)
    coordinator, _ = await _setup_coordinator(hass)
    _set_synchronised_climate(hass, 18.5)
    await hass.async_block_till_done()
    zone = hass.states.get("zone.home")
    assert zone is not None

    hass.states.async_set("zone.home", zone.state, dict(zone.attributes) | {"radius": 10})
    await hass.async_block_till_done()

    assert coordinator.data.status is ControllerStatus.AWAY
    assert coordinator.persistent_state.manual_override_target is None


async def test_minute_evaluation_expires_both_command_ledgers(hass) -> None:
    """Minute reconciliation prunes stale compatibility views without an echo."""
    _set_baseline_states(hass)
    with patch(
        "custom_components.central_heating_controller.coordinator.time.monotonic",
        return_value=1000.0,
    ):
        coordinator, _ = await _setup_coordinator(hass)
    while coordinator._event_unsubscribers:
        coordinator._event_unsubscribers.pop()()
    _set_synchronised_climate(hass)

    with patch(
        "custom_components.central_heating_controller.coordinator.time.monotonic",
        return_value=1600.0,
    ):
        await coordinator.async_refresh()

    assert coordinator.pending_target is None
    assert coordinator.pending_hvac_mode is None
    assert not coordinator._target_command_records
    assert not coordinator._hvac_command_records


async def test_thermostat_outage_breaks_learning_window(hass, freezer) -> None:
    """An unobserved outage must not contribute a thermal learning window."""
    from tests.test_temperature_forecast import _forecast_config, _set_forecast_states
    freezer.move_to(NOW)
    _set_baseline_states(hass)
    _set_forecast_states(hass)
    hass.states.async_set(
        "climate.hallway", "heat",
        {"current_temperature": 16.0, "temperature": 20.0, "hvac_action": "heating"},
    )
    coordinator, _ = await _setup_coordinator(hass, data=_forecast_config())
    freezer.move_to(NOW + timedelta(minutes=10))
    hass.states.async_set("climate.hallway", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    freezer.move_to(NOW + timedelta(minutes=30))
    hass.states.async_set(
        "climate.hallway", "heat",
        {"current_temperature": 17.0, "temperature": 20.0, "hvac_action": "heating"},
    )
    await hass.async_block_till_done()

    assert coordinator.thermal_model.sample_count == 0
    assert coordinator.data.learned_rate is None


@pytest.mark.parametrize("initial_target", [15.0, 17.0])
async def test_own_mode_change_restoring_target_does_not_create_override(
    hass, initial_target
) -> None:
    """Thermostats can restore a saved target when switched from off to heat."""
    _set_baseline_states(hass)
    hass.states.async_set(
        "climate.hallway", "off",
        {"current_temperature": 16.0, "temperature": initial_target},
    )

    async def echo_service(_domain, service, data, *, blocking, context):
        state = hass.states.get("climate.hallway")
        if service == "set_hvac_mode":
            hass.states.async_set(
                state.entity_id, data["hvac_mode"],
                dict(state.attributes) | {"temperature": 22.0}, context=context,
            )
        else:
            hass.states.async_set(
                state.entity_id, state.state,
                dict(state.attributes) | {"temperature": data["temperature"]}, context=context,
            )

    hass.services.async_call.side_effect = echo_service
    coordinator, _ = await _setup_coordinator(hass)
    await hass.async_block_till_done()

    assert hass.states.get("climate.hallway").attributes["temperature"] == 17.0
    assert coordinator.persistent_state.manual_override_target is None
    assert coordinator.data.status is ControllerStatus.LOW


async def test_pending_commands_are_not_resent_on_unrelated_events(hass, freezer) -> None:
    """Allow a slow thermostat to acknowledge before issuing identical writes."""
    freezer.move_to(NOW)
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    assert hass.services.async_call.await_count == 2
    hass.services.async_call.reset_mock()
    for _ in range(5):
        await coordinator.async_refresh()
    hass.services.async_call.assert_not_awaited()

    freezer.tick(11)
    await coordinator.async_refresh()
    assert hass.services.async_call.await_count == 2


@pytest.mark.parametrize("invalid_eta", ["unavailable", "unknown", "invalid", None])
async def test_eta_becoming_invalid_stops_preheating_and_recovers(
    hass, freezer, invalid_eta
) -> None:
    """Loss of a valid ETA cancels preheat; recovery must re-evaluate the window."""
    freezer.move_to(NOW)
    _set_baseline_states(hass)
    hass.states.async_set("person.andy", "work")
    hass.states.async_set("sensor.destination", "home")
    hass.states.async_set("sensor.eta", (NOW + timedelta(minutes=30)).isoformat())
    coordinator, _ = await _setup_coordinator(hass)
    assert coordinator.data.status is ControllerStatus.PREHEATING

    if invalid_eta is None:
        hass.states.async_remove("sensor.eta")
    else:
        hass.states.async_set("sensor.eta", invalid_eta)
    await hass.async_block_till_done()
    assert coordinator.data.status is ControllerStatus.AWAY
    assert coordinator.data.arrival_time is None
    assert coordinator.data.preheat_start_time is None

    hass.states.async_set("sensor.eta", (NOW + timedelta(minutes=30)).isoformat())
    await hass.async_block_till_done()
    assert coordinator.data.status is ControllerStatus.PREHEATING

    freezer.move_to(NOW + timedelta(minutes=30))
    await coordinator.async_refresh()
    assert coordinator.data.status is ControllerStatus.AWAY
    assert coordinator.data.result.target_temperature == 14.0


async def test_intermediate_matter_report_does_not_consume_target_acknowledgement(
    hass, freezer
) -> None:
    """Matter may publish unchanged state after a write, before the actual target report."""
    freezer.move_to(NOW)
    _set_baseline_states(hass)
    _set_synchronised_climate(hass, 15.0)
    coordinator, _ = await _setup_coordinator(hass)
    call = next(
        call for call in hass.services.async_call.await_args_list
        if call.args[1] == "set_temperature"
    )
    climate = hass.states.get("climate.hallway")
    hass.states.async_set(
        climate.entity_id, climate.state,
        dict(climate.attributes) | {"current_temperature": 16.1},
        context=call.kwargs["context"],
    )
    await hass.async_block_till_done()
    assert coordinator.pending_target == 17.0
    assert hass.services.async_call.await_count == 1

    _set_synchronised_climate(hass, 17.0)
    await hass.async_block_till_done()
    assert coordinator.pending_target is None
    assert coordinator.persistent_state.manual_override_target is None
    assert coordinator.data.status is ControllerStatus.LOW

@pytest.mark.asyncio
async def test_heating_cost_filters_gas_and_passes_full_local_days(hass):
    from custom_components.central_heating_controller.const import (
        CONF_GAS_RATE, CONF_GAS_CONSUMPTION, CONF_GAS_PREVIOUS_CONSUMPTION,
    )
    _set_baseline_states(hass)
    hass.config.time_zone = "Europe/London"
    data = {CONF_GAS_RATE: "sensor.gas_rate", CONF_GAS_CONSUMPTION: "sensor.gas",
            CONF_GAS_PREVIOUS_CONSUMPTION: "sensor.old_gas"}
    hass.states.async_set("sensor.gas_rate", "0.09", {"unit_of_measurement": "GBP/kWh"})
    valid = {"start": (NOW - timedelta(hours=2)).isoformat(),
             "end": (NOW - timedelta(minutes=90)).isoformat(), "consumption": 1.2}
    future = {"start": NOW.isoformat(), "end": (NOW + timedelta(minutes=30)).isoformat(), "consumption": 0}
    hass.states.async_set("sensor.gas", "1.2", {"unit_of_measurement": "kWh", "charges": [valid, future]})
    hass.states.async_set("sensor.old_gas", "3", {"unit_of_measurement": "kWh", "is_estimated": True,
                                                "charges": [valid]})
    coordinator, _ = await _setup_coordinator(hass, data=data)
    model = Mock()
    model.predict_day.return_value = {"cost_gbp": 1.23, "reason": None}
    model.export_state.return_value = {}
    model.calibration.return_value = {}
    coordinator.heating_cost_model = model
    result = await coordinator._async_heating_cost(NOW, hass.states.get("climate.hallway"))
    rows, stamp = model.ingest.call_args.args
    # Unfinished half hours are left out; readings converted from m³ are not.
    assert [(row["end"], row["consumption_kwh"]) for row in rows] == [(NOW - timedelta(minutes=90), 1.2)] * 2
    assert stamp == NOW
    today, tomorrow = model.predict_day.call_args_list
    assert today.args[0].hour == 0 and today.args[1].hour == 0
    assert tomorrow.args[0] == today.args[1]
    assert (tomorrow.args[1] - tomorrow.args[0]) == timedelta(days=1)
    assert today.args[-1] == 0.09
    assert result["today"]["excludes"] == "Standing charge and fitted background gas use"

@pytest.mark.asyncio
async def test_heating_cost_failure_does_not_stop_heating_control(hass):
    _set_baseline_states(hass)
    coordinator, _ = await _setup_coordinator(hass)
    coordinator._async_heating_cost = AsyncMock(side_effect=ValueError("bad gas data"))
    await coordinator.async_refresh()
    assert coordinator.data.heating_cost["today"]["cost_gbp"] is None
    assert coordinator.data.status != ControllerStatus.UNAVAILABLE


async def test_heating_cost_storage_preserves_multi_day_observation_history(hass):
    store = ControllerStore(hass, "cost-history")
    observations = [{"at": (NOW - timedelta(minutes=i)).isoformat(), "demand": 0.13}
                    for i in range(4500)]
    state = PersistentState(heating_cost={"version": 1, "observations": observations})
    await store.async_save(state)
    restored = await store.async_load()
    assert restored.heating_cost["observations"] == observations

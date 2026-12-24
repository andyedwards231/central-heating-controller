"""Privacy-safe diagnostics for Central Heating Controller."""

from typing import Any

from homeassistant.components.diagnostics import REDACTED
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ACTIVE_HVAC_MODE,
    CONF_ARRIVAL_TIME,
    CONF_CLIMATE,
    CONF_DESTINATION,
    CONF_ECO_TEMP,
    CONF_FALLBACK_MINUTES,
    CONF_GAS_CONSUMPTION,
    CONF_HIGH_TEMP,
    CONF_HOME_ZONE,
    CONF_LOW_TEMP,
    CONF_MAX_WARMUP_MINUTES,
    CONF_PERSONS,
    CONF_WEATHER,
    CONF_OUTDOOR_TEMP,
    CONF_HEATING_ACTIVITY,
)
from .models import ControllerRuntimeData

_ENTITY_KEYS = (
    CONF_CLIMATE,
    CONF_PERSONS,
    CONF_HOME_ZONE,
    CONF_WEATHER,
    CONF_OUTDOOR_TEMP,
    CONF_HEATING_ACTIVITY,
    CONF_DESTINATION,
    CONF_ARRIVAL_TIME,
)
_SAFE_OPTION_KEYS = {
    CONF_ACTIVE_HVAC_MODE,
    CONF_HIGH_TEMP,
    CONF_LOW_TEMP,
    CONF_ECO_TEMP,
    CONF_FALLBACK_MINUTES,
    CONF_MAX_WARMUP_MINUTES,
}
_INVALID_STATES = {"unknown", "unavailable"}


def _available(state: State | None) -> bool:
    """Return whether an entity currently has a usable state."""
    return state is not None and state.state not in _INVALID_STATES


def _redacted_entry_data(entry: ConfigEntry) -> dict[str, Any]:
    """Return entry data with no entity identifiers."""
    return {
        key: REDACTED if entry.data.get(key) is not None else None
        for key in _ENTITY_KEYS
        if key in entry.data
    }


def _redacted_entry_options(entry: ConfigEntry) -> dict[str, Any]:
    """Return only explicitly approved settings, redacting all other values."""
    return {
        key: (value if key in _SAFE_OPTION_KEYS else REDACTED if value is not None else None)
        for key, value in entry.options.items()
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry[ControllerRuntimeData],
) -> dict[str, Any]:
    """Return useful controller diagnostics without location or journey data."""
    coordinator = entry.runtime_data.coordinator
    config = coordinator.config
    state = coordinator.data
    people = config.get(CONF_PERSONS, ())
    arrival_entity = config.get(CONF_ARRIVAL_TIME)
    blast_until = coordinator.persistent_state.blast_until

    return {
        "entry": {
            "data": _redacted_entry_data(entry),
            "options": _redacted_entry_options(entry),
        },
        "controller": {
            "status": state.status.value if state is not None else None,
            "reason": state.result.reason if state is not None else None,
            "auto_mode": coordinator.persistent_state.auto_mode,
            "blast_active": (blast_until is not None and blast_until > dt_util.utcnow()),
            "learned_sample_count": coordinator.thermal_model.sample_count,
            "learned_rate": state.learned_rate if state is not None else None,
            "warmup_source": state.warmup_source if state is not None else "fallback",
            "legacy_learning": {
                "learned_sample_count": coordinator.persistent_state.learned_sample_count,
                "learned_rate": coordinator.persistent_state.learned_rate,
            },
        },
        "learning": {
            "early_start": coordinator.persistent_state.smart_control_enabled,
            "proven": coordinator.persistent_state.smart_control_proven,
            "thermostat_step_c": coordinator.thermal_model.resolution,
            "heat_gain_c_per_hour": coordinator.thermal_model.heat_gain_c_per_hour,
            "heat_loss_per_hour": coordinator.thermal_model.heat_loss_per_hour,
            "response_minutes": coordinator.thermal_model.lag_minutes,
            "checks": [
                {key: check.get(key) for key in ("key", "passed", "detail")}
                for check in (state.smart_readiness.get("checks", []) if state is not None else [])
            ],
        },
        "gas": {
            "missing": coordinator.gas_missing(),
            **{key: coordinator.heating_cost_model.calibration().get(key) for key in (
                "reason", "sample_count", "heating_samples", "nonheating_samples", "distinct_dates",
                "method", "heat_kw", "baseline_kw", "latest_interval_end")},
        } if config.get(CONF_GAS_CONSUMPTION) else None,
        "entity_availability": {
            CONF_CLIMATE: _available(hass.states.get(config[CONF_CLIMATE])),
            CONF_PERSONS: bool(people)
            and all(_available(hass.states.get(entity_id)) for entity_id in people),
            CONF_HOME_ZONE: _available(hass.states.get(config[CONF_HOME_ZONE])),
            CONF_DESTINATION: _available(hass.states.get(config[CONF_DESTINATION])),
            CONF_ARRIVAL_TIME: (
                _available(hass.states.get(arrival_entity)) if arrival_entity else None
            ),
        },
        "sensitive_state": {
            "arrival_time": REDACTED,
            "preheat_start_time": REDACTED,
            "blast_until": REDACTED,
            "manual_override_fingerprint": REDACTED,
        },
    }

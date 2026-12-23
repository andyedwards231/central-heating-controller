"""Central Heating Controller integration."""

import json
import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.start import async_at_started
from homeassistant.core import HomeAssistant, ServiceCall, callback

from .const import (
    CONF_LOW_TEMP,
    CONF_SMART_COMFORT_SCHEDULE,
    CONF_SMART_NIGHT_TEMPERATURE,
    DOMAIN,
    HEAT_BLAST_MINUTES,
    MAX_BOOST_MINUTES,
    MIN_BOOST_MINUTES,
    OLD_CONF_SCHEDULE,
    OLD_CONF_SMART_DAYTIME_DROP,
    OLD_CONF_SMART_SCHEDULE_ENABLED,
    PLATFORMS,
    WEEKDAYS,
)
from .coordinator import ControllerCoordinator
from .models import ControllerRuntimeData
from .panel import async_hide_panel, async_setup_panel_files, async_show_panel
from .repairs import delete_entry_issues

_LOGGER = logging.getLogger(__name__)

_TARGET = {vol.Optional("entity_id"): cv.entity_ids}
_BOOST_SCHEMA = vol.Schema(_TARGET | {
    vol.Optional("minutes", default=HEAT_BLAST_MINUTES): vol.All(
        vol.Coerce(int), vol.Range(min=MIN_BOOST_MINUTES, max=MAX_BOOST_MINUTES)
    ),
})
_COMFORT_TIMES_SCHEMA = vol.Schema(_TARGET | {
    vol.Optional("weekly_schedule"): dict,
    vol.Optional("night_start"): str,
    vol.Optional("night_end"): str,
    vol.Optional("comfort_temperature"): vol.Coerce(float),
    vol.Optional("daytime_temperature"): vol.Coerce(float),
    vol.Optional("night_temperature"): vol.Coerce(float),
    vol.Optional("away_temperature"): vol.Coerce(float),
})

type CentralHeatingConfigEntry = ConfigEntry[ControllerRuntimeData]


def _controller(hass: HomeAssistant, entity_ids: list[str] | None) -> ControllerCoordinator:
    """Find the controller a service call is for; with only one, no need to say."""
    if entity_ids:
        registry = er.async_get(hass)
        found = [registry.async_get(entity_id) for entity_id in entity_ids]
        entry_ids = {item.config_entry_id for item in found if item is not None and item.platform == DOMAIN}
        if len(entry_ids) != 1 or any(item is None or item.platform != DOMAIN for item in found):
            raise HomeAssistantError(
                "entity_id must identify entities from one Central Heating Controller entry"
            )
        entry = hass.config_entries.async_get_entry(entry_ids.pop())
    else:
        entries = hass.config_entries.async_entries(DOMAIN)
        if len(entries) != 1:
            raise HomeAssistantError("Choose an entity_id to say which controller to use")
        entry = entries[0]
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        raise HomeAssistantError("The selected controller is not loaded")
    return entry.runtime_data.coordinator


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register the services and the files behind the Heating screen."""
    async def boost(call: ServiceCall) -> None:
        await _controller(hass, call.data.get("entity_id")).async_start_blast(call.data["minutes"])

    async def stop_boost(call: ServiceCall) -> None:
        await _controller(hass, call.data.get("entity_id")).async_stop_blast()

    async def set_comfort_times(call: ServiceCall) -> None:
        changes = {key: value for key, value in call.data.items() if key != "entity_id"}
        await _controller(hass, call.data.get("entity_id")).async_update_comfort_times(changes)

    hass.services.async_register(DOMAIN, "boost", boost, schema=_BOOST_SCHEMA)
    hass.services.async_register(DOMAIN, "stop_boost", stop_boost, schema=vol.Schema(_TARGET))
    hass.services.async_register(
        DOMAIN, "set_comfort_times", set_comfort_times, schema=_COMFORT_TIMES_SCHEMA
    )
    await async_setup_panel_files(hass)
    return True


def _without_old_schedule(values: dict) -> dict:
    """Drop the schedule helper and settings that came with it."""
    return {
        key: value for key, value in values.items()
        if key not in (OLD_CONF_SCHEDULE, OLD_CONF_SMART_SCHEDULE_ENABLED, OLD_CONF_SMART_DAYTIME_DROP)
    }


async def async_migrate_entry(hass: HomeAssistant, entry: CentralHeatingConfigEntry) -> bool:
    """Upgrade saved settings.

    Version 2 heats to the comfort times alone. Times that were already set are
    kept exactly; a timetable that was never filled in used to mean "follow the
    schedule helper" and now means the default times.
    """
    if entry.version > 2:
        return False
    if entry.version == 1:
        data, options = _without_old_schedule(entry.data), _without_old_schedule(entry.options)
        for values in (data, options):
            if CONF_SMART_COMFORT_SCHEDULE in values:
                try:
                    week = json.loads(values[CONF_SMART_COMFORT_SCHEDULE])
                except (TypeError, ValueError):
                    week = {}
                used = isinstance(week, dict) and any(week.values())
                values[CONF_SMART_COMFORT_SCHEDULE] = json.dumps(
                    {day: week.get(day, []) for day in WEEKDAYS} if used else {}, separators=(",", ":"))
            low, night = values.get(CONF_LOW_TEMP), values.get(CONF_SMART_NIGHT_TEMPERATURE)
            if low is not None and (night is None or night > low):
                # Nights used to be kept at the low temperature.
                values[CONF_SMART_NIGHT_TEMPERATURE] = low
        ir.async_delete_issue(hass, DOMAIN, f"{entry.entry_id}_{OLD_CONF_SCHEDULE}")
        hass.config_entries.async_update_entry(entry, data=data, options=options, version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: CentralHeatingConfigEntry) -> bool:
    """Set up a Central Heating Controller config entry."""
    coordinator = ControllerCoordinator(hass, entry)
    try:
        await coordinator.async_setup()
    except BaseException:
        try:
            await coordinator.async_shutdown()
        except Exception:
            _LOGGER.exception("Failed to clean up coordinator after setup failure")
        raise
    entry.runtime_data = ControllerRuntimeData(coordinator)
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        try:
            await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        except Exception:
            _LOGGER.exception("Failed to unload partially forwarded controller platforms")
        try:
            await coordinator.async_shutdown()
        except Exception:
            _LOGGER.exception("Failed to clean up coordinator after platform setup failure")
        raise
    entry.async_on_unload(entry.add_update_listener(async_update_listener))
    await async_show_panel(hass, entry)

    @callback
    def catch_up(_: HomeAssistant) -> None:
        entry.async_create_background_task(
            hass, coordinator.async_catch_up(), "central_heating_controller history")

    entry.async_on_unload(async_at_started(hass, catch_up))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CentralHeatingConfigEntry) -> bool:
    """Unload platforms before shutting down coordinator resources."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.coordinator.async_shutdown()
        if entry.disabled_by is not None:
            async_hide_panel(hass, entry)
    return unloaded


async def async_update_listener(hass: HomeAssistant, entry: CentralHeatingConfigEntry) -> None:
    """Reload when the heating's settings changed, but not for rooms or edits already in use."""
    coordinator = getattr(getattr(entry, "runtime_data", None), "coordinator", None)
    applied = getattr(coordinator, "settings_applied", None)
    if callable(applied) and applied() is True:
        coordinator.async_show_rooms()
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_entry(hass: HomeAssistant, entry: CentralHeatingConfigEntry) -> None:
    """Delete the screen and repair issues when a config entry is removed."""
    async_hide_panel(hass, entry)
    delete_entry_issues(hass, entry)


__all__ = (
    "DOMAIN",
    "CentralHeatingConfigEntry",
    "async_migrate_entry",
    "async_remove_entry",
    "async_setup_entry",
    "async_unload_entry",
    "async_update_listener",
)

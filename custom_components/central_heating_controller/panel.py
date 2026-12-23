"""The Heating screen: its sidebar entry, its files and its live feed."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, MAX_BOOST_MINUTES, MIN_BOOST_MINUTES
from .dashboard import dashboard, native_unit
from .past import async_past_day
from .rooms import STEPS, async_rooms_history

_REFRESH = timedelta(minutes=1)
_FILES = Path(__file__).parent / "frontend"
_FILES_URL = f"/{DOMAIN}_files"
_ELEMENT = "central-heating-panel"
_URL_PATH = "central-heating"
_TITLE = "Heating"
_ICON = "mdi:radiator"
_PANELS: HassKey[dict[str, str]] = HassKey(f"{DOMAIN}_panels")


def _version() -> str:
    """Fingerprint the screen's code, so browsers never keep an old copy."""
    return hashlib.sha256((_FILES / "panel.js").read_bytes()).hexdigest()[:12]


async def async_setup_panel_files(hass: HomeAssistant) -> None:
    """Serve the screen's files and accept its messages, once."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(_FILES_URL, str(_FILES), cache_headers=True)]
    )
    for command in (ws_subscribe, ws_past_day, ws_rooms, ws_set_mode, ws_boost, ws_set_times, ws_early_start):
        websocket_api.async_register_command(hass, command)


async def async_show_panel(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Add this controller's screen to the sidebar.

    It stays through reloads, so saving a setting never closes the screen.
    """
    panels = hass.data.setdefault(_PANELS, {})
    if entry.entry_id in panels:
        return
    path = _URL_PATH
    if frontend.async_panel_exists(hass, path):
        path = f"{_URL_PATH}-{entry.entry_id[-6:].lower()}"
        if frontend.async_panel_exists(hass, path):
            return
    version = await hass.async_add_executor_job(_version)
    await panel_custom.async_register_panel(
        hass, frontend_url_path=path, webcomponent_name=_ELEMENT,
        sidebar_title=_TITLE, sidebar_icon=_ICON,
        module_url=f"{_FILES_URL}/panel.js?v={version}",
        config={"entry_id": entry.entry_id}, handle_safe_area=True,
    )
    panels[entry.entry_id] = path


@callback
def async_hide_panel(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove this controller's screen from the sidebar."""
    if (path := hass.data.get(_PANELS, {}).pop(entry.entry_id, None)) is not None:
        frontend.async_remove_panel(hass, path)


def _coordinator(hass: HomeAssistant, entry_id: str):
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        raise HomeAssistantError("Heating is still starting up")
    return entry.runtime_data.coordinator


def _command(name: str, fields: dict | None = None):
    """Register a message that changes something and answers when it is done."""
    def decorate(action):
        @websocket_api.websocket_command(
            {vol.Required("type"): f"{DOMAIN}/{name}", vol.Required("entry_id"): str} | (fields or {})
        )
        @websocket_api.async_response
        async def handle(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
            try:
                coordinator = _coordinator(hass, msg["entry_id"])
                await action(coordinator, msg)
            except HomeAssistantError as err:
                connection.send_error(msg["id"], "failed", str(err))
                return
            connection.send_result(msg["id"], dashboard(coordinator))
        return handle
    return decorate


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/subscribe", vol.Required("entry_id"): str}
)
@callback
def ws_subscribe(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Send the screen a fresh snapshot now and after every update."""
    try:
        coordinator = _coordinator(hass, msg["entry_id"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_ready", str(err))
        return

    @callback
    def send() -> None:
        connection.send_message(websocket_api.event_message(msg["id"], dashboard(coordinator)))

    # Rooms and the time move on even when nothing about the heating changed.
    stop_clock = async_track_time_interval(hass, callback(lambda _: send()), _REFRESH, cancel_on_shutdown=True)

    @callback
    def closed() -> None:
        """Tell the screen to subscribe again after the integration reloads."""
        stop_clock()
        connection.send_message(websocket_api.event_message(msg["id"], None))

    unsubscribe = coordinator.async_add_listener(send)
    stop_watching = coordinator.async_on_closed(closed)

    @callback
    def stop() -> None:
        unsubscribe()
        stop_watching()
        stop_clock()

    connection.subscriptions[msg["id"]] = stop
    connection.send_result(msg["id"])
    send()


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/past_day", vol.Required("entry_id"): str,
    vol.Required("date"): vol.All(str, vol.Coerce(date.fromisoformat)),
})
@websocket_api.async_response
async def ws_past_day(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Answer with one of the last days."""
    try:
        connection.send_result(msg["id"], await async_past_day(_coordinator(hass, msg["entry_id"]), msg["date"]))
    except (HomeAssistantError, ValueError) as err:
        connection.send_error(msg["id"], "failed", str(err))


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/rooms", vol.Required("entry_id"): str,
    vol.Required("days"): vol.In(tuple(STEPS)), vol.Optional("room"): str,
})
@websocket_api.async_response
async def ws_rooms(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Answer with the last days of the rooms."""
    try:
        coordinator = _coordinator(hass, msg["entry_id"])
        connection.send_result(msg["id"], await async_rooms_history(
            hass, coordinator.entry, native_unit(coordinator)[1], msg["days"], msg.get("room")))
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "failed", str(err))


@_command("set_mode", {vol.Required("mode"): vol.In(("auto", "away", "off"))})
async def ws_set_mode(coordinator, msg) -> None:
    """Change between Auto, Away and Off."""
    await coordinator.async_set_controller_mode(msg["mode"])


@_command("boost", {vol.Required("minutes"): vol.Any(
    0, vol.All(int, vol.Range(min=MIN_BOOST_MINUTES, max=MAX_BOOST_MINUTES)))})
async def ws_boost(coordinator, msg) -> None:
    """Start a boost, or stop one with 0 minutes."""
    if msg["minutes"]:
        await coordinator.async_start_blast(msg["minutes"])
    else:
        await coordinator.async_stop_blast()


@_command("set_times", {vol.Required("changes"): vol.Schema({
    vol.Optional("weekly_schedule"): dict,
    vol.Optional("night_start"): str,
    vol.Optional("night_end"): str,
    vol.Optional("comfort_temperature"): vol.Coerce(float),
    vol.Optional("daytime_temperature"): vol.Coerce(float),
    vol.Optional("night_temperature"): vol.Coerce(float),
    vol.Optional("away_temperature"): vol.Coerce(float),
})})
async def ws_set_times(coordinator, msg) -> None:
    """Save comfort times, night hours or temperatures."""
    await coordinator.async_update_comfort_times(msg["changes"])


@_command("early_start", {vol.Required("enabled"): bool})
async def ws_early_start(coordinator, msg) -> None:
    """Allow or forbid starting early."""
    await coordinator.async_set_smart_control(msg["enabled"])

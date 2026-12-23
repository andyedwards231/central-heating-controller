"""Rooms: added in the settings, shown on the screen, never part of control."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.components.recorder import get_instance
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from custom_components.central_heating_controller.const import DOMAIN
from custom_components.central_heating_controller.dashboard import dashboard
from custom_components.central_heating_controller.rooms import _summary
from tests.test_entities import _entry, _set_states

CELSIUS = {"unit_of_measurement": "°C", "device_class": "temperature"}
PERCENT = {"unit_of_measurement": "%", "device_class": "humidity"}
BEDROOM = {"name": "Bedroom", "temperature_entity": "sensor.bedroom", "humidity_entity": "sensor.bedroom_humidity"}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations) -> None:
    """Start the database first: Home Assistant's own fixtures insist on it."""


@pytest.fixture
async def entry(hass, hass_storage):
    _set_states(hass)
    hass.states.async_set("sensor.bedroom", "18.5", CELSIUS)
    hass.states.async_set("sensor.bedroom_humidity", "55", PERCENT)
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry
    await hass.config_entries.async_unload(entry.entry_id)


async def _add(hass, entry, **fields):
    flow = await hass.config_entries.subentries.async_init((entry.entry_id, "room"), context={"source": "user"})
    assert (flow["type"], flow["step_id"]) == ("form", "user")
    result = await hass.config_entries.subentries.async_configure(flow["flow_id"], fields)
    await hass.async_block_till_done()
    return result


def _shown(entry):
    return [{key: room[key] for key in ("name", "measures", "temperature", "humidity")}
            for room in dashboard(entry.runtime_data.coordinator)["rooms"]]


async def _ask(client, entry, **fields):
    await client.send_json_auto_id({"type": f"{DOMAIN}/rooms", "entry_id": entry.entry_id} | fields)
    return await client.receive_json()


async def test_a_room_can_be_added_changed_and_removed_without_touching_the_heating(hass, entry):
    coordinator = entry.runtime_data.coordinator
    settings = (dict(entry.data), dict(entry.options))
    seen = []
    stop = coordinator.async_add_listener(lambda: seen.append(_shown(entry)))
    with patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload:
        assert (await _add(hass, entry, **BEDROOM))["type"] == "create_entry"
        expected = {"name": "Bedroom", "measures": ["temperature", "humidity"], "temperature": 18.5, "humidity": 55.0}
        # An open screen hears about it at once.
        assert _shown(entry) == [expected] and seen[-1] == [expected]

        room_id = next(iter(entry.subentries))
        flow = await hass.config_entries.subentries.async_init(
            (entry.entry_id, "room"), context={"source": "reconfigure", "subentry_id": room_id})
        assert flow["step_id"] == "reconfigure"
        result = await hass.config_entries.subentries.async_configure(
            flow["flow_id"], {"name": "Main bedroom", "temperature_entity": "sensor.bedroom"})
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()
        expected = {"name": "Main bedroom", "measures": ["temperature"], "temperature": 18.5, "humidity": None}
        assert _shown(entry) == [expected] and seen[-1] == [expected]

        hass.config_entries.async_remove_subentry(entry, room_id)
        await hass.async_block_till_done()
        assert _shown(entry) == [] == seen[-1]
    stop()
    reload.assert_not_awaited()
    assert entry.runtime_data.coordinator is coordinator
    assert (dict(entry.data), dict(entry.options)) == settings


async def test_a_room_shows_at_once_after_a_change_on_the_screen(hass, entry, hass_ws_client):
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/early_start", "entry_id": entry.entry_id, "enabled": True})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    seen = []
    stop = entry.runtime_data.coordinator.async_add_listener(lambda: seen.append(_shown(entry)))
    await _add(hass, entry, **BEDROOM)
    stop()
    assert [room["name"] for room in seen[-1]] == ["Bedroom"]


async def test_changed_heating_settings_still_reload(hass, entry):
    with patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload:
        hass.config_entries.async_update_entry(entry, options=dict(entry.options) | {"eco_temperature": 13.0})
        await hass.async_block_till_done()
    reload.assert_awaited_once()


async def test_mistakes_are_explained_and_can_be_put_right(hass, entry):
    await _add(hass, entry, **BEDROOM)
    for fields, errors in (
        ({"name": "bedroom ", "temperature_entity": "sensor.bedroom"}, {"name": "name_used"}),
        ({"name": "  ", "temperature_entity": "sensor.bedroom"}, {"name": "name_required"}),
        ({"name": "Loft"}, {"base": "sensor_required"}),
        ({"name": "Loft", "humidity_entity": "sensor.gone"}, {"humidity_entity": "entity_not_found"}),
    ):
        result = await _add(hass, entry, **fields)
        assert result["errors"] == errors
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Loft", "humidity_entity": "sensor.bedroom_humidity"})
    assert result["type"] == "create_entry"
    assert [room["name"] for room in _shown(entry)] == ["Bedroom", "Loft"]


async def test_readings_are_shown_in_the_thermostats_unit_and_never_made_up(hass, entry):
    hass.states.async_set("sensor.loft", "50", {"unit_of_measurement": "°F", "device_class": "temperature"})
    await _add(hass, entry, name="Loft", temperature_entity="sensor.loft", humidity_entity="sensor.bedroom_humidity")
    await _add(hass, entry, name="Hall", temperature_entity="climate.hallway")
    hall = hass.states.get("climate.hallway").attributes["current_temperature"]
    assert [room["temperature"] for room in _shown(entry)] == [10.0, hall]
    for value in ("unavailable", "unknown", "nan", "", "damp"):
        hass.states.async_set("sensor.loft", value, CELSIUS)
        hass.states.async_set("sensor.bedroom_humidity", value, PERCENT)
        assert (_shown(entry)[0]["temperature"], _shown(entry)[0]["humidity"]) == (None, None)
    hass.states.async_remove("sensor.loft")
    assert _shown(entry)[0]["temperature"] is None


async def test_history_comes_from_home_assistants_real_database(hass, entry, hass_ws_client):
    """Recorded states are not quite like live ones, so this uses the real thing."""
    await _add(hass, entry, **BEDROOM)
    await _add(hass, entry, name="Hall", temperature_entity="climate.hallway")
    for value, humidity in ((19.5, 60), (17.0, 48)):
        hass.states.async_set("sensor.bedroom", str(value), CELSIUS)
        hass.states.async_set("sensor.bedroom_humidity", str(humidity), PERCENT)
    await async_wait_recording_done(hass)
    assert get_instance(hass) is not None
    client = await hass_ws_client(hass)
    bedroom, hall = entry.subentries
    later = dt_util.utcnow() + timedelta(hours=1)
    with patch("custom_components.central_heating_controller.rooms.dt_util.utcnow", return_value=later):
        result = (await _ask(client, entry, days=1))["result"]
        week = (await _ask(client, entry, days=7, room=bedroom))["result"]
    assert set(result["rooms"]) == {bedroom, hall}
    stats = result["rooms"][bedroom]
    assert (stats["temperature"]["low"], stats["temperature"]["high"]) == (17.0, 19.5)
    assert (stats["humidity"]["low"], stats["humidity"]["high"]) == (48, 60)
    assert len(stats["rows"]) == 144 and stats["rows"][0][1:] == [None, None] and stats["rows"][-1][1:] == [17.0, 48]
    assert result["rooms"][hall]["temperature"] and result["rooms"][hall]["humidity"] is None
    assert set(week["rooms"]) == {bedroom} and len(week["rooms"][bedroom]["rows"]) == 168
    assert (await _ask(client, entry, days=400))["error"]["code"] == "invalid_format"
    assert (await _ask(client, entry, days=7, room="gone"))["result"]["rooms"] == {}


def test_averages_weigh_time_and_skip_silence():
    start = dt_util.utcnow().replace(microsecond=0)
    minute = lambda count: start + timedelta(minutes=count)  # noqa: E731
    # 10 for a long time before, then 20 from minute 5, nothing from 20 to 40.
    signal = [(minute(-60), 10.0), (minute(5), 20.0), (minute(20), None), (minute(40), 16.0)]
    averages, stats = _summary(signal, start, minute(55), timedelta(minutes=10))
    assert averages == [15.0, 20.0, None, None, 16.0, 16.0]
    assert stats["average"] == pytest.approx((5 * 10 + 15 * 20 + 15 * 16) / 35)
    assert (stats["low"], stats["low_at"]) == (10.0, start.timestamp())
    assert (stats["high"], stats["high_at"]) == (20.0, minute(5).timestamp())
    assert _summary([], start, minute(20), timedelta(minutes=10)) == ([None, None], None)

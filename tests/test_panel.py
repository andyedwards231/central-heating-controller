"""The Heating screen: what it is sent and what its buttons do."""

import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.components import frontend
from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.components.climate import DATA_COMPONENT
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, UnitOfTemperature
from homeassistant.core import CoreState
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.central_heating_controller.const import DOMAIN
from custom_components.central_heating_controller.dashboard import dashboard
from custom_components.central_heating_controller.models import PersistentState
from tests.test_entities import _entry, _set_states

PANEL = "central-heating"


class Thermostat(ClimateEntity):
    """A thermostat that does as it is told."""

    _attr_name = "Hallway"
    _attr_should_poll = False
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_hvac_mode = HVACMode.HEAT
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_min_temp, _attr_max_temp, _attr_target_temperature_step = 5.0, 25.0, 0.5
    _attr_target_temperature, _attr_current_temperature = 17.0, 18.0

    def __init__(self):
        self.entity_id = "climate.hallway"

    async def async_set_hvac_mode(self, hvac_mode):
        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs):
        self._attr_target_temperature = kwargs["temperature"]
        self.async_write_ha_state()


@pytest.fixture
async def heating(hass, hass_storage):
    """A running controller with a working thermostat, as after a normal start."""
    _set_states(hass, include_climate=False)
    assert await async_setup_component(hass, "climate", {})
    thermostat = Thermostat()
    await hass.data[DATA_COMPONENT].async_add_entities([thermostat])
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry, thermostat
    if hass.config_entries.async_get_entry(entry.entry_id):
        await hass.config_entries.async_unload(entry.entry_id)


async def _open(client, entry):
    """Open the screen and return its first snapshot."""
    await client.send_json_auto_id({"type": f"{DOMAIN}/subscribe", "entry_id": entry.entry_id})
    assert (await client.receive_json())["success"]
    return (await client.receive_json())["event"]


async def _ask(client, entry, name, **fields):
    """Press something on the screen; skip the live updates that arrive meanwhile."""
    await client.send_json_auto_id({"type": f"{DOMAIN}/{name}", "entry_id": entry.entry_id} | fields)
    while (message := await client.receive_json())["type"] != "result":
        pass
    return message


async def test_the_screen_is_in_the_sidebar_and_its_code_is_served(hass, heating, hass_client):
    entry, _ = heating
    panel = hass.data[frontend.DATA_PANELS][PANEL]
    assert (panel.sidebar_title, panel.sidebar_icon) == ("Heating", "mdi:radiator")
    assert panel.config["entry_id"] == entry.entry_id
    client = await hass_client()
    page = await client.get(panel.config["_panel_custom"]["module_url"])
    assert page.status == 200
    assert "central-heating-panel" in await page.text()
    assert (await client.get(f"/{DOMAIN}_files/figtree.woff2")).status == 200


async def test_it_stays_through_a_reload_and_goes_when_the_integration_does(hass, heating):
    entry, _ = heating
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert PANEL in hass.data[frontend.DATA_PANELS]
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert PANEL not in hass.data[frontend.DATA_PANELS]


async def test_removing_after_a_restart_leaves_no_error_behind(hass, hass_storage, caplog):
    _set_states(hass)
    hass.set_state(CoreState.starting)
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert "Unable to remove unknown" not in caplog.text


async def test_the_first_snapshot_has_everything_the_screen_draws(hass, heating, hass_ws_client):
    entry, _ = heating
    data = await _open(await hass_ws_client(hass), entry)
    json.dumps(data, allow_nan=False)
    assert (data["mode"], data["unit"], data["inside"]) == ("auto", "°C", 18.0)
    assert data["boost"] is None
    assert data["temperatures"] == {"comfort": 20.0, "daytime": 17.0, "night": 16.0, "away": 14.0,
                                    "min": 5.0, "max": 25.0, "step": 0.5}
    # Times that were never set are the default ones.
    assert data["times"]["week"]["monday"] == [{"start": "07:00", "end": "09:00"},
                                               {"start": "17:00", "end": "22:00"}]
    assert len(data["days"]) == 7
    assert data["gas"] == {"configured": False, "known": False, "missing": None, "so_far": None, "today": None, "yesterday": None}
    assert data["forecast_problem"] == "no_weather"
    assert [step["name"] for step in data["learning"]["steps"]] == [
        "warm_ups", "response", "holding", "ahead_1h", "ahead_6h", "ahead_24h"]
    assert (data["learning"]["ready"], data["learning"]["enabled"]) == (False, True)


async def test_every_button_does_its_job(hass, heating, hass_ws_client):
    entry, thermostat = heating
    client = await hass_ws_client(hass)
    await _open(client, entry)

    result = (await _ask(client, entry, "boost", minutes=30))["result"]
    assert result["status"] == "heat_blast"
    assert result["boost"]["target"] == result["target"] == 21.0
    assert 29 * 60 <= result["boost"]["until"] - result["now"] <= 30 * 60
    assert thermostat.target_temperature == 21.0
    assert (await _ask(client, entry, "boost", minutes=0))["result"]["boost"] is None
    assert thermostat.target_temperature < 21.0

    for mode in ("away", "off", "auto"):
        assert (await _ask(client, entry, "set_mode", mode=mode))["result"]["mode"] == mode
        assert thermostat.hvac_mode == ("off" if mode == "off" else "heat")
        if mode == "away":
            assert thermostat.target_temperature == 14.0

    week = {"monday": [{"start": "06:30", "end": "08:15"}], "sunday": []}
    result = (await _ask(client, entry, "set_times", changes={
        "weekly_schedule": week, "night_temperature": 15, "night_start": "22:30"}))["result"]
    assert result["times"]["week"]["monday"] == week["monday"]
    assert result["times"]["week"]["sunday"] == []
    assert result["times"]["night_start"] == "22:30"
    assert result["temperatures"]["night"] == 15

    result = (await _ask(client, entry, "early_start", enabled=False))["result"]
    assert result["learning"]["enabled"] is False


async def test_a_boost_works_with_the_heating_off_and_hands_back(hass, heating, hass_ws_client):
    entry, thermostat = heating
    client = await hass_ws_client(hass)
    await _ask(client, entry, "set_mode", mode="off")
    assert thermostat.hvac_mode == "off"
    await _ask(client, entry, "boost", minutes=60)
    assert (thermostat.hvac_mode, thermostat.target_temperature) == ("heat", 21.0)
    later = dt_util.utcnow() + timedelta(minutes=61)
    with patch("custom_components.central_heating_controller.coordinator.dt_util.utcnow", return_value=later):
        await entry.runtime_data.coordinator.async_refresh()
    assert thermostat.hvac_mode == "off"


async def test_a_boost_in_an_already_warm_house_goes_one_degree_above_the_room(hass, heating):
    entry, thermostat = heating
    coordinator = entry.runtime_data.coordinator
    for room, expected in ((21.3, 22.5), (24.8, 25.0), (18.0, 21.0)):
        thermostat._attr_current_temperature = room
        thermostat.async_write_ha_state()
        await coordinator.async_start_blast(30)
        assert coordinator.data.result.target_temperature == expected


async def test_bad_requests_are_refused_in_plain_words(hass, heating, hass_ws_client):
    entry, _ = heating
    client = await hass_ws_client(hass)
    answer = await _ask(client, entry, "set_times", changes={"night_temperature": 24})
    assert answer["error"]["message"].startswith("Night can't be warmer than comfort")
    for name, fields in (("boost", {"minutes": 1000}), ("boost", {"minutes": -5}), ("set_mode", {"mode": "party"}),
                         ("set_times", {"changes": {"something": 1}}), ("early_start", {"enabled": "maybe"})):
        assert (await _ask(client, entry, name, **fields))["error"]["code"] == "invalid_format"
    await client.send_json_auto_id({"type": f"{DOMAIN}/subscribe", "entry_id": "unknown"})
    assert (await client.receive_json())["error"]["code"] == "not_ready"


async def test_an_open_screen_follows_changes_and_reconnects_after_a_reload(hass, heating, hass_ws_client):
    entry, _ = heating
    client = await hass_ws_client(hass)
    assert (await _open(client, entry))["mode"] == "auto"
    await entry.runtime_data.coordinator.async_set_controller_mode("away")
    assert (await client.receive_json())["event"]["mode"] == "away"

    assert await hass.config_entries.async_reload(entry.entry_id)
    while (event := (await client.receive_json())["event"]) is not None:
        assert event["mode"] == "away"
    assert (await _open(client, entry))["mode"] == "away"


async def test_costs_time_on_and_periods_add_up(hass, heating, freezer):
    """Costs so far plus what is still expected make up the day."""
    entry, _ = heating
    await hass.config.async_set_time_zone("Europe/London")
    zone = dt_util.get_time_zone("Europe/London")
    freezer.move_to(datetime(2026, 1, 20, 12, 2, tzinfo=zone))
    coordinator = entry.runtime_data.coordinator
    coordinator.history._zone = zone
    now = dt_util.utcnow()
    midnight = datetime(2026, 1, 20, tzinfo=zone)
    coordinator.history.days = {}
    signal = [(midnight - timedelta(days=1), 0.0), (midnight - timedelta(hours=17), 1.0),
              (midnight - timedelta(hours=14), 0.0), (midnight + timedelta(hours=7), 1.0),
              (midnight + timedelta(hours=9), 0.0)]
    coordinator.history.fill_from(now, signal)
    coordinator._cost_forecast = [
        {"datetime": (now + timedelta(minutes=5 * step)).isoformat(),
         "heating_demand_percent": 100 if 60 <= step < 120 else 0} for step in range(289)]
    coordinator.thermal_model._demand_seen = None
    with (patch.object(type(coordinator.heating_cost_model), "gas_kwh_per_demand_hour", 10.0),
          patch.object(coordinator, "gas_rate", return_value=0.07)):
        data = dashboard(coordinator)
    assert (data["on"]["so_far"], data["on"]["today"], data["on"]["yesterday"]) == (120, 420, 180)
    assert data["gas"]["so_far"] == 1.40
    assert data["gas"]["today"] == pytest.approx(1.40 + 5 * 0.70, abs=0.01)
    assert data["gas"]["yesterday"] == 2.10
    assert [day["cost"] for day in data["days"][:5]] == [None] * 5
    clock = [(datetime.fromtimestamp(p["start"], zone).strftime("%H:%M"),
              datetime.fromtimestamp(p["end"], zone).strftime("%H:%M"), p["state"], p["day"])
             for p in data["periods"]]
    # The five-minute forecast steps from 12:02 are shown on the five minutes.
    assert clock == [("17:00", "22:00", "next", "today")]


async def test_only_the_last_seven_days_can_be_opened(hass, heating, hass_ws_client):
    entry, _ = heating
    client = await hass_ws_client(hass)
    history = entry.runtime_data.coordinator.history
    today = history.local_date(dt_util.utcnow())
    for back in (0, 6):
        day = (today - timedelta(days=back)).isoformat()
        result = (await _ask(client, entry, "past_day", date=day))["result"]
        # Nothing was recorded in this test home, which is not an error.
        assert (result["date"], result["rows"], result["periods"]) == (day, [], [])
    for back in (-1, 7):
        answer = await _ask(client, entry, "past_day", date=(today - timedelta(days=back)).isoformat())
        assert answer["error"]["message"] == "That day is not available"
    assert (await _ask(client, entry, "past_day", date="yesterday"))["error"]["code"] == "invalid_format"


V1_DATA = {"climate_entity": "climate.hallway", "person_entities": ["person.andy"], "home_zone_entity": "zone.home",
           "schedule_entity": "schedule.heating", "destination_entity": "sensor.destination",
           "arrival_time_entity": "sensor.eta"}
V1_OPTIONS = {"active_hvac_mode": "heat", "high_temperature": 20.0, "low_temperature": 17.0, "eco_temperature": 14.0,
              "fallback_warmup_minutes": 60, "maximum_warmup_minutes": 180, "destination_home_value": None,
              "smart_schedule_enabled": True, "smart_daytime_drop": 2.0, "smart_night_start": "23:00",
              "smart_night_end": "07:00", "smart_night_temperature": 16.0}


@pytest.mark.parametrize(("stored", "night", "expected_week", "expected_night"), [
    ('{"monday":[{"start":"06:30","end":"08:00"}]}', 16.0,
     {"monday": [{"start": "06:30", "end": "08:00"}], "tuesday": []}, 16.0),
    ("{}", 18.5, {"monday": [{"start": "07:00", "end": "09:00"}, {"start": "17:00", "end": "22:00"}]}, 17.0),
    ('{"monday":[]}', None, {"tuesday": [{"start": "07:00", "end": "09:00"}, {"start": "17:00", "end": "22:00"}]}, 17.0),
    ("broken", 16.0, {"monday": [{"start": "07:00", "end": "09:00"}, {"start": "17:00", "end": "22:00"}]}, 16.0),
])
async def test_upgrading_keeps_set_times_and_drops_the_schedule_helper(
    hass, stored, night, expected_week, expected_night
):
    """1.9.1 settings become comfort times; without any, the default times."""
    _set_states(hass)
    options = V1_OPTIONS | {"smart_comfort_schedule": stored, "smart_night_temperature": night}
    if night is None:
        del options["smart_night_temperature"]
    entry = MockConfigEntry(domain=DOMAIN, version=1, data=V1_DATA,
                            options=V1_DATA | options, title="Central Heating Controller")
    entry.add_to_hass(hass)
    ir.async_create_issue(hass, DOMAIN, f"{entry.entry_id}_schedule_entity", is_fixable=False,
                          severity=ir.IssueSeverity.WARNING, translation_key="missing_entity")
    with patch("custom_components.central_heating_controller.storage.ControllerStore.async_load",
               AsyncMock(return_value=PersistentState())):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.version == 2
    assert not {"schedule_entity", "smart_schedule_enabled", "smart_daytime_drop"} & (set(entry.data) | set(entry.options))
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_schedule_entity") is None
    settings = entry.runtime_data.coordinator.smart_settings()
    assert settings["night_temperature"] == expected_night
    assert {day: settings["weekly_schedule"][day] for day in expected_week} == expected_week
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_settings_from_a_newer_version_are_left_alone(hass):
    entry = MockConfigEntry(domain=DOMAIN, version=3, data=V1_DATA, options=V1_OPTIONS)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.options == V1_OPTIONS

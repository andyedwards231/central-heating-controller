"""Tests for the hourly weather forecast adapter."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from custom_components.central_heating_controller.forecast_inputs import ForecastInputs


class FakeServices:
    def __init__(self, weather):
        self.weather = weather
        self.calls = 0
        self.fail = False

    async def async_call(self, domain, service, data, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("temporary failure")
        return self.weather


class FakeStates:
    def get(self, entity_id):
        if entity_id.startswith("weather."):
            return SimpleNamespace(state="", attributes={"temperature_unit": "°C"})
        return SimpleNamespace(state="50", attributes={"unit_of_measurement": "°F"})


def _inputs(weather, *, timezone_name="Europe/London"):
    hass = SimpleNamespace(
        services=FakeServices(weather),
        states=FakeStates(),
        config=SimpleNamespace(
            time_zone=timezone_name, units=SimpleNamespace(temperature_unit="°C")
        ),
    )
    return ForecastInputs(hass), hass.services


@pytest.mark.asyncio
async def test_interpolates_weather_and_corrects_to_live_outdoor_reading():
    now = datetime(2025, 1, 6, 12, tzinfo=timezone.utc)
    weather = {
        "forecast": [
            {"datetime": (now + timedelta(hours=h)).isoformat(), "temperature": float(h)}
            for h in range(0, 26)
        ]
    }
    adapter, _ = _inputs(weather)
    result = await adapter.async_load(now, "weather.home", "sensor.outdoor")
    assert result.available
    # 50°F is 10°C, so the initial forecast is corrected from 0°C to 10°C.
    assert result.outdoor_temperature(now) == pytest.approx(10)
    # The correction fades linearly to zero over three hours.
    assert result.outdoor_temperature(now + timedelta(hours=1, minutes=30)) == pytest.approx(6.5)
    assert result.outdoor_temperature(now + timedelta(hours=4)) == pytest.approx(4)
    assert result.current_outdoor_temperature == pytest.approx(10)


@pytest.mark.asyncio
async def test_accepts_23_hour_forecast_with_explicit_tail_hold_assumption():
    now = datetime(2025, 1, 6, 12, tzinfo=timezone.utc)
    weather = {
        "forecast": [
            {"datetime": (now + timedelta(hours=h)).isoformat(), "temperature": 5}
            for h in range(24)
        ]
    }
    adapter, _ = _inputs(weather)
    result = await adapter.async_load(now, "weather.home", "sensor.outdoor")
    assert result.available
    assert result.assumptions
    assert result.outdoor_temperature(now + timedelta(hours=24)) == pytest.approx(5)


@pytest.mark.asyncio
async def test_invalid_forecast_returns_reason():
    now = datetime(2025, 1, 6, 12, tzinfo=timezone.utc)
    adapter, _ = _inputs({"forecast": []})
    result = await adapter.async_load(now, "weather.home", "sensor.outdoor")
    assert not result.available
    assert result.reason is not None
    assert result.current_outdoor_temperature is None
    assert "hourly weather forecast" in result.reason.lower()


@pytest.mark.asyncio
async def test_uses_weather_entity_unit_and_accepts_long_forecast():
    now = datetime(2025, 1, 6, 12, tzinfo=timezone.utc)
    weather = {
        "forecast": [
            {
                "datetime": (now + timedelta(minutes=30 + 60 * h)).isoformat(),
                "temperature": 50 + h * 1.8,
            }
            for h in range(48)
        ]
    }
    adapter, _ = _inputs(weather)
    weather_state = adapter.hass.states.get
    adapter.hass.states.get = lambda entity_id: (
        SimpleNamespace(state="", attributes={"temperature_unit": "°F"})
        if entity_id == "weather.home"
        else weather_state(entity_id)
    )
    result = await adapter.async_load(now, "weather.home", "sensor.outdoor")
    assert result.available
    # Forecast baseline is 10°C at the first point, interpolated at now.
    assert result.outdoor_temperature(now) == pytest.approx(10)


@pytest.mark.asyncio
async def test_rejects_forecast_starting_more_than_one_hour_later():
    now = datetime(2025, 1, 6, 12, tzinfo=timezone.utc)
    weather = {
        "forecast": [
            {"datetime": (now + timedelta(hours=2 + h)).isoformat(), "temperature": 5}
            for h in range(26)
        ]
    }
    adapter, _ = _inputs(weather)
    result = await adapter.async_load(now, "weather.home", "sensor.outdoor")
    assert not result.available
    assert "starts more than one hour" in result.reason


@pytest.mark.asyncio
async def test_service_uses_recent_stale_cache_on_failure_then_expires_it():
    now = datetime(2025, 1, 6, 12, tzinfo=timezone.utc)
    weather = {
        "forecast": [
            {"datetime": (now + timedelta(hours=h)).isoformat(), "temperature": 5}
            for h in range(26)
        ]
    }
    adapter, services = _inputs(weather)
    assert (
        await adapter.async_load(now, "weather.home", "sensor.outdoor")
    ).available

    loop = asyncio.get_running_loop()
    for key, (saved_at, response) in adapter._cache.items():
        adapter._cache[key] = (saved_at - 16 * 60, response)
    services.fail = True
    stale = await adapter.async_load(
        now + timedelta(minutes=1), "weather.home", "sensor.outdoor"
    )
    assert stale.available

    # Hours later the old forecast is no longer good enough, and the reason is given.
    for key, (saved_at, response) in adapter._cache.items():
        adapter._cache[key] = (saved_at - 6 * 60 * 60, response)
        adapter._failed_at[key] = loop.time() - 6 * 60
    expired = await adapter.async_load(
        now + timedelta(minutes=2), "weather.home", "sensor.outdoor"
    )
    assert not expired.available
    assert "temporary failure" in expired.reason


@pytest.mark.asyncio
async def test_service_responses_are_cached_for_fifteen_minutes():
    now = datetime(2025, 1, 6, 12, tzinfo=timezone.utc)
    weather = {
        "forecast": [
            {"datetime": (now + timedelta(hours=h)).isoformat(), "temperature": 5}
            for h in range(26)
        ]
    }
    adapter, services = _inputs(weather)
    await adapter.async_load(now, "weather.home", "sensor.outdoor")
    calls = services.calls
    await adapter.async_load(
        now + timedelta(minutes=10), "weather.home", "sensor.outdoor"
    )
    assert services.calls == calls


def _steady(now, temperature=8):
    return {"forecast": [
        {"datetime": (now + timedelta(hours=h)).isoformat(), "temperature": temperature}
        for h in range(26)
    ]}


@pytest.mark.asyncio
@pytest.mark.parametrize("sensor", ["silent", "unavailable", None])
async def test_without_a_working_outdoor_sensor_the_weather_forecast_stands_alone(sensor):
    now = datetime(2025, 1, 6, 12, tzinfo=timezone.utc)
    adapter, _ = _inputs(_steady(now))
    weather = SimpleNamespace(state="cloudy", attributes={"temperature": 6.5, "temperature_unit": "°C"})
    outdoor = SimpleNamespace(
        state="unavailable" if sensor == "unavailable" else "20",
        attributes={"unit_of_measurement": "°C"}, last_reported=now - timedelta(hours=13),
    )
    adapter.hass.states.get = lambda entity: weather if entity == "weather.home" else outdoor
    result = await adapter.async_load(now, "weather.home", "sensor.outdoor" if sensor else None)
    assert result.available
    assert result.current_outdoor_temperature == 6.5
    assert result.outdoor_temperature(now + timedelta(hours=5)) == pytest.approx(8)


@pytest.mark.asyncio
async def test_a_sensor_that_only_reports_changes_is_still_trusted_hours_later():
    now = datetime(2025, 1, 6, 12, tzinfo=timezone.utc)
    adapter, _ = _inputs(_steady(now))
    adapter.hass.states.get = lambda _: SimpleNamespace(
        state="3", attributes={"unit_of_measurement": "°C"}, last_reported=now - timedelta(hours=6))
    result = await adapter.async_load(now, "weather.home", "sensor.outdoor")
    assert result.current_outdoor_temperature == 3

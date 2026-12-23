"""Outside temperature for the next day, from the weather and outdoor sensors."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any

_CACHE_SECONDS = 15 * 60
_RETRY_SECONDS = 5 * 60
# A weather service that is briefly down leaves a perfectly good forecast from
# earlier today. Its coverage is still checked every time it is used.
_KEEP_SECONDS = 6 * 60 * 60
_SERVICE_TIMEOUT = 10
_MIN_COVERAGE = timedelta(hours=24)
_MIN_ACCEPTED_COVERAGE = timedelta(hours=23)
_HOLD_LIMIT = timedelta(hours=1)
_CORRECTION_DECAY = timedelta(hours=3)
# Sensors are held at their last value while they are available: many only
# report when the reading changes, which can be hours apart on a still night.
OUTDOOR_MAX_AGE = timedelta(hours=12)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError, OverflowError:
        return None
    return number if isfinite(number) else None


def _datetime(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    try:
        if value.utcoffset() is None:
            return None
        return value.astimezone(timezone.utc)
    except ValueError, OverflowError:
        return None


def _celsius(value: object, unit: object) -> float | None:
    number = _number(value)
    if number is None:
        return None
    if unit in ("°C", "C", "celsius"):
        return number
    if unit in ("°F", "F", "fahrenheit"):
        return (number - 32) * 5 / 9
    return None


def outdoor_temperature(
    hass: Any, sensor: str | None, weather: str | None, now: datetime
) -> float | None:
    """Return the outdoor temperature in °C: the sensor, or the weather service."""
    state = hass.states.get(sensor) if sensor else None
    if state is not None:
        reported = getattr(state, "last_reported", None)
        fresh = not isinstance(reported, datetime) or now - reported <= OUTDOOR_MAX_AGE
        value = _celsius(state.state, state.attributes.get("unit_of_measurement"))
        if fresh and value is not None:
            return value
    state = hass.states.get(weather) if weather else None
    if state is None or state.state in ("unknown", "unavailable"):
        return None
    unit = state.attributes.get("temperature_unit") or hass.config.units.temperature_unit
    return _celsius(state.attributes.get("temperature"), unit)


@dataclass(frozen=True)
class ForecastInputsResult:
    """Validated callable inputs, or a reason explaining why forecasting is unavailable."""

    outdoor_temperature: Any | None
    current_outdoor_temperature: float | None = None
    assumptions: tuple[str, ...] = ()
    reason: str | None = None

    @property
    def available(self) -> bool:
        return self.reason is None and self.outdoor_temperature is not None


class ForecastInputs:
    """Fetch and cache hourly weather forecasts."""

    def __init__(self, hass: Any) -> None:
        self.hass = hass
        self._cache: dict[tuple[str, str], tuple[float, object]] = {}
        self._failed_at: dict[tuple[str, str], float] = {}
        self._failure: dict[tuple[str, str], str] = {}
        self.revision = 0

    async def _service(
        self, domain: str, service: str, entity_id: str, data: dict[str, object]
    ) -> object:
        key = (domain, entity_id)
        now = asyncio.get_running_loop().time()
        cached = self._cache.get(key)
        if cached and now - cached[0] < _CACHE_SECONDS:
            return cached[1]
        if key in self._failed_at and now - self._failed_at[key] < _RETRY_SECONDS:
            if cached and now - cached[0] < _KEEP_SECONDS:
                return cached[1]
            raise ValueError(self._failure[key])
        try:
            response = await asyncio.wait_for(
                self.hass.services.async_call(
                    domain,
                    service,
                    {"entity_id": entity_id, **data},
                    blocking=True,
                    return_response=True,
                ),
                timeout=_SERVICE_TIMEOUT,
            )
        except Exception as err:
            self._failed_at[key] = now
            self._failure[key] = f"{domain}.{service} failed: {err}"
            # Keep the previous response if the refresh failed.
            if cached and now - cached[0] < _KEEP_SECONDS:
                return cached[1]
            raise ValueError(self._failure[key]) from err
        self._cache[key] = (now, response)
        self.revision += 1
        self._failed_at.pop(key, None)
        self._failure.pop(key, None)
        return response

    async def async_load(
        self, now: datetime, weather_entity: str, outdoor_entity: str | None
    ) -> ForecastInputsResult:
        """Load the outdoor forecast. Invalid inputs return a reason without raising.

        The outdoor sensor only corrects the start of the forecast, so a missing
        or silent one leaves the plain weather forecast in place.
        """
        stamp = _datetime(now)
        if stamp is None:
            return ForecastInputsResult(None, reason="Forecast start time is invalid")
        try:
            weather = await self._service(
                "weather", "get_forecasts", weather_entity, {"type": "hourly"}
            )
            # Some HA versions wrap each entity's response in an entity-id key.
            if (
                isinstance(weather, dict)
                and "forecast" not in weather
                and isinstance(weather.get(weather_entity), dict)
            ):
                weather = weather[weather_entity]
            forecasts = weather.get("forecast") if isinstance(weather, dict) else None
            if not isinstance(forecasts, list):
                raise ValueError("Weather service returned no hourly forecast")
            weather_state = self.hass.states.get(weather_entity)
            if weather_state is None:
                raise ValueError("Weather entity is unavailable")
            forecast_unit = weather_state.attributes.get("temperature_unit")
            if forecast_unit is None:
                forecast_unit = self.hass.config.units.temperature_unit
            current = outdoor_temperature(self.hass, outdoor_entity, weather_entity, stamp)
            points: list[tuple[datetime, float]] = []
            for item in forecasts:
                if not isinstance(item, dict):
                    raise ValueError("Hourly weather forecast contains a malformed point")
                at = _datetime(item.get("datetime"))
                # HA's weather service converts forecasts to the configured
                # system unit; the outdoor sensor can use a different unit.
                temp = _celsius(item.get("temperature"), forecast_unit)
                if at is None or temp is None:
                    raise ValueError(
                        "Hourly weather forecast has an invalid timestamp or temperature"
                    )
                points.append((at, temp))
            points.sort(key=lambda point: point[0])
            if len(points) < 2 or any(b[0] <= a[0] for a, b in zip(points, points[1:])):
                raise ValueError(
                    "Hourly weather forecast needs at least two ordered, unique points"
                )
            if points[0][0] - stamp > _HOLD_LIMIT:
                raise ValueError("Hourly weather forecast starts more than one hour in the future")
            if any(b[0] - a[0] > timedelta(hours=2) for a, b in zip(points, points[1:])):
                raise ValueError("Hourly weather forecast has a gap longer than two hours")
            end = points[-1][0]
            if end < stamp + _MIN_ACCEPTED_COVERAGE:
                raise ValueError("Hourly weather forecast does not cover the next 24 hours")

            def baseline(at: datetime) -> float:
                if at <= points[0][0]:
                    return points[0][1]
                for (left_at, left_temp), (right_at, right_temp) in zip(points, points[1:]):
                    if left_at <= at <= right_at:
                        fraction = (at - left_at).total_seconds() / (
                            right_at - left_at
                        ).total_seconds()
                        return left_temp + fraction * (right_temp - left_temp)
                return points[-1][1]

            correction = current - baseline(stamp) if current is not None else 0.0

            def outdoor(at: datetime) -> float:
                instant = _datetime(at)
                if instant is None:
                    raise ValueError("Outdoor forecast requested at an invalid time")
                if instant <= points[0][0]:
                    base = points[0][1]
                elif instant >= end:
                    if instant - end > _HOLD_LIMIT:
                        raise ValueError("Outdoor forecast exceeds its coverage")
                    base = points[-1][1]
                else:
                    for (left_at, left_temp), (right_at, right_temp) in zip(points, points[1:]):
                        if left_at <= instant <= right_at:
                            fraction = (instant - left_at).total_seconds() / (
                                right_at - left_at
                            ).total_seconds()
                            base = left_temp + fraction * (right_temp - left_temp)
                            break
                age = max(0.0, (instant - stamp).total_seconds())
                decay = max(0.0, 1 - age / _CORRECTION_DECAY.total_seconds())
                return base + correction * decay

            assumptions = (
                ("Held the final weather value for up to one hour beyond the final forecast point",)
                if end < stamp + _MIN_COVERAGE
                else ()
            )
            return ForecastInputsResult(outdoor, current, assumptions)
        except (ValueError, AttributeError, TypeError, KeyError) as err:
            return ForecastInputsResult(None, reason=str(err))

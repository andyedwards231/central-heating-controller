"""The rooms on the Heating screen: shown only, never used for control."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.climate import ATTR_CURRENT_TEMPERATURE
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from .const import CONF_ROOM_HUMIDITY, CONF_ROOM_TEMPERATURE, SUBENTRY_ROOM
from .forecast_inputs import _celsius
from .replay import Signal, async_recorded_states, signal_from

# How long each point on a chart stands for, by the number of days shown.
STEPS = {1: timedelta(minutes=10), 7: timedelta(hours=1)}


def rooms_of(entry: ConfigEntry) -> list[ConfigSubentry]:
    """Return the rooms that were added, in that order."""
    return [item for item in entry.subentries.values() if item.subentry_type == SUBENTRY_ROOM]


def _temperature(hass: HomeAssistant, state: State | None) -> float | None:
    """Read a temperature in °C from a sensor or a thermostat."""
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    unit = hass.config.units.temperature_unit
    if state.entity_id.startswith("climate."):  # recorded states have no domain
        return _celsius(state.attributes.get(ATTR_CURRENT_TEMPERATURE), unit)
    return _celsius(state.state, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT, unit))


def _humidity(state: State | None) -> float | None:
    """Read a relative humidity in percent."""
    try:
        value = float(state.state) if state is not None else -1.0
    except ValueError:
        return None
    return value if 0 <= value <= 100 else None


def rooms_now(
    hass: HomeAssistant, entry: ConfigEntry, native: Callable[[float | None], float | None]
) -> list[dict[str, Any]]:
    """Return each room and what its sensors say now."""
    def state(entity_id: str | None) -> State | None:
        return hass.states.get(entity_id) if entity_id else None

    return [{
        "id": room.subentry_id,
        "name": room.title,
        "measures": [name for name, key in (("temperature", CONF_ROOM_TEMPERATURE), ("humidity", CONF_ROOM_HUMIDITY))
                     if room.data.get(key)],
        "temperature": native(_temperature(hass, state(room.data.get(CONF_ROOM_TEMPERATURE)))),
        "humidity": _humidity(state(room.data.get(CONF_ROOM_HUMIDITY))),
    } for room in rooms_of(entry)]


def _summary(
    signal: Signal, start: datetime, end: datetime, step: timedelta
) -> tuple[list[float | None], dict[str, float] | None]:
    """Average a held signal over each step, and find its low, average and high.

    A reading holds until the next one; time without a reading counts for nothing.
    """
    slots = -(-(end - start) // step)
    total, known = [0.0] * slots, [0.0] * slots
    seen: list[tuple[float, datetime]] = []
    for (at, value), (until, _) in zip(signal, [*signal[1:], (end, None)]):
        at, until = max(at, start), min(until, end)
        if value is None or until <= at:
            continue
        seen.append((value, at))
        while at < until:
            slot = (at - start) // step
            stop = min(until, start + step * (slot + 1))
            seconds = (stop - at).total_seconds()
            total[slot] += value * seconds
            known[slot] += seconds
            at = stop
    averages = [amount / of if of else None for amount, of in zip(total, known)]
    if not seen:
        return averages, None
    low, high = min(seen, key=lambda row: row[0]), max(seen, key=lambda row: row[0])
    return averages, {
        "low": low[0], "low_at": round(low[1].timestamp()),
        "average": sum(total) / sum(known),
        "high": high[0], "high_at": round(high[1].timestamp()),
    }


async def async_rooms_history(
    hass: HomeAssistant, entry: ConfigEntry, native: Callable[[float | None], float | None],
    days: int, room_id: str | None = None,
) -> dict[str, Any]:
    """Return the last days of one room, or of all of them."""
    end = dt_util.utcnow()
    start, step = end - timedelta(days=days), STEPS[days]
    rooms = [room for room in rooms_of(entry) if room_id in (None, room.subentry_id)]
    entity_ids = sorted({entity_id for room in rooms for entity_id in room.data.values() if entity_id})
    states = await async_recorded_states(hass, entity_ids, start, end) if entity_ids else {}

    def percent(value: float | None) -> float | None:
        return None if value is None else round(value, 1)

    def work_out() -> dict[str, Any]:
        found = {}
        for room in rooms:
            columns: list[Sequence[float | None]] = []
            result: dict[str, Any] = {}
            for name, key, read, shown in (
                ("temperature", CONF_ROOM_TEMPERATURE, lambda state: _temperature(hass, state), native),
                ("humidity", CONF_ROOM_HUMIDITY, _humidity, percent),
            ):
                signal = signal_from(states.get(room.data.get(key), []), read)
                averages, stats = _summary(signal, start, end, step)
                columns.append([shown(value) for value in averages])
                result[name] = stats and {
                    key: value if key.endswith("_at") else shown(value) for key, value in stats.items()}
            result["rows"] = [
                [round((start + step * index + min(step, end - start - step * index) / 2).timestamp()), *row]
                for index, row in enumerate(zip(*columns))]
            found[room.subentry_id] = result
        return found

    return {"days": days, "start": round(start.timestamp()), "end": round(end.timestamp()),
            "rooms": await hass.async_add_executor_job(work_out)}

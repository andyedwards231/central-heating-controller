"""Learn from the past: replay Home Assistant's own history through the model."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from functools import partial

from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from .forecast_accuracy import ForecastAccuracyTracker
from .forecasting import ThermalForecaster
from .history import HeatingHistory

HISTORY_DAYS = 10

type Signal = Sequence[tuple[datetime, float | None]]


async def async_recorded_states(
    hass: HomeAssistant, entity_ids: Sequence[str], start: datetime, end: datetime
) -> dict[str, list[State]]:
    """Return every recorded state, or nothing when history is not available."""
    if "recorder" not in hass.config.components:
        return {}
    from homeassistant.components.recorder import get_instance, history

    query = partial(
        history.get_significant_states, hass, start, end, list(entity_ids),
        include_start_time_state=True, significant_changes_only=False,
        minimal_response=False, no_attributes=False,
    )
    return await get_instance(hass).async_add_executor_job(query)


def signal_from[T](states: Sequence[State], read: Callable[[State], T]) -> list[tuple[datetime, T]]:
    """Read one value from each recorded state, in time order."""
    return sorted(((state.last_updated, read(state)) for state in states), key=lambda row: row[0])


def held[T](signal: Sequence[tuple[datetime, T]]) -> Callable[[datetime], T | None]:
    """Return a reader that walks forward and holds each value until the next."""
    position = -1

    def at(moment: datetime) -> T | None:
        nonlocal position
        while position + 1 < len(signal) and signal[position + 1][0] <= moment:
            position += 1
        return signal[position][1] if position >= 0 else None

    return at


def replay(
    start: datetime, end: datetime, zone, *, indoor: Signal, outdoor: Signal, target: Signal,
    demand: Signal, modulating: bool,
) -> tuple[ThermalForecaster, ForecastAccuracyTracker, HeatingHistory]:
    """Run the learning over recorded signals, minute by minute.

    Scores stay honest: at each moment the model has only seen what came
    before it, exactly as if it had been running at the time.
    """
    model, accuracy, outlook = ThermalForecaster(), ForecastAccuracyTracker(), HeatingHistory(zone)
    model.fit_every = 12
    readers = [held(signal) for signal in (indoor, outdoor, target, demand)]
    moment = start.replace(second=0, microsecond=0)
    while moment <= end:
        room, outside, setting, heat = (reader(moment) for reader in readers)
        signal = heat if heat is None or modulating else heat >= 0.5
        accuracy.observe(moment, room, outside, setting, model)
        model.observe(moment, room, outside, signal, target_temperature=setting)
        local = dt_util.as_utc(moment).astimezone(zone)
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        if (simulated := accuracy.simulated_since(midnight)) is not None:
            outlook.note_outlook(moment, simulated)
        moment += timedelta(minutes=1)
    model.fit_every = 1
    model.refit()
    outlook._prune(outlook.local_date(end))
    return model, accuracy, outlook

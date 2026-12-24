"""Everything the Heating screen shows, worked out in one place."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import CONF_GAS_CONSUMPTION, CONF_GAS_RATE, CONF_WEATHER
from .coordinator import ControllerCoordinator
from .history import ON_THRESHOLD, PAST_DAYS, HeatingRun, add_to_runs, expected_runs
from .models import ControllerStatus
from .rooms import rooms_now

_LEARNING_STEPS = (
    ("warm_ups", ("thermal_windows", "model_score")),
    ("response", ("heating_response",)),
    ("holding", ("demand_model",)),
    ("ahead_1h", ("accuracy_1h",)),
    ("ahead_6h", ("accuracy_6h",)),
    ("ahead_24h", ("accuracy_24h",)),
)
# Trouble with these is worth saying out loud, in this order.
_LIVE_CHECKS = ("thermostat", "weather", "outdoor", "demand", "commands", "forecast_available")


def _seconds(at: datetime) -> int:
    return round(at.timestamp())


def _points(rows: list[dict]) -> list[tuple[datetime, float]]:
    """Read (time, demand 0 to 1) from forecast rows."""
    points = []
    for row in rows:
        at = dt_util.parse_datetime(str(row.get("datetime", "")))
        demand = row.get("heating_demand_percent")
        if at is not None and isinstance(demand, (int, float)):
            points.append((at, demand / 100))
    return points


def _tidy(at: datetime, now: datetime) -> datetime:
    """Undo the forecast's own rhythm: its five-minute steps start from now.

    A change at 22:00 is first seen by the step after it, at 22:02 say, and
    there is exactly one five-minute mark between two steps.
    """
    return max(now, at.replace(minute=at.minute // 5 * 5, second=0, microsecond=0)) if at > now else at


def native_unit(coordinator: ControllerCoordinator) -> tuple[str, Callable[[float | None], float | None]]:
    """Return the thermostat's unit and a way to turn °C into it."""
    capabilities = coordinator.data.temperature_capabilities
    unit = capabilities.unit if capabilities else coordinator.hass.config.units.temperature_unit

    def native(celsius: float | None) -> float | None:
        if celsius is None:
            return None
        return round(TemperatureConverter.convert(celsius, "°C", unit), 2)

    return unit, native


def costing(coordinator: ControllerCoordinator) -> Callable[..., float | None]:
    """Return a way to price heating, at a day's own rate when it is known."""
    kw = coordinator.heating_cost_model.gas_kwh_per_demand_hour
    price = coordinator.gas_rate()

    def cost(demand_hours: float, rate: float | None = None) -> float | None:
        rate = rate or price
        return round(demand_hours * kw * rate, 2) if kw is not None and rate is not None else None

    return cost


def dashboard(coordinator: ControllerCoordinator) -> dict[str, Any]:
    """Return one JSON-ready snapshot for the Heating screen."""
    now = dt_util.utcnow()
    state = coordinator.data
    unit, native = native_unit(coordinator)
    history = coordinator.history
    cost = costing(coordinator)
    has_gas = bool(coordinator.config.get(CONF_GAS_RATE) and coordinator.config.get(CONF_GAS_CONSUMPTION))

    today = history.local_date(now)
    midnight = history.day_start(today + timedelta(days=1))
    horizon = now + timedelta(hours=24)
    expected = _points(coordinator._cost_forecast)
    demand = coordinator.current_heating_demand_percent()
    heating_now = demand is not None and demand / 100 >= ON_THRESHOLD

    record = history.day(today)
    remaining = expected_runs(expected, now, midnight)
    rest_minutes = sum(run.on_minutes for run in remaining)
    rest_demand = sum(
        max(0.0, value) * max(0.0, (min(right, midnight) - max(left, now)).total_seconds()) / 3600
        for (left, value), (right, _) in zip(expected, expected[1:]) if left < midnight and right > now
    )

    # What is on now, from when it started, and what comes next.
    recent = now - timedelta(minutes=2)
    spans = [HeatingRun(run.start, run.end, run.demand_hours)
             for run in record.runs[-1:] if run.end >= now or heating_now and run.end > recent]
    coming = expected_runs(expected, now, expected[-1][0] if expected else now)
    for run in coming:
        if run.start < horizon and (run.on_minutes >= 2 or run.start <= now):
            add_to_runs(spans, _tidy(run.start, now), _tidy(run.end, now), run.demand_hours)
    tomorrow = midnight
    periods = [{
        "start": _seconds(run.start), "end": _seconds(run.end),
        "minutes": round(run.on_minutes), "cost": cost(run.demand_hours),
        "day": "today" if run.start < tomorrow else "tomorrow",
        "state": "now" if run.start <= now else "next",
    } for run in spans if run.end - run.start >= timedelta(minutes=5) or run.end >= now]

    days = []
    for back in range(PAST_DAYS - 1, -1, -1):
        day = today - timedelta(days=back)
        entry = history.day(day)
        known = entry.known_minutes > 60 or back == 0
        days.append({
            "date": day.isoformat(),
            "minutes": round(entry.on_minutes + (rest_minutes if back == 0 else 0)) if known else None,
            "cost": cost(entry.demand_hours + (rest_demand if back == 0 else 0), entry.rate) if known else None,
        })

    settings, smart = coordinator.settings, coordinator.smart_settings()
    capabilities = state.temperature_capabilities
    persistent = coordinator.persistent_state
    boosting = coordinator.blast_active(now)
    outdoor = coordinator._outdoor_c(now)
    forecast = state.temperature_forecast.get("forecast", [])
    return {
        "entry_id": coordinator.entry.entry_id,
        "now": _seconds(now),
        "time_zone": str(coordinator.time_zone),
        "unit": unit,
        "mode": coordinator.controller_mode,
        "status": state.status.value,
        "heating": heating_now,
        "inside": state.current_temperature,
        "outside": native(outdoor),
        "target": state.result.target_temperature,
        "boost": {"until": _seconds(persistent.blast_until), "target": persistent.blast_target
                  or settings.high_temperature} if boosting else None,
        "by_hand": state.status is ControllerStatus.MANUAL_OVERRIDE,
        "forecast": [[_seconds(at), row["temperature"], row.get("outdoor_temperature"),
                      row["target_temperature"]]
                     for row in forecast if (at := dt_util.parse_datetime(row["datetime"]))],
        "forecast_problem": None if forecast else (
            "no_weather" if not coordinator.config.get(CONF_WEATHER)
            else state.temperature_forecast.get("reason") or "Working out the forecast"),
        "periods": periods,
        "gas": {
            "configured": has_gas,
            "known": cost(0) is not None,
            "missing": coordinator.gas_missing() if has_gas else None,
            "so_far": cost(record.demand_hours, record.rate),
            "today": cost(record.demand_hours + rest_demand, record.rate),
            "yesterday": days[-2]["cost"],
        },
        "on": {
            "so_far": round(record.on_minutes),
            "today": round(record.on_minutes + rest_minutes),
            "yesterday": days[-2]["minutes"],
        },
        "days": days,
        "times": {
            "week": smart["weekly_schedule"],
            "night_start": smart["night_start"], "night_end": smart["night_end"],
        },
        "temperatures": {
            "comfort": settings.high_temperature, "daytime": settings.low_temperature,
            "night": smart["night_temperature"], "away": settings.eco_temperature,
            "min": capabilities.minimum if capabilities else None,
            "max": capabilities.maximum if capabilities else None,
            # Whole thermostat steps, at least half a degree at a time.
            "step": round(math.ceil(0.5 / step - 1e-9) * step, 4)
                    if capabilities and (step := capabilities.step) else 0.5,
        },
        "rooms": rooms_now(coordinator.hass, coordinator.entry, native),
        "learning": _learning(coordinator, native, outdoor, today),
    }


def _learning(coordinator: ControllerCoordinator, native, outdoor: float | None, today) -> dict[str, Any]:
    """How far the learning has got, and what it knows about the house."""
    readiness = coordinator.data.smart_readiness
    checks = {check["key"]: check for check in readiness.get("checks", [])}
    model = coordinator.thermal_model
    persistent = coordinator.persistent_state
    # Temperature differences: a degree Fahrenheit is a smaller step.
    scale = 1.8 if native(0.0) == 32 else 1.0

    steps = []
    for name, keys in _LEARNING_STEPS:
        parts = [checks.get(key, {}) for key in keys]
        step: dict[str, Any] = {"name": name, "done": bool(parts) and all(p.get("passed") for p in parts)}
        if name == "warm_ups":
            step |= {"count": min(40, model.sample_count), "needed": 40}
        elif name == "response":
            step["minutes"] = model.lag_minutes if model.lag_learned else None
        elif name.startswith("ahead_"):
            error = parts[0].get("error_c")
            step |= {"count": parts[0].get("count") or 0, "needed": parts[0].get("needed"),
                     "accurate": bool(parts[0].get("accurate")),
                     "error": round(error * scale, 2) if error is not None else None}
        steps.append(step)

    problem = next((checks[key]["detail"] for key in _LIVE_CHECKS
                    if key in checks and not checks[key]["passed"]), None)
    facts: dict[str, float | None] = {"warm_minutes": None, "cool_minutes": None, "delay_minutes": None}
    if model.identified and outdoor is not None and coordinator.data.current_temperature is not None:
        # One degree at today's weather, from the comfort temperature.
        comfort_c = TemperatureConverter.convert(
            coordinator.settings.high_temperature, "°F" if scale != 1 else "°C", "°C")
        cooling = model.heat_loss_per_hour * max(1.0, comfort_c - outdoor) * scale
        warming = model.heat_gain_c_per_hour * scale - cooling
        facts = {"warm_minutes": round(60 / warming) if warming > 0.05 else None,
                 "cool_minutes": round(60 / cooling),
                 "delay_minutes": model.lag_minutes if model.lag_learned else None}

    yesterday = today - timedelta(days=1)

    def curve(slots: dict[int, float]) -> list[list[float]]:
        return [[minute, native(value)] for minute, value in sorted(slots.items())]

    history = coordinator.history
    return {
        "steps": steps,
        "ready": persistent.smart_control_proven,
        "steady_minutes": readiness.get("steady_minutes", 0),
        "problem": problem,
        "enabled": persistent.smart_control_enabled,
        "active": readiness.get("control_state") == "active",
        "actual": curve(history.temperatures.get(yesterday, {})),
        "expected": curve(history.outlooks.get(yesterday, {})),
        "facts": facts,
    }

"""One past day for the Heating screen: what the boiler did, and why."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.const import ATTR_FRIENDLY_NAME
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import CONF_HOME_ZONE, CONF_PERSONS, DOMAIN
from .coordinator import ControllerCoordinator
from .dashboard import costing, native_unit
from .history import JOIN_PAUSES, ON_THRESHOLD, PAST_DAYS, HeatingRun
from .replay import Signal, held, signal_from

_SLOT = timedelta(minutes=5)
# A stretch shorter than this is the tail of what came just before it.
_SHORTEST = timedelta(minutes=5)

# The recorded reason for each target, 1.x ones included.
_KINDS = {
    "blast_active": "boost",
    "external_target_preserved": "by_hand",
    "arrival_within_warmup": "arriving",
    "home_unoccupied": "nobody_home",
    "away_mode_latched": "away",
    "comfort_time": "comfort",
    "schedule_on": "comfort",
    "early_start": "early",
    "night": "night",
    "daytime": "daytime",
    "schedule_off_or_unavailable": "daytime",
    "auto_mode_off": "off",
}
# The plan has one reason for everything, so its status tells them apart.
_PLANNED = {"high": "comfort", "low": "daytime", "pre_heating": "arriving", "away": "nobody_home"}
# These are only chosen when somebody is thought to be home.
_WHILE_HOME = {"comfort", "early", "night", "daytime"}


@dataclass(frozen=True)
class Why:
    """Why the heating had the target it had."""

    kind: str
    target: float | None
    # Who was home, or None when nobody's location was known.
    home: tuple[str, ...] | None = ()

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "target": self.target,
                "home": None if self.home is None else list(self.home)}


@dataclass
class _Stretch(HeatingRun):
    why: Why | None = None

    def extend(self, more: HeatingRun) -> None:
        self.end = more.end
        self.demand_hours += more.demand_hours


def _reason(state: State) -> tuple[str, float | None] | None:
    reason = state.attributes.get("reason")
    kind = _PLANNED.get(state.state) if reason == "intelligent_schedule" else _KINDS.get(reason)
    if kind is None:
        return None
    target = state.attributes.get("effective_target_temperature")
    return kind, target if isinstance(target, (int, float)) else None


def _stretches(
    start: datetime, end: datetime, demand: Signal,
    reasons: Sequence[tuple[datetime, tuple[str, float | None] | None]],
    people: dict[str, Sequence[tuple[datetime, bool | None]]],
) -> tuple[list[_Stretch], list[float | None]]:
    """Return the heating periods, split by reason, and each slot's share on."""
    slots = int((end - start) / _SLOT) + 1
    marks = [start + _SLOT * index for index in range(slots)]
    changes = [at for signal in (demand, reasons, *people.values()) for at, _ in signal if start < at < end]
    cuts = sorted({*marks, *changes, end})
    heat, reason = held(demand), held(reasons)
    whereabouts = {name: held(signal) for name, signal in people.items()}
    runs: list[_Stretch] = []
    heated = [0.0] * slots
    known = [0.0] * slots
    for left, right in zip(cuts, cuts[1:]):
        value, because = heat(left), reason(left)
        at_home = {name: read(left) for name, read in whereabouts.items()}
        if value is None:
            continue
        seconds = (right - left).total_seconds()
        slot = int((left - start) / _SLOT)
        known[slot] += seconds
        if value < ON_THRESHOLD:
            continue
        heated[slot] += seconds * value
        why = None
        if because is not None:
            home: tuple[str, ...] | None = ()
            if because[0] in _WHILE_HOME:
                home = tuple(name for name, there in at_home.items() if there)
                if not home and all(there is None for there in at_home.values()):
                    home = None
            why = Why(*because, home)
        stretch = _Stretch(left, right, seconds * value / 3600, why)
        if runs and runs[-1].why == why and left == runs[-1].end:
            runs[-1].extend(stretch)
        else:
            runs.append(stretch)
    tidy: list[_Stretch] = []
    for run in runs:
        pause = run.start - tidy[-1].end if tidy else None
        if tidy and (run.why == tidy[-1].why and pause <= JOIN_PAUSES
                     or not pause and run.end - run.start < _SHORTEST):
            tidy[-1].extend(run)
        else:
            tidy.append(run)
    return tidy, [round(on / of, 3) if of else None for on, of in zip(heated, known)]


async def async_past_day(coordinator: ControllerCoordinator, day: date) -> dict[str, Any]:
    """Return one of the last days, from Home Assistant's own history.

    Where that is missing, the periods come from this integration's record,
    which has no reasons.
    """
    now = dt_util.utcnow()
    history = coordinator.history
    if not timedelta(0) <= history.local_date(now) - day < timedelta(days=PAST_DAYS):
        raise ValueError("That day is not available")
    start = history.day_start(day)
    end = min(now, history.day_start(day + timedelta(days=1)))
    native = native_unit(coordinator)[1]
    cost = costing(coordinator)

    status_id = er.async_get(coordinator.hass).async_get_entity_id(
        "sensor", DOMAIN, f"{coordinator.entry.entry_id}_status")
    persons = coordinator.config[CONF_PERSONS]
    signals, states = await coordinator.async_recorded_signals(start, end, [*filter(None, [status_id]), *persons])

    zone = coordinator.hass.states.get(coordinator.config[CONF_HOME_ZONE])
    people = {}
    for entity_id in persons:
        live = coordinator.hass.states.get(entity_id)
        name = (live.attributes.get(ATTR_FRIENDLY_NAME) if live else None) or entity_id.split(".", 1)[-1]
        people[name] = signal_from(states.get(entity_id, []), lambda state: coordinator.person_home(state, zone))

    rows: list[list[float | None]] = []
    runs: list[HeatingRun] = []
    shares: list[float | None] = []
    demand = signals.get("demand", [])
    if any(value is not None for _, value in demand):
        runs, shares = _stretches(start, end, demand, signal_from(states.get(status_id, []), _reason), people)
    else:
        runs = history.day(day).runs
    if any(value is not None for _, value in signals.get("indoor", [])):
        read = [held(signals[name]) for name in ("indoor", "outdoor", "target")]
        at, index = start, 0
        while at <= end:
            rows.append([round(at.timestamp()), *(native(reader(at)) for reader in read),
                         shares[index] if index < len(shares) else None])
            at += _SLOT
            index += 1
    rate = history.day(day).rate
    return {
        "date": day.isoformat(),
        "start": round(start.timestamp()),
        "end": round(history.day_start(day + timedelta(days=1)).timestamp()),
        "rows": rows,
        "periods": [{
            "start": round(run.start.timestamp()), "end": round(run.end.timestamp()),
            "minutes": round(run.on_minutes), "cost": cost(run.demand_hours, rate),
            "why": run.why.as_dict() if isinstance(run, _Stretch) and run.why else None,
        } for run in runs if round(run.on_minutes) >= 1],
    }

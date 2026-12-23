"""Comfort times, and working out how early heating must start to meet them."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from functools import cache
from math import isfinite

from .const import DEFAULT_COMFORT_TIMES, WEEKDAYS

_STEP = timedelta(minutes=5)
_TOLERANCE_C = 0.25
_MAX_LEAD_MINUTES = 360


@dataclass(frozen=True)
class ComfortWindow:
    start: time
    end: time


def _parse_time(value: object, *, end: bool = False) -> time:
    if not isinstance(value, str):
        raise ValueError("window times must be HH:MM strings")
    if end and value == "24:00":
        return time.max
    try:
        parsed = time.fromisoformat(value)
    except ValueError as err:
        raise ValueError(f"invalid time: {value!r}") from err
    if parsed.tzinfo is not None or parsed.second or parsed.microsecond:
        raise ValueError("window times must use local HH:MM without seconds or timezone")
    return parsed


def full_week(stored: object) -> dict[str, list[dict[str, str]]]:
    """Fill in the default times for every day that has not been set.

    A day set to an empty list stays empty: no comfort times that day.
    """
    if not isinstance(stored, Mapping):
        raise ValueError("weekly schedule must be an object keyed by weekday")
    return {
        day: [dict(period) for period in stored.get(day, DEFAULT_COMFORT_TIMES[day])]
        for day in WEEKDAYS
    }


def parse_weekly_schedule(value: object) -> dict[int, tuple[ComfortWindow, ...]]:
    """Parse day-name JSON data into weekday-indexed local comfort windows.

    A window whose end is earlier than its start continues into the next day.
    Equal start and end is rejected to avoid an ambiguous empty/all-day window.
    """
    if not isinstance(value, Mapping):
        raise ValueError("weekly schedule must be an object keyed by weekday")
    result: dict[int, tuple[ComfortWindow, ...]] = {}
    for day_index, day in enumerate(WEEKDAYS):
        raw_windows = value.get(day, ())
        if not isinstance(raw_windows, (list, tuple)):
            raise ValueError(f"{day} windows must be a list")
        windows: list[ComfortWindow] = []
        for raw in raw_windows:
            if not isinstance(raw, Mapping):
                raise ValueError("each comfort window must be an object")
            start, end = _parse_time(raw.get("start")), _parse_time(raw.get("end"), end=True)
            if start == end:
                raise ValueError("comfort window start and end must differ")
            windows.append(ComfortWindow(start, end))
        result[day_index] = tuple(windows)
    return result


def is_comfort_window(at: datetime, schedule: Mapping[int, tuple[ComfortWindow, ...]]) -> bool:
    """Return whether an aware local datetime falls in a configured window."""
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("at must be timezone-aware")
    weekday, local_time = at.weekday(), at.timetz().replace(tzinfo=None)
    previous = (weekday - 1) % 7
    for window in schedule.get(weekday, ()):
        if window.start < window.end and window.start <= local_time < window.end:
            return True
    for window in schedule.get(previous, ()):
        if window.start > window.end and local_time < window.end:
            return True
    return any(w.start > w.end and w.start <= local_time for w in schedule.get(weekday, ()))


def _in_night(at: datetime, start: time, end: time) -> bool:
    current = at.timetz().replace(tzinfo=None)
    if start == end:
        return True
    if start < end:
        return start <= current < end
    return current >= start or current < end


@dataclass(frozen=True)
class HeatingTimes:
    """The whole week: comfort times first, then night, and daytime otherwise."""

    week: Mapping[int, tuple[ComfortWindow, ...]]
    night_start: time
    night_end: time

    @classmethod
    def from_settings(cls, weekly_schedule: object, night_start: str, night_end: str) -> HeatingTimes:
        return cls(parse_weekly_schedule(weekly_schedule), _parse_time(night_start), _parse_time(night_end))

    def period(self, local: datetime) -> str:
        """Return comfort, night or daytime for an aware local time."""
        if is_comfort_window(local, self.week):
            return "comfort"
        return "night" if _in_night(local, self.night_start, self.night_end) else "daytime"


@dataclass(frozen=True)
class WarmUp:
    """How early heating starts for one comfort period."""

    start: datetime
    ready_by: datetime

    @property
    def minutes(self) -> int:
        return round((self.ready_by - self.start).total_seconds() / 60)


@dataclass(frozen=True)
class SmartSchedulePlan:
    """Targets that reach comfort on time, and the forecast of following them.

    ``feasible`` is false when the house is expected to fall short somewhere.
    That is worth knowing, but it is still the best the heating can do.
    """

    points: tuple[object, ...]
    target_at: Callable[[datetime], float]
    warm_ups: tuple[WarmUp, ...]
    total_demand_hours: float
    provisional: bool
    confidence: float
    hours: float
    feasible: bool
    comfort_shortfall_c: float
    shortfall_kind: str | None = None
    shortfall_at: datetime | None = None


def plan_smart_schedule(
    now: datetime,
    indoor_temperature: float,
    outdoor_temperature: Callable[[datetime], float],
    forecaster: object,
    times: HeatingTimes,
    *,
    occupied_at: Callable[[datetime], bool] | None = None,
    arrival_at: datetime | None = None,
    comfort_temperature: float = 20.0,
    daytime_temperature: float = 18.0,
    night_temperature: float = 16.0,
    away_temperature: float = 14.0,
    hours: float = 36,
    target_transform: Callable[[float], float] | None = None,
    warming_for: datetime | None = None,
) -> SmartSchedulePlan:
    """Find the shortest warm-up that has each comfort period warm as it begins.

    Periods are solved in order, because heating for one changes how warm the
    house is for the next. When it is already too late to be warm in time,
    heating starts at once. When the heating is too weak to ever get there, it
    gets the shortest warm-up that comes as close as an earlier start would.

    ``warming_for`` is the period whose warm-up is already under way. It keeps
    going until that period starts, even if a warmer forecast says it could
    now wait, so the boiler is not switched off and on again.
    """
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if arrival_at is not None and (arrival_at.tzinfo is None or arrival_at.utcoffset() is None):
        raise ValueError("arrival_at must be timezone-aware")
    for name, number in (("comfort_temperature", comfort_temperature),
                         ("daytime_temperature", daytime_temperature),
                         ("night_temperature", night_temperature),
                         ("away_temperature", away_temperature), ("hours", hours)):
        if isinstance(number, bool) or not isinstance(number, (float, int)) or not isfinite(number):
            raise ValueError(f"{name} must be finite")
    if hours < 24 or hours > 49:
        raise ValueError("hours must be between 24 and 49")
    arrival = arrival_at.astimezone(now.tzinfo) if arrival_at else None
    start_utc = now.astimezone(timezone.utc)
    end_utc = start_utc + timedelta(hours=hours)

    def local(at: datetime) -> datetime:
        return at.astimezone(now.tzinfo)

    def is_occupied(at: datetime) -> bool:
        return (occupied_at(at) if occupied_at else True) or (arrival is not None and at >= arrival)

    def arrival_warm(at: datetime) -> bool:
        return arrival is not None and arrival <= at < arrival + timedelta(hours=1)

    def wants(at: datetime) -> tuple[str, float]:
        """The period and temperature asked for at a local time, before warm-up."""
        if arrival_warm(at):
            return "comfort", float(comfort_temperature)
        if not is_occupied(at):
            return "away", float(away_temperature)
        period = times.period(at)
        return period, float({"comfort": comfort_temperature, "night": night_temperature,
                              "daytime": daytime_temperature}[period])

    # Walk the absolute timeline, so a clock change cannot create or hide a period.
    comfort_starts: list[datetime] = []
    cursor, was_comfort = start_utc, False
    while cursor <= end_utc:
        comfort = wants(local(cursor))[0] == "comfort"
        if comfort and not was_comfort and cursor > start_utc:
            # Periods start on the minute; the walk only finds the step they are in.
            exact = cursor
            while exact > cursor - _STEP and wants(local(exact - timedelta(minutes=1)))[0] == "comfort":
                exact -= timedelta(minutes=1)
            comfort_starts.append(exact)
        was_comfort = comfort
        cursor += _STEP

    leads: dict[datetime, timedelta] = {}

    def target(at: datetime) -> float:
        at_utc = at.astimezone(timezone.utc)
        value = wants(local(at))[1]
        if any(ready - lead <= at_utc < ready for ready, lead in leads.items()):
            value = max(value, float(comfort_temperature))
        return target_transform(value) if target_transform else value

    def simulate(until: float):
        return forecaster.forecast(now, indoor_temperature, outdoor_temperature, target,
                                   hours=until, step_minutes=5)

    warm_enough = float(comfort_temperature) - _TOLERANCE_C

    @cache
    def full_warm_up() -> float:
        """Minutes to get warm, or as warm as the heating can, starting right now."""
        comfort = target_transform(float(comfort_temperature)) if target_transform else float(comfort_temperature)
        points = forecaster.forecast(now, indoor_temperature, outdoor_temperature, lambda at: comfort,
                                     hours=min(hours, _MAX_LEAD_MINUTES / 60), step_minutes=5).points
        enough = min(warm_enough, points[-1].indoor_temperature - _TOLERANCE_C)
        return next(((point.at - start_utc).total_seconds() / 60
                     for point in points if point.indoor_temperature >= enough), _MAX_LEAD_MINUTES)

    for ready in comfort_starts:
        minutes_away = (ready - start_utc).total_seconds() / 60
        until = max(minutes_away, 1) / 60

        def temperature_with(minutes: float) -> float:
            leads[ready] = timedelta(minutes=minutes)
            return simulate(until).points[-1].indoor_temperature

        longest = min(_MAX_LEAD_MINUTES, minutes_away)
        if warming_for is not None and abs((ready - warming_for).total_seconds()) < 60:
            leads[ready] = timedelta(minutes=longest)
            continue
        if temperature_with(0) >= warm_enough:
            continue
        warmest = temperature_with(longest)
        if warmest < warm_enough and minutes_away <= full_warm_up():
            # Already late. Heat is felt after a delay, so waiting would look
            # harmless here at every new plan, right up to the comfort time.
            continue
        needed = min(warm_enough, warmest - _TOLERANCE_C)
        low, high = 0, int(-(-longest // 5))
        while high - low > 1:
            middle = (low + high) // 2
            if temperature_with(min(longest, middle * 5)) >= needed:
                high = middle
            else:
                low = middle
        leads[ready] = timedelta(minutes=min(longest, high * 5))

    forecast = simulate(hours)
    points = tuple(forecast.points)
    shortfall, shortfall_kind, shortfall_at = 0.0, None, None
    for point in points:
        point_local = local(point.at)
        kind, floor = wants(point_local)
        if kind == "away":
            continue
        if floor - point.indoor_temperature > max(_TOLERANCE_C + 1e-6, shortfall):
            shortfall, shortfall_kind, shortfall_at = floor - point.indoor_temperature, kind, point_local
    demand = sum(
        (max(0.0, float(getattr(a, "demand", 0.0))) + max(0.0, float(getattr(b, "demand", 0.0))))
        * 0.5 * max(0.0, (b.at - a.at).total_seconds() / 3600)
        for a, b in zip(points, points[1:])
    )
    confidence = float(getattr(forecast, "confidence", 0.0))
    provisional = (getattr(forecaster, "sample_count", 0) < 40
                   or not getattr(forecaster, "lag_learned", False)
                   or not getattr(forecaster, "demand_model_learned", False)
                   or confidence < 0.5)
    return SmartSchedulePlan(
        points=points, target_at=target,
        warm_ups=tuple(WarmUp(local(ready - lead), local(ready))
                       for ready, lead in leads.items() if lead > timedelta(0)),
        total_demand_hours=demand, provisional=provisional, confidence=confidence,
        hours=float(hours), feasible=shortfall == 0, comfort_shortfall_c=shortfall,
        shortfall_kind=shortfall_kind, shortfall_at=shortfall_at,
    )

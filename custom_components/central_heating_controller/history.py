"""What the heating did each day: hours on, demand, room temperature."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from math import isfinite

# Below this a thermostat is idling, not asking for heat.
ON_THRESHOLD = 0.05
_KEEP_DAYS = 15
# The days the screen shows, today included.
PAST_DAYS = 7
# A reading holds until the next one. Longer silences are left as unknown.
_LONGEST_HOLD = timedelta(minutes=15)
# Boilers cycle: pauses shorter than this belong to the same heating period.
JOIN_PAUSES = timedelta(minutes=20)
_TEMPERATURE_SLOT = 10
_OUTLOOK_SLOT = 30


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if isfinite(number) else None


@dataclass
class HeatingRun:
    """One stretch of heating, short pauses included in its span only."""

    start: datetime
    end: datetime
    demand_hours: float

    @property
    def on_minutes(self) -> float:
        """How long the boiler ran.

        A boiler is on or off. Heating at 25% means it runs for a quarter of
        the time, not that it is on for all of it.
        """
        return self.demand_hours * 60


@dataclass
class HeatingDay:
    """Totals for one local day."""

    known_minutes: float = 0.0
    demand_hours: float = 0.0
    rate: float | None = None
    runs: list[HeatingRun] = field(default_factory=list)

    @property
    def on_minutes(self) -> float:
        """How long the boiler ran, which is what its periods add up to."""
        return sum(run.on_minutes for run in self.runs)


def add_to_runs(runs: list[HeatingRun], start: datetime, end: datetime, demand_hours: float) -> None:
    """Append a stretch of heating, joining it to the last one across a pause."""
    if runs and start - runs[-1].end <= JOIN_PAUSES:
        runs[-1].end = max(runs[-1].end, end)
        runs[-1].demand_hours += demand_hours
    else:
        runs.append(HeatingRun(start, end, demand_hours))


def expected_runs(
    points: Sequence[tuple[datetime, float]], start: datetime, end: datetime
) -> list[HeatingRun]:
    """Turn forecast demand into heating periods between two times."""
    runs: list[HeatingRun] = []
    for (left, demand), (right, _) in zip(points, points[1:]):
        left, right = max(left, start), min(right, end)
        if right <= left or demand < ON_THRESHOLD:
            continue
        add_to_runs(runs, left, right, (right - left).total_seconds() / 3600 * demand)
    return runs


class HeatingHistory:
    """Accumulate daily totals from a heating signal; persisted as JSON."""

    def __init__(self, zone: tzinfo) -> None:
        self._zone = zone
        self.days: dict[date, HeatingDay] = {}
        # Per day: minute of the day to room temperature, real and as modelled.
        self.temperatures: dict[date, dict[int, float]] = {}
        self.outlooks: dict[date, dict[int, float]] = {}
        self._last: tuple[datetime, float | None] | None = None

    def local_date(self, at: datetime) -> date:
        return at.astimezone(self._zone).date()

    def day_start(self, day: date) -> datetime:
        return datetime(day.year, day.month, day.day, tzinfo=self._zone).astimezone(timezone.utc)

    def day(self, day: date) -> HeatingDay:
        return self.days.get(day) or HeatingDay()

    def observe(self, now: datetime, demand: bool | float | None, *,
                indoor_c: float | None = None, rate: float | None = None) -> None:
        """Record the signal at one moment and the time since the last one."""
        now = now.astimezone(timezone.utc)
        value = None if demand is None else min(1.0, max(0.0, float(demand)))
        if self._last is not None and self._last[1] is not None:
            began, held = self._last
            if timedelta(0) < now - began <= _LONGEST_HOLD:
                self._add(began, now, held)
        self._last = (now, value)
        today = self.local_date(now)
        if (tariff := _number(rate)) is not None and tariff > 0:
            self.days.setdefault(today, HeatingDay()).rate = tariff
        self._note_temperature(now, indoor_c)
        self._prune(today)

    def _note_temperature(self, at: datetime, indoor_c: float | None) -> None:
        value = _number(indoor_c)
        if value is None:
            return
        local = at.astimezone(self._zone)
        slot = (local.hour * 60 + local.minute) // _TEMPERATURE_SLOT * _TEMPERATURE_SLOT
        self.temperatures.setdefault(local.date(), {}).setdefault(slot, round(value, 2))

    def _add(self, start: datetime, end: datetime, demand: float) -> None:
        while start < end:
            day = self.local_date(start)
            until = min(end, self.day_start(day + timedelta(days=1)))
            minutes = (until - start).total_seconds() / 60
            record = self.days.setdefault(day, HeatingDay())
            record.known_minutes += minutes
            record.demand_hours += minutes / 60 * demand
            if demand >= ON_THRESHOLD:
                add_to_runs(record.runs, start, until, minutes / 60 * demand)
            start = until

    def _prune(self, today: date) -> None:
        self.days = {day: value for day, value in self.days.items()
                     if today - timedelta(days=_KEEP_DAYS) <= day <= today}
        for store in (self.temperatures, self.outlooks):
            for day in [day for day in store if not today - timedelta(days=1) <= day <= today]:
                del store[day]

    def note_outlook(self, at: datetime, temperature: float) -> None:
        """Record what the model, started at midnight, says the room is now."""
        local = at.astimezone(self._zone)
        slot = (local.hour * 60 + local.minute) // _OUTLOOK_SLOT * _OUTLOOK_SLOT
        self.outlooks.setdefault(local.date(), {}).setdefault(slot, round(temperature, 2))

    def fill_from(self, now: datetime, signal: Sequence[tuple[datetime, float | None]],
                  temperatures: Sequence[tuple[datetime, float]] = ()) -> bool:
        """Repair days this record missed, from states kept elsewhere.

        Recorded states only change when the reading does, so each one holds
        until the next however long that is. A day is replaced only when the
        recorded states know more of it than this record does.
        """
        now = now.astimezone(timezone.utc)
        rebuilt = HeatingHistory(self._zone)
        ordered = sorted((at.astimezone(timezone.utc), value) for at, value in signal if at <= now)
        for (start, demand), (end, _) in zip(ordered, [*ordered[1:], (now, None)]):
            if demand is not None and end > start:
                rebuilt._add(start, end, min(1.0, max(0.0, demand)))
        changed = False
        for day, value in rebuilt.days.items():
            known = self.days.get(day)
            if known is None or value.known_minutes > known.known_minutes + 5:
                value.rate = known.rate if known else None
                self.days[day] = value
                changed = True
        for at, value in temperatures:
            before = len(self.temperatures.get(self.local_date(at), {}))
            self._note_temperature(at, value)
            changed = changed or len(self.temperatures.get(self.local_date(at), {})) != before
        self._prune(self.local_date(now))
        return changed

    def to_dict(self) -> dict[str, object]:
        return {
            "version": 2,
            "last": [self._last[0].isoformat(), self._last[1]] if self._last else None,
            "days": {
                day.isoformat(): {
                    "known_minutes": round(value.known_minutes, 2),
                    "demand_hours": round(value.demand_hours, 4),
                    "rate": value.rate,
                    "runs": [[run.start.isoformat(), run.end.isoformat(), round(run.demand_hours, 4)]
                             for run in value.runs],
                }
                for day, value in sorted(self.days.items())
            },
            "temperatures": {day.isoformat(): sorted(map(list, slots.items()))
                             for day, slots in self.temperatures.items()},
            "outlooks": {day.isoformat(): sorted(map(list, slots.items()))
                         for day, slots in self.outlooks.items()},
        }

    @classmethod
    def from_dict(cls, data: object, zone: tzinfo, now: datetime) -> HeatingHistory:
        """Restore a snapshot, dropping anything that is not usable.

        Version 1 also stored minutes on, which counted gentle heating as fully
        on. They are ignored: the demand beside them gives the right answer.
        """
        history = cls(zone)
        if not isinstance(data, Mapping) or data.get("version") not in (1, 2):
            return history
        today = history.local_date(now)

        def entries(name: str):
            raw = data.get(name)
            for key, value in (raw.items() if isinstance(raw, Mapping) else ()):
                try:
                    yield date.fromisoformat(key), value
                except (TypeError, ValueError):
                    continue

        for day, value in entries("days"):
            if not isinstance(value, Mapping):
                continue
            numbers = [_number(value.get(key)) for key in ("known_minutes", "demand_hours")]
            if any(number is None or number < 0 for number in numbers) or numbers[0] > 1505:
                continue
            record = HeatingDay(*numbers, rate=_number(value.get("rate")))
            for run in value.get("runs") if isinstance(value.get("runs"), list) else ():
                try:
                    start, end = (datetime.fromisoformat(item) for item in run[:2])
                    hours = _number(run[-1])
                except (TypeError, ValueError, KeyError):
                    continue
                if start.tzinfo and end.tzinfo and start < end and hours is not None and hours >= 0:
                    record.runs.append(HeatingRun(start, end, hours))
            history.days[day] = record
        for name, store in (("temperatures", history.temperatures), ("outlooks", history.outlooks)):
            for day, rows in entries(name):
                slots = {row[0]: row[1] for row in rows if isinstance(row, list) and len(row) == 2
                         and isinstance(row[0], int) and 0 <= row[0] < 1440
                         and _number(row[1]) is not None} if isinstance(rows, list) else {}
                if slots:
                    store[day] = slots
        last = data.get("last")
        if isinstance(last, list) and len(last) == 2:
            try:
                at = datetime.fromisoformat(last[0])
                if at.tzinfo and at <= now:
                    history._last = (at.astimezone(timezone.utc), _number(last[1]))
            except (TypeError, ValueError):
                pass
        history._prune(today)
        return history

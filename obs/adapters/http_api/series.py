"""The entry of a time series whose slot holds the current time (#1616, RFC #1503).

Electricity price and PV forecast APIs answer with a series: the current value
is the entry whose slot ``[start, end)`` contains *now*. A slot is read in one
of three forms (see ``SlotSpec`` in ``profile.py``):

* ``start`` and ``end``: two fields of the entry (BKW).
* ``start`` or ``end`` plus a fixed ``duration`` or a ``duration_field``
  (Solcast: ``period_end`` and ``period``, counted back from the end).
* ``keys``: the timestamps are the keys of an object; a slot lasts until the
  next key (forecast.solar ``watts``). The last key opens no slot.

Times are ISO 8601, with or without offset, or epoch seconds or milliseconds.
A time without offset is in the server's time zone. Nothing here guesses a
value: a time no slot covers has no current entry.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from itertools import pairwise
from typing import Any

from obs.core.json_path import extract_json_path

#: Epoch values at or above this are milliseconds: as seconds they would lie after the year 5000.
EPOCH_MS_THRESHOLD = 1e11
MAX_DURATION_S = 31 * 86400.0

_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")
_DURATION = re.compile(r"^P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$")


class SeriesError(ValueError):
    """The answer has no readable series in the shape the profile describes."""


@dataclass(frozen=True)
class Slot:
    start: float
    end: float
    entry: Any


def _float(value: float, what: str) -> float:
    """A JSON integer beyond the float range is a broken answer, not a crash of the poll (review #1619)."""
    try:
        return float(value)
    except OverflowError:
        # Without the value: a long one makes str() itself fail (int max str digits).
        raise SeriesError(f"A {what} is beyond the range of a number") from None


def parse_time(value: Any, tz: tzinfo) -> float:
    """Epoch seconds of an ISO 8601 time or an epoch value in seconds or milliseconds."""
    if isinstance(value, bool):
        raise SeriesError(f"{value!r} is no time")
    if isinstance(value, str) and _NUMBER.match(value.strip()):
        value = float(value)
    if isinstance(value, (int, float)):
        number = _float(value, "time")
        if not math.isfinite(number):
            raise SeriesError(f"{value!r} is no time")
        return number / 1000.0 if abs(number) >= EPOCH_MS_THRESHOLD else number
    if not isinstance(value, str):
        raise SeriesError(f"{value!r} is no time")
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        raise SeriesError(f"{value!r} is no ISO 8601 time") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz)
    return moment.timestamp()


def parse_duration(value: Any) -> float:
    """Seconds of an ISO 8601 duration (``PT30M``, ``P1D``) or of a number of seconds."""
    if isinstance(value, bool):
        raise SeriesError(f"{value!r} is no duration")
    if isinstance(value, (int, float)):
        seconds = _float(value, "duration")
    elif isinstance(value, str) and (match := _DURATION.match(value.strip())):
        weeks, days, hours, minutes, secs = (float(part) if part else 0.0 for part in match.groups())
        seconds = (weeks * 7 + days) * 86400 + hours * 3600 + minutes * 60 + secs
    else:
        raise SeriesError(f"{value!r} is no duration")
    if not math.isfinite(seconds) or not 0 < seconds <= MAX_DURATION_S:
        raise SeriesError(f"The duration {value!r} is not between 0 and {MAX_DURATION_S:.0f} s")
    return seconds


def _field(entry: Any, path: str) -> Any:
    try:
        return extract_json_path(entry, path)
    except (KeyError, IndexError, TypeError, ValueError):
        raise SeriesError(f"An entry has no {path!r}") from None


def _parts(data: Any, paths: list[str]) -> list[Any]:
    """The series at *paths* that the answer holds; an error only when it holds none of them.

    A missing one is no error as long as another is there: at midnight ``days.${date.tomorrow}`` moves
    on to a day the stored answer does not have yet, while ``days.${date.today}`` still holds the
    current slot (review #1619).
    """
    parts = []
    for path in paths:
        try:
            parts.append(extract_json_path(data, path))
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    if not parts:
        raise SeriesError(f"No series at {' or '.join(repr(path) for path in paths)}")
    return parts


def _key_slots(parts: list[Any], tz: tzinfo) -> list[Slot]:
    """Slots of objects whose keys are the times: a slot lasts until the next key of its object.

    The last key of an object opens no slot, except into the next object (Tibber-like today and
    tomorrow) when the gap to its first key is at most the object's own last step. A wider gap is
    a gap: bridging it would report the last value as current where the API has none.
    """
    objects: list[list[tuple[float, Any]]] = []
    for part in parts:
        if not isinstance(part, dict):
            raise SeriesError("A series of timestamp keys is a JSON object")
        items = sorted(((parse_time(key, tz), entry) for key, entry in part.items()), key=lambda item: item[0])
        if items:
            objects.append(items)
    objects.sort(key=lambda items: items[0][0])
    slots = []
    for index, items in enumerate(objects):
        slots.extend(Slot(start, end, entry) for (start, entry), (end, _) in pairwise(items) if end > start)
        if len(items) > 1 and index + 1 < len(objects):
            (before, _), (last, entry) = items[-2], items[-1]
            following = objects[index + 1][0][0]
            if 0 < following - last <= last - before:
                slots.append(Slot(last, following, entry))
    slots.sort(key=lambda slot: slot.start)
    return slots


def read_slots(data: Any, paths: list[str], slot: Any, tz: tzinfo) -> list[Slot]:
    """Every slot of the series at *paths* (rendered already), in the order of the answer.

    *slot* is the profile's ``SlotSpec``.
    """
    parts = _parts(data, paths)
    if slot.keys:
        return _key_slots(parts, tz)
    slots = []
    for part in parts:
        if not isinstance(part, (list, dict)):
            raise SeriesError("A series is a JSON list or object")
        for entry in part if isinstance(part, list) else part.values():
            start = parse_time(_field(entry, slot.start), tz) if slot.start else None
            end = parse_time(_field(entry, slot.end), tz) if slot.end else None
            if start is None or end is None:
                duration = parse_duration(slot.duration if slot.duration else _field(entry, slot.duration_field or ""))
                start = end - duration if start is None else start  # type: ignore[operator]
                end = start + duration if end is None else end
            if end <= start:
                raise SeriesError("A slot ends before it starts")
            slots.append(Slot(start, end, entry))
    return slots


def current_slot(slots: list[Slot], now: float) -> Slot | None:
    """The first slot that holds *now*: its start belongs to it, its end does not."""
    return next((slot for slot in slots if slot.start <= now < slot.end), None)


def next_boundary(slots: list[Slot], now: float) -> float | None:
    """The first start or end after *now*: there the current entry can change."""
    return min((edge for slot in slots for edge in (slot.start, slot.end) if edge > now), default=None)


def local_date(now: float, tz: tzinfo) -> date:
    return datetime.fromtimestamp(now, tz).date()


def next_midnight(now: float, tz: tzinfo) -> float:
    """The next local midnight after *now*; there ``${date.today}`` moves on."""
    tomorrow = local_date(now, tz) + timedelta(days=1)
    return datetime.combine(tomorrow, time(0), tzinfo=tz).timestamp()

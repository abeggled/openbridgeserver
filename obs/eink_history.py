"""Recorded values and axis positions for the charts on e-ink displays.

Time ranges, resolution and bar widths follow the Visu
(frontend/src/widgets/Chart/timeRangePresets.ts and Widget.vue).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any
from uuid import UUID

from obs.core.registry import get_registry
from obs.datetime_format import format_datetime
from obs.history.factory import get_history_plugin

DEFAULT_TIME_RANGE = "last_7d"
_DURATIONS = {
    "last_5m": timedelta(minutes=5),
    "last_15m": timedelta(minutes=15),
    "last_30m": timedelta(minutes=30),
    "last_1h": timedelta(hours=1),
    "last_3h": timedelta(hours=3),
    "last_6h": timedelta(hours=6),
    "last_12h": timedelta(hours=12),
    "last_24h": timedelta(hours=24),
    "last_2d": timedelta(days=2),
    "last_7d": timedelta(days=7),
    "last_30d": timedelta(days=30),
    "last_90d": timedelta(days=90),
}
_RAW_LIMIT = 10_000
# Beyond this, axis labels are meaningless and float steps lose their precision.
_VALUE_LIMIT = 1e15
_HOUR = 3600
_DAY = 24 * _HOUR
_TICK_STEPS = (60, 300, 900, 1800, _HOUR, 3 * _HOUR, 6 * _HOUR, 12 * _HOUR, _DAY, 2 * _DAY, 7 * _DAY, 14 * _DAY, 28 * _DAY)


@dataclass(frozen=True)
class HistoryRequest:
    datapoint_id: str
    time_range: str
    bars: bool = False


@dataclass(frozen=True)
class History:
    # Timestamp, value and the number of readings behind it.
    points: tuple[tuple[float, float, float], ...]
    start: float
    end: float
    unit: str = ""
    # Width and origin of the bars in seconds; a width of 0 draws a line.
    bar_seconds: float = 0
    bar_origin: float = 0
    region: str = "de-DE"
    zone: tzinfo = UTC


def time_range(preset: str, now: datetime, zone: tzinfo) -> tuple[datetime, datetime]:
    if preset in _DURATIONS:
        return now - _DURATIONS[preset], now
    today = now.astimezone(zone).date()

    def midnight(day: date) -> datetime:
        return datetime.combine(day, time.min, zone).astimezone(UTC)

    def before(day: date) -> datetime:
        # History queries include their upper bound, but midnight belongs to the next day.
        return midnight(day) - timedelta(microseconds=1)

    monday = today - timedelta(days=today.weekday())
    first = today.replace(day=1)
    match preset:
        case "today":
            return midnight(today), now
        case "this_week":
            return midnight(monday), now
        case "this_month":
            return midnight(first), now
        case "yesterday":
            return midnight(today - timedelta(days=1)), before(today)
        case "last_week":
            return midnight(monday - timedelta(days=7)), before(monday)
        case "last_month":
            return midnight((first - timedelta(days=1)).replace(day=1)), before(first)
    return now - _DURATIONS[DEFAULT_TIME_RANGE], now


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if abs(number) < _VALUE_LIMIT else None  # also rejects NaN and infinity


def _timestamp(value: Any) -> float | None:
    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


def _aggregate_interval(seconds: float) -> tuple[str, int]:
    if seconds <= 7 * _DAY:
        return "1h", _HOUR
    if seconds <= 31 * _DAY:
        return "6h", 6 * _HOUR
    return "12h", 12 * _HOUR


async def read_history(request: HistoryRequest, now: datetime, zone: tzinfo, region: str) -> History | None:
    try:
        key = UUID(request.datapoint_id)
    except ValueError:
        return None
    datapoint = get_registry().get(key)
    if datapoint is None:
        return None
    first, last = time_range(request.time_range, now, zone)
    start, end = first.timestamp(), last.timestamp()
    seconds = end - start
    plugin = get_history_plugin()
    if seconds <= _DAY:
        rows = [(row["ts"], row["v"], 1) for row in await plugin.query(key, first, last, _RAW_LIMIT)]
        # Half an hour per bar, but between 24 and 96 bars.
        width = seconds / min(96, max(24, round(seconds / 1800)))
        origin = start
    else:
        interval, width = _aggregate_interval(seconds)
        rows = [(row["bucket"], row["v"], row.get("n") or 1) for row in await plugin.aggregate(key, "avg", interval, first, last)]
        origin = start // width * width
    points = []
    for moment, value, weight in rows:
        timestamp, number = _timestamp(moment), _number(value)
        if timestamp is None or number is None:
            continue
        if seconds > _DAY and not request.bars:
            timestamp = min(max(timestamp + width, start), end)  # an average is known at the end of its interval
        points.append((timestamp, number, weight))
    return History(
        tuple(sorted(points)),
        start,
        end,
        datapoint.unit or "",
        width if request.bars else 0,
        origin,
        region,
        zone,
    )


def bars(history: History, maximum: int) -> list[tuple[float, float, float]]:
    """Average the readings into at most about *maximum* bars of start, end and value."""
    width = history.bar_seconds
    while (history.end - history.bar_origin) / width > max(1, maximum):
        width *= 2
    groups: dict[int, tuple[float, float]] = {}
    for timestamp, value, weight in history.points:
        index = int((min(timestamp, history.end - 0.001) - history.bar_origin) // width)
        total, count = groups.get(index, (0, 0))
        groups[index] = total + value * weight, count + weight
    result = []
    for index, (total, count) in sorted(groups.items()):
        left = history.bar_origin + index * width
        result.append((max(left, history.start), min(left + width, history.end), total / count))
    return result


def value_ticks(low: float, high: float, maximum: int) -> tuple[list[float], int]:
    """Round axis values that enclose *low* and *high*, and the decimals they need."""
    if high - low <= max(abs(low), abs(high)) * 1e-9:
        padding = abs(low) * 0.1 or 1
        low, high = low - padding, high + padding
    target = (high - low) / max(1, maximum - 1)
    magnitude = 10.0 ** math.floor(math.log10(target))
    step = next(factor * magnitude for factor in (1, 2, 5, 10) if factor * magnitude >= target * (1 - 1e-9))
    decimals = min(12, max(0, -math.floor(math.log10(step) + 1e-9)))
    return [index * step for index in range(math.floor(low / step + 1e-9), math.ceil(high / step - 1e-9) + 1)], decimals


def _day_pattern(region: str) -> str:
    if region == "en-US":
        return "MM/dd"
    return "dd.MM." if region.startswith("de") or region.endswith("CH") else "dd/MM"


def _instants(wall: datetime) -> list[datetime]:
    """When a local time occurs: twice as clocks go back, never as they go forward."""
    both = (wall, wall.replace(fold=1))
    return [moment for moment in both if moment.astimezone(UTC).astimezone(wall.tzinfo).replace(tzinfo=None, fold=0) == wall.replace(tzinfo=None)]


def time_ticks(history: History, maximum: int) -> list[tuple[float, str]]:
    """Labels at round local times; midnight is labelled with the date."""
    seconds = history.end - history.start
    step = next((step for step in _TICK_STEPS if seconds / step <= max(1, maximum)), _TICK_STEPS[-1])
    day = datetime.fromtimestamp(history.start, history.zone).date()
    last = datetime.fromtimestamp(history.end, history.zone).date()
    ticks: dict[float, str] = {}
    while day <= last:
        if day.toordinal() % max(1, step // _DAY) == 1 % max(1, step // _DAY):
            for offset in range(0, _DAY, min(step, _DAY)):
                wall = datetime.combine(day, time(offset // _HOUR, offset % _HOUR // 60), history.zone)
                # A day whose midnight is skipped still starts, just later, and keeps its date label.
                for moment in _instants(wall) if offset else [wall]:
                    if history.start <= moment.timestamp() <= history.end:
                        ticks.setdefault(moment.timestamp(), format_datetime(wall, "HH:mm" if offset else _day_pattern(history.region)))
        day += timedelta(days=1)
    return sorted(ticks.items())

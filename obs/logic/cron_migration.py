"""One-time migration of stored cron expressions to the OBS cron dialect (#1567).

Up to release 2026.11.0, OBS handed the text of a Trigger block straight to
croniter 6.2. This module reads such a text the way croniter 6.2 did and writes
an expression of the OBS dialect (:mod:`obs.logic.cron_dialect`) with the same
schedule. It reproduces croniter 6.2's quirks on purpose; they are what a stored
expression meant:

- 6 fields carry the second **last**, 7 fields a year last.
- A range whose end lies before its start wraps, but its step restarts at the
  field minimum after skipping ``step - (values left before the wrap)``:
  ``50-10/15`` is 50 and 06.
- ``a-a`` and a step from the field maximum (``59/15``, ``sat/2``) cover the
  whole field with that step.
- Weekday 7 is Sunday only in 5 fields; day 0 is day 1 only in 6 fields.
- Every value of a range is checked once more as a single value: ``0-5`` as days
  is out of range in 5 fields, but days 1–5 in 6 fields.
- Day and weekday combine with OR whenever both are restricted after expansion,
  and a whole-field list counts as ``*`` unless the other day field holds no ``*``
  character at all.

``L``, ``W``, ``#``, croniter's ``H``/``R`` hashing and a restricted year have no
counterpart in the dialect: such an expression stays as it is and is reported.

An expression croniter 6.2 rejected never fired. If the dialect reads it, it
stays as it is, but stays off as well: :data:`REJECTED_KEY` keeps the rejected
text beside it, and the block is not scheduled while its expression is that
text (:func:`is_rejected`). Any other expression, i.e. a correction, schedules it.
The croniter 6.2 behaviour is pinned by ``tests/unit/logic/test_cron_migration.py``
against fire times recorded with croniter 6.2.4.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from obs.logic.cron_dialect import DAY, FIELDS, WEEKDAY, CronSchedule, CronSyntaxError, format_schedule, parse

logger = logging.getLogger(__name__)

# croniter 6.2 field order (minute, hour, day, month, weekday, second, year) → OBS field.
_LEGACY_TO_OBS = (1, 2, 3, 4, 5, 0)
_MINUTE_L, _HOUR_L, _DAY_L, _MONTH_L, _DOW_L, _SECOND_L, _YEAR_L = range(7)
_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 6), (0, 59), (1970, 2099))
_ALIASES = {
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}
_MONTHS = {name: index for index, name in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
_WEEKDAYS = {name: index for index, name in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))}
_RANGE_RE = re.compile(r"^([^-]+)-([^-/]+)(/(\d+))?$")


# Beside ``cron`` in a Trigger block: the text croniter 6.2 rejected.
REJECTED_KEY = "cron_rejected"


def is_rejected(data: Any) -> bool:
    """Whether a Trigger block still holds the expression croniter 6.2 rejected."""
    return isinstance(data, dict) and data.get(REJECTED_KEY) is not None and data.get("cron") == data[REJECTED_KEY]


class LegacyCronError(ValueError):
    """croniter 6.2 rejected the expression: it never fired."""


class UnmigratableCronError(ValueError):
    """croniter 6.2 accepted the expression, but the dialect cannot express it."""


def _legacy_number(token: str, field: int, count: int) -> int:
    if token.isdigit():
        number = int(token)
    elif field == _MONTH_L and token in _MONTHS:
        number = _MONTHS[token]
    elif field == _DOW_L and token in _WEEKDAYS:
        number = _WEEKDAYS[token]
    else:
        raise LegacyCronError(f"{token!r} is not acceptable")
    return _legacy_alias(number, field, count)


def _legacy_alias(number: int, field: int, count: int) -> int:
    """croniter 6.2's LOWMAP, with the field counts it applies to."""
    if field == _DOW_L and number == 7 and count == 5:
        return 0
    if field == _DAY_L and number == 0 and count == 6:
        return 1
    return number


def _legacy_checked(numbers: Iterable[int], field: int, count: int) -> list[int]:
    """croniter 6.2 reads every value of a range once more as a single value."""
    minimum, maximum = _RANGES[field]
    values = [_legacy_alias(number, field, count) for number in numbers]
    if any(not minimum <= value <= maximum for value in values):
        raise LegacyCronError("out of range")
    return values


def _legacy_range(low: int, high: int, step: int, field: int) -> list[int]:
    minimum, maximum = _RANGES[field]
    if max(low, high) > maximum:
        raise LegacyCronError("out of bands")
    if low == high:
        return list(range(minimum, maximum + 1, step))
    if low < high:
        return list(range(low, high + 1, step))
    # Across the boundary: croniter 6.2 restarts the step at the minimum, after
    # skipping what the step had left beyond the maximum. low <= maximum here, so
    # values is never empty.
    size = maximum - minimum + 1
    values = list(range(low, maximum + 1, step))
    position = values[-1] - minimum
    already_skipped = size - 1 - position
    to_skip = step - already_skipped if position + step > size and already_skipped < step else 0
    return values + list(range(minimum + to_skip, high + 1, step))


def _legacy_item(item: str, field: int, count: int) -> list[int] | None:
    """The values of one list item; ``None`` for ``*``."""
    minimum, maximum = _RANGES[field]
    if item == "?" and field in (_DAY_L, _DOW_L):
        return None
    if "?" in item:
        raise LegacyCronError("'?' is only a whole day field")
    if (field == _DOW_L and ("#" in item or item.startswith("l"))) or (field == _DAY_L and ("w" in item or item == "l")):
        raise UnmigratableCronError(f"{item!r} (L, W or #) has no counterpart in the OBS cron dialect")
    if re.match(r"^[hr](\(|/|$)", item):
        raise UnmigratableCronError(f"{item!r} (hashed value) has no counterpart in the OBS cron dialect")
    text = re.sub(r"^\*(/.+)$", rf"{minimum}-{maximum}\1", item)
    match = _RANGE_RE.search(text)
    if not match and "/" in text:
        text = re.sub(r"^(.+)/(.+)$", rf"\1-{maximum}/\2", text)
        match = _RANGE_RE.search(text)
    if match:
        low_text, high_text, step_text = match.group(1), match.group(2), match.group(4) or "1"
        if field == _DAY_L and high_text == "l":
            high_text = "31"
        step = int(step_text)
        if step == 0:
            raise LegacyCronError("step 0")
        values = _legacy_range(_legacy_number(low_text, field, count), _legacy_number(high_text, field, count), step, field)
        return _legacy_checked(values, field, count)
    if text == "*":
        return None
    if text.startswith("-"):
        raise LegacyCronError("negative numbers not allowed")
    return _legacy_checked([_legacy_number(text, field, count)], field, count)


def legacy_schedule(expression: Any) -> CronSchedule:
    """The schedule croniter 6.2 read from *expression*.

    Raises :class:`LegacyCronError` for an expression croniter 6.2 rejected and
    :class:`UnmigratableCronError` for one the dialect cannot express.
    """
    if not isinstance(expression, str):
        raise LegacyCronError("not text")
    text = expression.lower()
    text = _ALIASES.get(text, text)
    fields = text.split()
    count = len(fields)
    if count not in (5, 6, 7):
        raise LegacyCronError("5, 6 or 7 fields expected")
    expanded: list[list[int] | None] = []
    for field, field_text in enumerate(fields):
        values: set[int] = set()
        star = False
        for item in field_text.split(","):
            item_values = _legacy_item(item, field, count)
            if item_values is None:
                star = True
            else:
                values |= set(item_values)
        minimum, maximum = _RANGES[field]
        if star:
            expanded.append(None)
            continue
        whole = len(values) == maximum - minimum + 1
        other = {_DAY_L: _DOW_L, _DOW_L: _DAY_L}.get(field)
        if whole and (other is None or "*" in fields[other]):
            expanded.append(None)
        else:
            expanded.append(sorted(values))
    if count == 7:
        if expanded[_YEAR_L] is not None:
            raise UnmigratableCronError("a restricted year has no counterpart in the OBS cron dialect")
        expanded.pop()
    if count == 5:
        expanded.append([0])
    obs_fields: list[frozenset[int] | None] = [None] * 6
    for legacy_field, obs_field in enumerate(_LEGACY_TO_OBS):
        values = expanded[legacy_field]
        _name, low, high = FIELDS[obs_field]
        obs_fields[obs_field] = None if values is None or len(values) == high - low + 1 else frozenset(values)
    day_or = expanded[_DAY_L] is not None and expanded[_DOW_L] is not None
    if day_or and (obs_fields[DAY] is None or obs_fields[WEEKDAY] is None):
        # One day field covers every day, so every day fires.
        obs_fields[DAY] = obs_fields[WEEKDAY] = None
        day_or = False
    return CronSchedule(*obs_fields, day_or=day_or)


@dataclass(frozen=True)
class CronMigration:
    """What happens to one stored expression."""

    expression: Any
    migrated: str | None  # the new text, or None if the text stays
    problem: str | None = None  # why the text stays although it may not work as before
    rejected: bool = False  # croniter 6.2 rejected it, the dialect reads it: it stays off


def migrate_expression(expression: Any) -> CronMigration:
    """The OBS dialect expression with the croniter 6.2 schedule of *expression*."""
    try:
        legacy = legacy_schedule(expression)
    except UnmigratableCronError as exc:
        return CronMigration(expression, None, str(exc))
    except ValueError as exc:  # LegacyCronError, or int() on a digit like "²"
        # It never fired, and it does not start to fire unasked under the
        # dialect's reading of it; an expression the dialect rejects too stays off anyway.
        try:
            parse(expression)
        except CronSyntaxError:
            return CronMigration(expression, None, f"croniter 6.2 rejected it ({exc})")
        return CronMigration(expression, None, f"croniter 6.2 rejected it ({exc}); it stays off until it is corrected", rejected=True)
    try:
        if parse(expression) == legacy:
            return CronMigration(expression, None)
    except CronSyntaxError:
        pass
    return CronMigration(expression, format_schedule(legacy))


@dataclass(frozen=True)
class FlowCronChange:
    node_id: str
    migration: CronMigration


def _migrate_node(node_id: Any, node_type: Any, data: Any) -> FlowCronChange | None:
    if node_type != "timer_cron" or not isinstance(data, dict) or "cron" not in data:
        return None  # without "cron" the default "0 7 * * *" reads alike in both
    migration = migrate_expression(data["cron"])
    if migration.migrated is not None:
        data["cron"] = migration.migrated
    if migration.rejected:
        data[REJECTED_KEY] = migration.expression
    if migration.migrated is None and migration.problem is None:
        return None
    return FlowCronChange(str(node_id), migration)


def migrate_flow(flow: dict[str, Any]) -> list[FlowCronChange]:
    """Rewrite every Trigger block of the flow dict *flow* in place.

    Returns the blocks whose text changed or that need attention.
    """
    nodes = flow.get("nodes")
    if not isinstance(nodes, list):
        return []
    changes = (_migrate_node(node.get("id"), node.get("type"), node.get("data")) for node in nodes if isinstance(node, dict))
    return [change for change in changes if change is not None]


def migrate_flow_model(flow: Any) -> list[FlowCronChange]:
    """:func:`migrate_flow` for a validated ``FlowData`` model."""
    changes = (_migrate_node(node.id, node.type, node.data) for node in flow.nodes)
    return [change for change in changes if change is not None]


def log_changes(graph: str, changes: Iterable[FlowCronChange]) -> None:
    for change in changes:
        migration = change.migration
        if migration.migrated is not None:
            logger.info(
                "Cron migration graph=%s node=%s: %r -> %r (same schedule as before)", graph, change.node_id, migration.expression, migration.migrated
            )
        else:
            logger.warning("Cron migration graph=%s node=%s: %r left unchanged: %s", graph, change.node_id, migration.expression, migration.problem)

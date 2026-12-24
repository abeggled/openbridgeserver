"""The OBS cron dialect of the Trigger block (``timer_cron``, #1567).

A stored cron expression must keep its meaning across croniter releases: croniter
6, 7 and 8 read ranges across a field boundary, steps from a field maximum and the
combination of day of month and day of week differently. OBS therefore parses the
expression itself, by the rules below, and hands croniter only a canonical form
made of explicit number lists, which every croniter version reads alike.

Syntax:

- 5 fields ``minute hour day month weekday`` (second 0), or 6 fields with the
  second **first**: ``second minute hour day month weekday``.
- A field is ``*`` or a comma list of items. An item is a value ``a``, a range
  ``a-b`` or either one followed by a step ``/n``; ``*/n`` steps through the whole
  field and ``a/n`` from ``a`` to the field maximum.
- A range whose end lies before its start runs across the field boundary:
  ``50-10/15`` in the minute field is 50 and 05, ``22-2`` in the hour field is
  22, 23, 0, 1, 2. ``a-a`` is the single value ``a``.
- Months accept ``jan``–``dec``, weekdays ``sun``–``sat``; weekday 0 and 7 are
  both Sunday, also as the start of a step (``7/2`` is ``0/2``). Names and numbers are case-insensitive and may have leading zeros.
- Day and weekday: if both fields are restricted (neither is exactly ``*``), a
  day matching **either** fires, as in classic cron. Otherwise the restricted one
  alone decides.
- Not part of the dialect: ``L``, ``W``, ``#``, ``?``, a year field, ``@daily``
  style aliases and croniter's ``H`` hashing.

The next fire time itself still comes from croniter (decision in #1567: the
transitions to and from daylight saving time stay with croniter, pinned by
contract tests).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

# (name, minimum, maximum) in the order of the 6-field OBS form.
SECOND, MINUTE, HOUR, DAY, MONTH, WEEKDAY = range(6)
FIELDS: tuple[tuple[str, int, int], ...] = (
    ("second", 0, 59),
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day", 1, 31),
    ("month", 1, 12),
    ("weekday", 0, 6),
)

_MONTH_NAMES = {
    name: index for index, name in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)
}
_WEEKDAY_NAMES = {name: index for index, name in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))}


class CronSyntaxError(ValueError):
    """An expression outside the OBS cron dialect.

    ``code`` names the problem for the UI (``logic.cron.errors.<code>``), ``field``
    the 0-based field of the 6-field form it was found in, if any.
    """

    def __init__(self, code: str, message: str, *, field: int | None = None, token: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.field = field
        self.token = token


@dataclass(frozen=True)
class CronSchedule:
    """A parsed expression: the matching values of each field.

    ``None`` stands for an unrestricted field. ``day_or`` is true when both day
    fields are restricted, so that a day matching either one fires.
    """

    seconds: frozenset[int] | None
    minutes: frozenset[int] | None
    hours: frozenset[int] | None
    days: frozenset[int] | None
    months: frozenset[int] | None
    weekdays: frozenset[int] | None
    day_or: bool

    def croniter_expression(self) -> str:
        """The canonical form for croniter: explicit lists, seconds as 6th field.

        Only plain number lists and ``*`` occur, and never a list covering a whole
        field, so no croniter version applies its own wildcard or day rules.
        """
        parts = (self.minutes, self.hours, self.days, self.months, self.weekdays, self.seconds)
        return " ".join(_list_text(values) for values in parts)


def _list_text(values: frozenset[int] | None) -> str:
    return "*" if values is None else ",".join(str(value) for value in sorted(values))


def _compact(values: frozenset[int] | None, field: int) -> str:
    """Readable text for a set of values: ``*``, ``*/n``, ``a-b/n``, ranges and lists."""
    if values is None:
        return "*"
    _name, low, high = FIELDS[field]
    ordered = sorted(values)
    if len(ordered) >= 3:  # two values stay a list: "0,6" reads better than "*/6"
        for step in range(2, high - low + 1):
            if set(range(low, high + 1, step)) == values:
                return f"*/{step}"
        step = ordered[1] - ordered[0]
        if step > 1 and ordered == list(range(ordered[0], ordered[-1] + 1, step)):
            return f"{ordered[0]}-{ordered[-1]}/{step}"
    parts: list[str] = []
    start = previous = ordered[0]
    for value in [*ordered[1:], None]:
        if value is not None and value == previous + 1:
            previous = value
            continue
        if previous - start >= 2:
            parts.append(f"{start}-{previous}")
        else:
            parts.extend(str(number) for number in range(start, previous + 1))
        if value is not None:
            start = previous = value
    return ",".join(parts)


def format_schedule(schedule: CronSchedule) -> str:
    """An OBS dialect expression for *schedule*; 5 fields when the second is 0."""
    texts = [
        _compact(values, field)
        for field, values in enumerate((schedule.seconds, schedule.minutes, schedule.hours, schedule.days, schedule.months, schedule.weekdays))
    ]
    if schedule.seconds == frozenset({0}):
        texts.pop(SECOND)
    return " ".join(texts)


def _whole_number(digits: str) -> int | None:
    """``int()`` of ASCII digits; ``None`` past Python's digit limit for ``int()``."""
    try:
        return int(digits)
    except ValueError:
        return None


def _number(token: str, field: int, expression: str) -> int:
    text = token.lower()
    if field == MONTH and text in _MONTH_NAMES:
        return _MONTH_NAMES[text]
    if field == WEEKDAY and text in _WEEKDAY_NAMES:
        return _WEEKDAY_NAMES[text]
    if not (text.isascii() and text.isdigit()):
        raise CronSyntaxError("invalidValue", f"{expression!r}: {token!r} is no valid {FIELDS[field][0]}", field=field, token=token)
    _name, low, high = FIELDS[field]
    number = _whole_number(text)
    # Weekday 7 is Sunday, like 0.
    if number is None or not low <= number <= (7 if field == WEEKDAY else high):
        raise CronSyntaxError("outOfRange", f"{expression!r}: {FIELDS[field][0]} {token!r} is out of range {low}-{high}", field=field, token=token)
    return number


def _item_values(item: str, field: int, expression: str) -> set[int]:
    _name, low, high = FIELDS[field]
    span, slash, step_text = item.partition("/")
    step = 1
    if slash:
        step = _whole_number(step_text) if step_text.isascii() and step_text.isdigit() else None
        if not step:
            raise CronSyntaxError("invalidStep", f"{expression!r}: step {step_text!r} must be a whole number of at least 1", field=field, token=item)
    if span == "*":
        start, end = low, high
    elif "-" in span:
        start_text, _, end_text = span.partition("-")
        start, end = _number(start_text, field, expression), _number(end_text, field, expression)
        if field == WEEKDAY and start == 0 and end == 7:
            end = 6  # Sunday to Sunday: the whole week
    else:
        start = _number(span, field, expression)
        end = high if slash else start
    if field == WEEKDAY:
        # Weekday 7 is Sunday (0); a range ending on it wraps like ``5-0``.
        start, end = start % 7, end % 7
    size = high - low + 1
    if end < start:
        end += size  # across the field boundary
    return {low + (value - low) % size for value in range(start, end + 1, step)}


def _field_values(text: str, field: int, expression: str) -> frozenset[int] | None:
    if text == "*":
        return None
    values: set[int] = set()
    for item in text.split(","):
        if not item:
            raise CronSyntaxError("emptyItem", f"{expression!r}: empty list item in {FIELDS[field][0]}", field=field, token=text)
        values |= _item_values(item, field, expression)
    _name, low, high = FIELDS[field]
    if len(values) == high - low + 1:
        return None
    return frozenset(values)


def parse(expression: Any) -> CronSchedule:
    """Parse an OBS cron expression; raises :class:`CronSyntaxError`."""
    if not isinstance(expression, str):
        raise CronSyntaxError("notText", "the cron expression must be text")
    fields = expression.split()
    if len(fields) == 5:
        fields = ["0", *fields]
    elif len(fields) != 6:
        raise CronSyntaxError("fieldCount", f"{expression!r}: 5 or 6 fields expected, got {len(fields)}")
    for index, text in enumerate(fields):
        lowered = text.lower()
        if any(mark in lowered for mark in ("l", "w", "#", "?", "h")) and not _only_names(lowered, index):
            raise CronSyntaxError(
                "unsupported", f"{expression!r}: {text!r} uses syntax outside the OBS cron dialect (L, W, #, ?, H)", field=index, token=text
            )
    values = [_field_values(text, index, expression) for index, text in enumerate(fields)]
    day_or = fields[DAY] != "*" and fields[WEEKDAY] != "*"
    if day_or and (values[DAY] is None or values[WEEKDAY] is None):
        # One day field covers every day, so every day fires.
        values[DAY] = values[WEEKDAY] = None
        day_or = False
    return CronSchedule(*values, day_or=day_or)


def _only_names(text: str, field: int) -> bool:
    """True if every letter in *text* belongs to a month or weekday name of *field*."""
    names = _MONTH_NAMES if field == MONTH else _WEEKDAY_NAMES if field == WEEKDAY else {}
    for item in text.replace("-", ",").replace("/", ",").split(","):
        if item and not item.isdigit() and item not in names:
            return False
    return True


def croniter_expression(expression: Any) -> str:
    """The canonical croniter form of an OBS cron expression."""
    return parse(expression).croniter_expression()


def next_fire(expression: Any, now: datetime) -> datetime:
    """The next fire time after *now*, in *now*'s time zone."""
    from croniter import croniter

    return croniter(croniter_expression(expression), now).get_next(datetime)


def schedule_problem(expression: Any, now: datetime) -> str | None:
    """Why *expression* can never fire from *now* on, or ``None`` if it can."""
    from croniter import CroniterBadDateError

    try:
        next_fire(expression, now)
    except CronSyntaxError as exc:
        return f"invalid cron expression: {exc}"
    except CroniterBadDateError:
        return "the cron expression has no future match"
    except Exception:  # noqa: BLE001 - no verdict on the expression; _cron_loop logs it and retries
        return None
    return None

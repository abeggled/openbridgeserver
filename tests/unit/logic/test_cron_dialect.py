"""The OBS cron dialect of the Trigger block (#1567): golden tests against the spec.

The spec is the module docstring of ``obs.logic.cron_dialect``. Fire times are
checked against an enumerator written here independently of croniter, so a
croniter release that reads the canonical form differently fails these tests.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from obs.logic import cron_dialect
from obs.logic.cron_dialect import CronSchedule, CronSyntaxError, croniter_expression, format_schedule, next_fire, parse, schedule_problem

ZURICH = ZoneInfo("Europe/Zurich")


def _set(*values):
    return frozenset(values)


class TestParse:
    @pytest.mark.parametrize(
        ("expression", "field", "values"),
        [
            # five fields: second 0
            ("0 7 * * *", "seconds", _set(0)),
            ("0 7 * * *", "hours", _set(7)),
            # six fields: the second first
            ("30 * * * * *", "seconds", _set(30)),
            ("30 15 * * * *", "minutes", _set(15)),
            ("* * * * * *", "seconds", None),
            # steps
            ("*/15 * * * *", "minutes", _set(0, 15, 30, 45)),
            ("10/20 * * * *", "minutes", _set(10, 30, 50)),
            ("10-40/15 * * * *", "minutes", _set(10, 25, 40)),
            ("59/15 * * * *", "minutes", _set(59)),
            ("0 23/6 * * *", "hours", _set(23)),
            # ranges across the field boundary
            ("50-10/15 * * * *", "minutes", _set(50, 5)),
            ("0 22-2 * * *", "hours", _set(22, 23, 0, 1, 2)),
            ("0 22-2/3 * * *", "hours", _set(22, 1)),
            ("0 0 1 nov-feb *", "months", _set(11, 12, 1, 2)),
            ("0 0 30-2 * *", "days", _set(30, 31, 1, 2)),
            ("5-5 * * * *", "minutes", _set(5)),
            # lists, leading zeros, names in any case
            ("0 6,18 * * *", "hours", _set(6, 18)),
            ("05,010 * * * *", "minutes", _set(5, 10)),
            ("0 0 1 JAN-Mar *", "months", _set(1, 2, 3)),
            ("0 0 1 dec/3 *", "months", _set(12)),
            # weekday 0 and 7 are Sunday
            ("0 0 * * 7", "weekdays", _set(0)),
            ("0 0 * * 5-7", "weekdays", _set(5, 6, 0)),
            ("0 0 * * fri-mon", "weekdays", _set(5, 6, 0, 1)),
            ("0 0 * * 7/2", "weekdays", _set(0, 2, 4, 6)),  # like 0/2
            ("0 0 1 jul *", "months", _set(7)),  # a name with an "l" is no L
            ("0 0 * * */2", "weekdays", _set(0, 2, 4, 6)),
            ("0 0 * * MON-FRI", "weekdays", _set(1, 2, 3, 4, 5)),
            # a list covering the whole field is no restriction
            ("0-59 * * * *", "minutes", None),
            ("0 0 * * 0-7", "weekdays", None),
            ("0 0 * * 1-7", "weekdays", None),
            ("0 0 * * 0-6", "weekdays", None),
        ],
    )
    def test_field_values(self, expression, field, values):
        assert getattr(parse(expression), field) == values

    @pytest.mark.parametrize(
        ("expression", "day_or"),
        [
            ("0 0 13 * 5", True),
            ("0 0 */5 * 1", True),
            ("0 0 * * 5", False),
            ("0 0 13 * *", False),
            ("0 0 * * *", False),
            ("0 0 13 * 0-6", False),
        ],
    )
    def test_day_and_weekday_combine_with_or_when_both_are_restricted(self, expression, day_or):
        assert parse(expression).day_or is day_or

    @pytest.mark.parametrize(
        ("expression", "code", "field"),
        [
            (None, "notText", None),
            (7, "notText", None),
            ("", "fieldCount", None),
            ("* * * *", "fieldCount", None),
            ("0 0 1 1 * 0 2027", "fieldCount", None),
            ("@daily", "fieldCount", None),
            ("0 0 L * *", "unsupported", 3),
            ("0 0 15W * *", "unsupported", 3),
            ("0 0 * * 5#3", "unsupported", 5),
            ("0 0 * * L", "unsupported", 5),
            ("0 0 ? * 1", "unsupported", 3),
            ("H * * * *", "unsupported", 1),
            ("0 0 * * mon-wex", "unsupported", 5),
            ("0 0 * jun-xyz *", "invalidValue", 4),
            ("x * * * *", "invalidValue", 1),
            ("٥ * * * *", "invalidValue", 1),
            ("0 0 * jan- *", "invalidValue", 4),
            ("0 0 * * -1", "invalidValue", 5),
            ("60 * * * *", "outOfRange", 1),
            ("60 * * * * *", "outOfRange", 0),
            ("0 24 * * *", "outOfRange", 2),
            ("0 0 0 * *", "outOfRange", 3),
            ("0 0 32 * *", "outOfRange", 3),
            ("0 0 * 0 *", "outOfRange", 4),
            ("0 0 * 13 *", "outOfRange", 4),
            ("0 0 * * 8", "outOfRange", 5),
            ("*/0 * * * *", "invalidStep", 1),
            ("*/x * * * *", "invalidStep", 1),
            ("*/ * * * *", "invalidStep", 1),
            # past Python's 4300-digit limit for int()
            pytest.param("9" * 4301 + " * * * *", "outOfRange", 1, id="overlong-value"),
            pytest.param("*/" + "9" * 4301 + " * * * *", "invalidStep", 1, id="overlong-step"),
            ("0 0 * * 5,", "emptyItem", 5),
            (",5 * * * *", "emptyItem", 1),
        ],
    )
    def test_rejects_what_is_outside_the_dialect(self, expression, code, field):
        with pytest.raises(CronSyntaxError) as raised:
            parse(expression)
        assert raised.value.code == code
        assert raised.value.field == field


class TestCanonicalForm:
    @pytest.mark.parametrize(
        ("expression", "canonical"),
        [
            ("0 7 * * *", "0 7 * * * 0"),
            ("30 * * * * *", "* * * * * 30"),
            ("50-10/15 * * * *", "5,50 * * * * 0"),
            ("0 0 13 * fri", "0 0 13 * 5 0"),
            ("0 0 * * 5-7", "0 0 * * 0,5,6 0"),
            # both day fields restricted, one of them every day: every day
            ("0 0 */5 * 0-6", "0 0 * * * 0"),
            ("0 0 1-31 * 1", "0 0 * * * 0"),
        ],
    )
    def test_explicit_lists_with_the_second_last(self, expression, canonical):
        assert croniter_expression(expression) == canonical


class TestFormatSchedule:
    @pytest.mark.parametrize(
        ("expression", "formatted"),
        [
            ("0 7 * * *", "0 7 * * *"),
            ("30 0 7 * * *", "30 0 7 * * *"),
            ("0,15,30,45 * * * *", "*/15 * * * *"),
            ("10,25,40 * * * *", "10-40/15 * * * *"),
            ("1,2,3,4,10,11 * * * *", "1-4,10,11 * * * *"),
            ("1,2,7 * * * *", "1,2,7 * * * *"),
            ("0 0 13 * 5", "0 0 13 * 5"),
            ("0 0 1-31 * 1", "0 0 * * *"),
            ("0 0 * * 0,2,4,6", "0 0 * * */2"),
        ],
    )
    def test_compact_text_with_the_same_schedule(self, expression, formatted):
        assert format_schedule(parse(expression)) == formatted
        assert croniter_expression(formatted) == croniter_expression(expression)

    @pytest.mark.parametrize("expression", ["0 0 */5 * 0-6", "0 0 1-31 * 1"])
    def test_a_day_field_covering_every_day_makes_every_day_fire(self, expression):
        schedule = parse(expression)
        assert (schedule.days, schedule.weekdays, schedule.day_or) == (None, None, False)
        assert format_schedule(schedule) == "0 0 * * *"
        assert schedule.croniter_expression() == "0 0 * * * 0"

    @pytest.mark.parametrize(
        ("expression", "formatted"),
        [
            ("0 8 * * 0,6", "0 8 * * 0,6"),
            ("0 0 1,31 * *", "0 0 1,31 * *"),
            ("0 0 1 1,12 *", "0 0 1 1,12 *"),
            ("0,30 * * * *", "0,30 * * * *"),
        ],
    )
    def test_two_values_stay_a_list(self, expression, formatted):
        assert format_schedule(parse(expression)) == formatted


class TestNextFire:
    def test_in_the_time_zone_of_now(self):
        now = datetime(2026, 11, 15, 12, 3, tzinfo=ZURICH)
        assert next_fire("0 7 * * *", now) == datetime(2026, 11, 16, 7, 0, tzinfo=ZURICH)

    def test_schedule_problem(self):
        now = datetime(2026, 11, 15, 12, 3, tzinfo=ZURICH)
        assert schedule_problem("0 7 * * *", now) is None
        assert schedule_problem("0 0 31 2 *", now) == "the cron expression has no future match"
        assert schedule_problem("0 0 L * *", now).startswith("invalid cron expression: '0 0 L * *'")

    def test_schedule_problem_leaves_an_unexpected_error_to_the_cron_loop(self, monkeypatch):
        def _boom(*_args):
            raise RuntimeError("boom")

        monkeypatch.setattr(cron_dialect, "next_fire", _boom)
        assert schedule_problem("0 7 * * *", datetime(2026, 11, 15, tzinfo=UTC)) is None


def _enumerate(schedule: CronSchedule, start: datetime, count: int) -> list[datetime]:
    """Fire times after *start* (UTC), found without croniter."""

    def _day_matches(day: datetime) -> bool:
        if schedule.months is not None and day.month not in schedule.months:
            return False
        day_ok = schedule.days is None or day.day in schedule.days
        weekday_ok = schedule.weekdays is None or (day.weekday() + 1) % 7 in schedule.weekdays
        return (day_ok or weekday_ok) if schedule.day_or else (day_ok and weekday_ok)

    found: list[datetime] = []
    day = start.replace(hour=0, minute=0, second=0)
    for _ in range(3 * 366):
        if _day_matches(day):
            for hour in sorted(schedule.hours or range(24)):
                for minute in sorted(schedule.minutes or range(60)):
                    for second in sorted(schedule.seconds or range(60)):
                        moment = day.replace(hour=hour, minute=minute, second=second)
                        if moment > start:
                            found.append(moment)
                            if len(found) == count:
                                return found
        day += timedelta(days=1)
    return found


def _random_expression(rnd: random.Random) -> str:
    def _field(index: int, star: float) -> str:
        _name, low, high = cron_dialect.FIELDS[index]
        high = 7 if index == cron_dialect.WEEKDAY else high
        if rnd.random() < star:
            return "*"
        items = []
        for _ in range(rnd.randint(1, 3)):
            a, b, step = rnd.randint(low, high), rnd.randint(low, high), rnd.choice([2, 3, 5, 7, 10, 15])
            items.append(rnd.choice([str(a), f"{a}-{b}", f"{a}-{b}/{step}", f"*/{step}", f"{a}/{step}"]))
        return ",".join(items)

    stars = (0.5, 0.2, 0.3, 0.5, 0.7, 0.5)
    fields = [_field(index, star) for index, star in enumerate(stars)]
    return " ".join(fields if rnd.random() < 0.3 else fields[1:])


@pytest.mark.parametrize("seed", range(6))
def test_croniter_fires_the_canonical_form_as_the_spec_says(seed):
    from croniter import croniter

    rnd = random.Random(1567 + seed)
    start = datetime(2026, 12, 16, 0, 0, 0, tzinfo=UTC)
    for _ in range(40):
        expression = _random_expression(rnd)
        schedule = parse(expression)
        iterator = croniter(schedule.croniter_expression(), start)
        assert [iterator.get_next(datetime) for _ in range(4)] == _enumerate(schedule, start, 4), expression

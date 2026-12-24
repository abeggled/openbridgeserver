"""Contract tests for croniter — the API surface and the input form OBS relies on.

Since #1567 OBS parses Trigger expressions itself (``obs.logic.cron_dialect``) and
hands croniter only a canonical form: six fields ``minute hour day month weekday
second``, each ``*`` or an ascending list of plain numbers, never a list covering a
whole field. These tests pin how croniter reads exactly that form, and how it
steps across the transitions to and from daylight saving time, which stays with
croniter (decision in #1567). A croniter bump that changes either fails here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

croniter = pytest.importorskip("croniter", reason="croniter not installed")

from croniter import croniter as Croniter

from obs.logic.cron_dialect import croniter_expression

_ZURICH = ZoneInfo("Europe/Zurich")
_CHATHAM = ZoneInfo("Pacific/Chatham")  # UTC+13:45 / +12:45: the repeated span starts at 02:45


def _next(expr: str, start: datetime, count: int = 1) -> list[datetime]:
    """Fire times of the OBS expression *expr*, through its canonical form."""
    it = Croniter(croniter_expression(expr), start)
    return [it.get_next(datetime) for _ in range(count)]


class TestCroniterApi:
    def test_exception_classes_are_exported(self):
        from croniter import CroniterBadCronError, CroniterBadDateError, CroniterError

        assert issubclass(CroniterBadCronError, CroniterError)
        assert issubclass(CroniterBadDateError, CroniterError)

    def test_get_next_returns_an_aware_datetime_after_the_start(self):
        start = datetime(2024, 1, 1, 6, 0, 0, tzinfo=UTC)
        it = Croniter("0 7 * * * 0", start)
        first = it.get_next(datetime)
        assert isinstance(first, datetime)
        assert first == datetime(2024, 1, 1, 7, 0, 0, tzinfo=UTC)
        assert it.get_next(datetime) == datetime(2024, 1, 2, 7, 0, 0, tzinfo=UTC)

    def test_unsatisfiable_schedule_raises_bad_date(self):
        from croniter import CroniterBadDateError

        with pytest.raises(CroniterBadDateError):
            Croniter("0 0 31 2 * 0", datetime(2026, 11, 15, 12, 3, tzinfo=_ZURICH)).get_next(datetime)


class TestCanonicalForm:
    """croniter reads the canonical form as plain lists, the sixth field as the second."""

    START = datetime(2026, 11, 15, 12, 3, 20, tzinfo=_ZURICH)  # a Sunday

    def test_sixth_field_is_the_second(self):
        assert [dt.strftime("%H:%M:%S") for dt in _next("*/20 * * * * *", self.START, 3)] == ["12:03:40", "12:04:00", "12:04:20"]

    def test_five_fields_fire_at_second_zero(self):
        assert [dt.strftime("%H:%M:%S") for dt in _next("*/5 * * * *", self.START, 2)] == ["12:05:00", "12:10:00"]

    def test_list_from_a_wrapping_range(self):
        # 50-10/15 is 50 and 05 in the dialect: croniter only sees "5,50".
        assert croniter_expression("50-10/15 * * * *") == "5,50 * * * * 0"
        assert [dt.minute for dt in _next("50-10/15 * * * *", self.START, 3)] == [5, 50, 5]

    def test_single_value_of_a_step_from_the_field_maximum(self):
        assert [dt.minute for dt in _next("59/15 * * * *", self.START, 2)] == [59, 59]

    def test_day_and_weekday_lists_fire_on_either(self):
        # The 13th or a Friday: 2026-11-20 (Fri), 2026-11-27 (Fri), 2026-12-04 (Fri), 2026-12-11 (Fri), 2026-12-13 (Sun)
        fires = _next("0 0 13 * 5", self.START, 5)
        assert [dt.date().isoformat() for dt in fires] == ["2026-11-20", "2026-11-27", "2026-12-04", "2026-12-11", "2026-12-13"]

    def test_a_restricted_day_with_any_weekday_fires_on_that_day_only(self):
        # 1, 11, 21, 31: November has no 31st.
        assert [dt.day for dt in _next("0 0 */10 * *", self.START, 4)] == [21, 1, 11, 21]

    def test_a_restricted_weekday_with_any_day_fires_on_that_weekday_only(self):
        assert {dt.weekday() for dt in _next("0 0 * * 1-5", self.START, 10)} == {0, 1, 2, 3, 4}

    def test_a_full_weekday_range_next_to_a_day_list_fires_daily(self):
        assert croniter_expression("0 0 */5 * 0-6") == "0 0 * * * 0"


class TestCroniterDstEuropeZurich:
    """The manager evaluates schedules in the local system timezone (#1201)."""

    def test_daily_trigger_keeps_local_wall_clock_across_dst(self):
        start = datetime(2027, 3, 26, 8, 0, tzinfo=_ZURICH)
        fires = _next("0 7 * * *", start, 4)
        assert [dt.hour for dt in fires] == [7, 7, 7, 7]
        assert [dt.utcoffset().total_seconds() / 3600 for dt in fires] == [1, 2, 2, 2]  # 27.03. CET, from 28.03. CEST

    def test_slot_in_the_spring_forward_gap_fires_once_after_the_gap(self):
        start = datetime(2027, 3, 28, 1, 30, tzinfo=_ZURICH)  # 02:00-03:00 does not exist
        first, second = _next("30 2 * * *", start, 2)
        assert (first.date().isoformat(), first.hour, first.minute) == ("2027-03-28", 3, 0)
        assert (second.date().isoformat(), second.hour, second.minute) == ("2027-03-29", 2, 30)

    def test_slot_in_the_repeated_fall_back_hour_fires_in_both_offsets(self):
        start = datetime(2027, 10, 31, 1, 30, tzinfo=_ZURICH)  # 02:00-03:00 occurs twice
        first, second, third = _next("30 2 * * *", start, 3)
        assert [first.hour, second.hour] == [2, 2]
        assert [first.utcoffset().total_seconds(), second.utcoffset().total_seconds()] == [7200, 3600]
        assert third.date().isoformat() == "2027-11-01"

    def test_seconds_schedule_steps_through_the_repeated_hour(self):
        start = datetime(2027, 10, 31, 0, 59, 50, tzinfo=UTC)  # 02:59:50 CEST, just before the change
        first, second = _next("0 0 * * * *", start.astimezone(_ZURICH), 2)
        # Compared as timestamps: PEP 495 never lets an ambiguous time equal one of another zone.
        assert first.timestamp() == datetime(2027, 10, 31, 1, 0, tzinfo=UTC).timestamp()  # 02:00 CET, second pass
        assert second.timestamp() == datetime(2027, 10, 31, 2, 0, tzinfo=UTC).timestamp()  # 03:00 CET


class TestCroniterDstPacificChatham:
    """A repeated span that starts within an hour: in Chatham 02:45-03:44 occurs twice (#1599).

    Decision in #1599: OBS follows the rule above, a slot in the repeated span fires
    in both offsets, also its first slot 02:45. croniter 6.2 and 7 skip the second
    02:45 (but repeat 03:00-03:30), croniter 8 fires it. Strict on purpose: under
    croniter 8 the test passes and so fails as XPASS until the upgrade (#1552)
    removes the marker.
    """

    @pytest.mark.xfail(reason="croniter < 8 skips the second 02:45 in Chatham; remove with #1552", strict=True)
    def test_first_slot_of_the_repeated_span_fires_in_both_offsets(self):
        start = datetime(2026, 4, 5, 2, 20, tzinfo=_CHATHAM)
        fires = [dt.isoformat() for dt in _next("*/15 2 * * *", start, 4)]
        assert fires == [
            "2026-04-05T02:30:00+13:45",
            "2026-04-05T02:45:00+13:45",
            "2026-04-05T02:45:00+12:45",
            "2026-04-06T02:00:00+12:45",
        ]

    def test_later_slots_of_the_repeated_span_fire_in_both_offsets(self):
        start = datetime(2026, 4, 5, 2, 50, tzinfo=_CHATHAM)
        fires = [dt.isoformat() for dt in _next("*/15 3 * * *", start, 6)]
        assert fires == [
            "2026-04-05T03:00:00+13:45",
            "2026-04-05T03:15:00+13:45",
            "2026-04-05T03:30:00+13:45",
            "2026-04-05T03:00:00+12:45",
            "2026-04-05T03:15:00+12:45",
            "2026-04-05T03:30:00+12:45",
        ]

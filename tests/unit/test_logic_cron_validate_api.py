"""POST /api/v1/logic/cron/validate (#1567): the editor's check of a Trigger expression."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from obs.api.v1.logic import validate_cron
from obs.logic.models import CronValidateIn


async def _validate(expression, zone="Pacific/Kiritimati"):
    manager = MagicMock()
    manager._cron_timezone.return_value = ZoneInfo(zone)
    with patch("obs.logic.manager.get_logic_manager", return_value=manager):
        return await validate_cron(CronValidateIn(expression=expression), _user="u")


@pytest.mark.asyncio
async def test_valid_expression_lists_the_next_five_runs_in_the_system_zone():
    result = await _validate("30 0 7 * * *")
    assert result.valid is True
    assert result.error is None
    runs = [datetime.fromisoformat(run) for run in result.next_runs]
    assert len(runs) == 5
    assert {run.strftime("%H:%M:%S%z") for run in runs} == {"07:00:30+1400"}


@pytest.mark.asyncio
async def test_invalid_expression_names_code_field_and_token():
    result = await _validate("0 0 32 * *")
    assert result.valid is False
    assert result.next_runs == []
    assert (result.error.code, result.error.field, result.error.token) == ("outOfRange", "day", "32")


@pytest.mark.asyncio
@pytest.mark.parametrize(("prefix", "code"), [("", "outOfRange"), ("*/", "invalidStep")])
async def test_an_overlong_number_is_a_syntax_error(prefix, code):
    result = await _validate(prefix + "9" * 4301 + " * * * *")
    assert result.valid is False
    assert (result.error.code, result.error.field) == (code, "minute")


@pytest.mark.asyncio
async def test_invalid_expression_without_a_field():
    result = await _validate("* * * *")
    assert (result.error.code, result.error.field) == ("fieldCount", None)


@pytest.mark.asyncio
async def test_expression_without_future_match():
    result = await _validate("0 0 31 2 *")
    assert result.valid is False
    assert result.error.code == "noFutureMatch"


@pytest.mark.asyncio
async def test_falls_back_to_zurich_without_a_logic_manager():
    with patch("obs.logic.manager.get_logic_manager", side_effect=RuntimeError("not initialised")):
        result = await validate_cron(CronValidateIn(expression="0 7 * * *"), _user="u")
    assert {run[-6:] for run in result.next_runs} <= {"+01:00", "+02:00"}

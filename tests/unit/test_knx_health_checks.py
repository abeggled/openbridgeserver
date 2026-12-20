"""The monitoring methods (#1474, KNX-HEALTH-02/03)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from xknx.exceptions import ManagementConnectionError
from xknx.telegram.apci import DeviceDescriptorRead

from obs.knx_health.checks import GroupReadWaiter, ga_passive_outcome, ga_read_outcome, pa_check
from obs.knx_health.models import MonitoringMethod, OutcomeKind

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


class FakeChannel:
    def __init__(self, batches: list[list[str]]) -> None:
        self.batches = batches
        self.sent: list = []
        self.timeouts: list[float] = []

    async def send(self, payload) -> None:
        self.sent.append(payload)

    async def receive(self, expected, timeout):
        self.timeouts.append(timeout)
        batch = self.batches.pop(0) if self.batches else []
        for source in batch:
            yield SimpleNamespace(source_address=source)


class FakeManagement:
    def __init__(self, channel: FakeChannel | None = None, error: Exception | None = None) -> None:
        self.channel = channel
        self.error = error
        self.addresses: list[str] = []

    @asynccontextmanager
    async def connectionless(self, address):
        self.addresses.append(str(address))
        if self.error is not None:
            raise self.error
        yield self.channel


class Clock:
    def __init__(self) -> None:
        self.value = 100.0

    def __call__(self) -> float:
        self.value += 0.0125
        return self.value


async def test_pa_check_single_response():
    channel = FakeChannel([["1.1.5"], []])
    management = FakeManagement(channel)
    outcome = await pa_check(SimpleNamespace(management=management), "1.1.5", 3.0, loop_time=Clock())
    assert outcome.kind is OutcomeKind.SUCCESS and outcome.code == "ok"
    assert outcome.method is MonitoringMethod.PA_CHECK
    assert outcome.response_ms == 12.5
    assert [r.individual_address for r in outcome.responders] == ["1.1.5"]
    assert management.addresses == ["1.1.5"]
    assert isinstance(channel.sent[0], DeviceDescriptorRead)
    assert channel.timeouts == [3.0, 0.5]


async def test_pa_check_detects_more_than_one_device_on_the_address():
    channel = FakeChannel([["1.1.5"], ["1.1.5"]])
    outcome = await pa_check(SimpleNamespace(management=FakeManagement(channel)), "1.1.5", 3.0, loop_time=Clock())
    assert outcome.kind is OutcomeKind.SUCCESS and outcome.code == "addressConflict"
    assert outcome.params == {"responses": 2}


async def test_pa_check_without_response_is_a_failure():
    channel = FakeChannel([[]])
    outcome = await pa_check(SimpleNamespace(management=FakeManagement(channel)), "1.1.5", 2.0)
    assert outcome.kind is OutcomeKind.FAILURE and outcome.code == "noResponse"
    assert outcome.params == {"timeout_s": 2.0}
    # No settle window without a first response.
    assert channel.timeouts == [2.0]


async def test_pa_check_rejects_an_invalid_address():
    outcome = await pa_check(SimpleNamespace(management=FakeManagement()), "not-a-pa", 2.0)
    assert outcome.kind is OutcomeKind.UNSUPPORTED and outcome.code == "invalidAddress"


@pytest.mark.parametrize(
    "error,code",
    [
        (ManagementConnectionError("Connectionless communication with 1.1.5 already exists."), "busy"),
        (ManagementConnectionError("Error while sending Telegram"), "sendFailed"),
    ],
)
async def test_pa_check_management_errors_are_blocked_not_failed(error, code):
    outcome = await pa_check(SimpleNamespace(management=FakeManagement(error=error)), "1.1.5", 2.0)
    assert outcome.kind is OutcomeKind.BLOCKED and outcome.code == code


def test_group_read_success_only_for_the_expected_device():
    waiter = GroupReadWaiter("1/2/3", "1.1.5", 10.0)
    waiter.offer("1.1.9", 10.1)
    assert not waiter.expected_seen.is_set()
    waiter.offer("1.1.9", 10.15)  # duplicate responder ignored
    waiter.offer("1.1.5", 10.2)
    assert waiter.expected_seen.is_set()
    outcome = ga_read_outcome(waiter, 3.0)
    assert outcome.kind is OutcomeKind.SUCCESS and outcome.response_ms == 200.0
    assert [r.individual_address for r in outcome.responders] == ["1.1.9", "1.1.5"]


def test_group_read_without_expectation_takes_the_first_answer():
    waiter = GroupReadWaiter("1/2/3", None, 10.0)
    waiter.offer("1.1.9", 10.1)
    assert waiter.expected_seen.is_set()
    outcome = ga_read_outcome(waiter, 3.0)
    assert outcome.kind is OutcomeKind.SUCCESS and outcome.response_ms == 100.0


def test_group_read_answered_by_another_device_is_no_success():
    waiter = GroupReadWaiter("1/2/3", "1.1.5", 10.0)
    waiter.offer("1.1.9", 10.1)
    outcome = ga_read_outcome(waiter, 3.0)
    assert outcome.kind is OutcomeKind.FAILURE and outcome.code == "unexpectedResponder"
    assert outcome.params["responders"] == "1.1.9"


def test_group_read_without_response():
    outcome = ga_read_outcome(GroupReadWaiter("1/2/3", "1.1.5", 10.0), 3.0)
    assert outcome.kind is OutcomeKind.FAILURE and outcome.code == "noResponse"


def test_group_read_on_a_data_secure_address_is_blocked():
    waiter = GroupReadWaiter("1/2/3", "1.1.5", 10.0)
    waiter.secure_seen = True
    outcome = ga_read_outcome(waiter, 3.0)
    assert outcome.kind is OutcomeKind.BLOCKED and outcome.code == "dataSecure"


def test_passive_watch():
    seen = ga_passive_outcome(NOW - timedelta(seconds=100), 600, NOW, "1/2/3")
    assert seen.kind is OutcomeKind.SUCCESS and seen.params == {"group_address": "1/2/3", "window_s": 600}
    assert ga_passive_outcome(NOW - timedelta(seconds=601), 600, NOW, "1/2/3").code == "notSeenInWindow"
    assert ga_passive_outcome(None, 600, NOW, "1/2/3").kind is OutcomeKind.FAILURE

"""The three monitoring methods (#1474, KNX-HEALTH-02/03).

* ``pa_check`` — connectionless ``A_DeviceDescriptor_Read`` to the physical
  address (the DMP_Connect_RCl pattern, KNX 03.05.02 §3.2.2), through
  ``xknx.management.connectionless()``. No transport connection is opened, so
  the device's management state is not touched. Every descriptor response
  within the collection window is kept: more than one means more than one
  device answers to that address.
* ``ga_read`` — a ``GroupValueRead`` to a readable group address; the check
  succeeds only if the *expected* device answers. A response from another
  device is recorded and is no success.
* ``ga_passive`` — no telegram at all: did the expected device send to the
  group address within the window?

Derived from the xknx 4.1 source; behaviour across couplers, with routing and
with Secure devices is not lab-verified yet (see docs/architecture/knx-health.md).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import aclosing
from datetime import datetime
from typing import Any

from obs.knx_health.models import CheckOutcome, MonitoringMethod, OutcomeKind, Responder

logger = logging.getLogger(__name__)

# After the first descriptor response, further responses are collected for this long.
PA_CONFLICT_SETTLE_S = 0.5


async def pa_check(xknx: Any, individual_address: str, timeout_s: float, *, loop_time: Any = None) -> CheckOutcome:
    """Connectionless DeviceDescriptorRead to ``individual_address``."""
    from xknx.exceptions import CouldNotParseAddress, ManagementConnectionError
    from xknx.telegram import IndividualAddress
    from xknx.telegram.apci import DeviceDescriptorRead, DeviceDescriptorResponse

    clock = loop_time or asyncio.get_running_loop().time
    method = MonitoringMethod.PA_CHECK
    try:
        address = IndividualAddress(individual_address)
    except CouldNotParseAddress:
        return CheckOutcome(kind=OutcomeKind.UNSUPPORTED, method=method, code="invalidAddress")
    responders: list[Responder] = []
    try:
        async with xknx.management.connectionless(address) as channel:
            started = clock()
            await channel.send(DeviceDescriptorRead(descriptor=0))
            async with aclosing(channel.receive(DeviceDescriptorResponse, timeout=timeout_s)) as telegrams:
                async for telegram in telegrams:
                    responders.append(_responder(telegram, started, clock))
                    break
            if responders:
                # More than one device may answer to the same address: collect what follows shortly.
                async with aclosing(channel.receive(DeviceDescriptorResponse, timeout=PA_CONFLICT_SETTLE_S)) as telegrams:
                    async for telegram in telegrams:
                        responders.append(_responder(telegram, started, clock))
    except ManagementConnectionError as exc:
        message = str(exc)
        if "already exists" in message:
            return CheckOutcome(kind=OutcomeKind.BLOCKED, method=method, code="busy")
        return CheckOutcome(kind=OutcomeKind.BLOCKED, method=method, code="sendFailed", params={"error": message})
    if not responders:
        return CheckOutcome(kind=OutcomeKind.FAILURE, method=method, code="noResponse", params={"timeout_s": timeout_s})
    if len(responders) > 1:
        return CheckOutcome(
            kind=OutcomeKind.SUCCESS,
            method=method,
            code="addressConflict",
            response_ms=responders[0].response_ms,
            responders=responders,
            params={"responses": len(responders)},
        )
    return CheckOutcome(kind=OutcomeKind.SUCCESS, method=method, code="ok", response_ms=responders[0].response_ms, responders=responders)


def discount_repeated_responses(outcome: CheckOutcome, original_responses: int) -> CheckOutcome:
    """An address conflict needs more than one response that is no repetition.

    xknx hands a repeated frame (cEMI repeat flag) on like any other, so a single
    device whose response was repeated on the line gives two telegrams.
    ``original_responses`` counts the responses whose repeat flag says they are
    no repetition, as the cEMI observer saw them.
    """
    if outcome.code != "addressConflict" or original_responses > 1:
        return outcome
    return CheckOutcome(
        kind=OutcomeKind.SUCCESS, method=outcome.method, code="ok", response_ms=outcome.response_ms, responders=outcome.responders[:1]
    )


def _responder(telegram: Any, started: float, clock: Any) -> Responder:
    return Responder(individual_address=str(telegram.source_address), response_ms=round((clock() - started) * 1000, 1))


class GroupReadWaiter:
    """Collects ``GroupValueResponse`` sources for one diagnostic group read."""

    def __init__(self, group_address: str, expected_source: str | None, started: float) -> None:
        self.group_address = group_address
        self.expected_source = expected_source
        self.started = started
        self.responders: list[Responder] = []
        self.expected_seen = asyncio.Event()
        # Set once the read is on the bus; ``send_error`` when it never got there.
        self.sent = asyncio.Event()
        self.send_error: str | None = None
        # Set when an encrypted (Data Secure) frame on the address arrived: its service is unreadable here.
        self.secure_seen = False

    def offer(self, source: str, now: float) -> None:
        if any(responder.individual_address == source for responder in self.responders):
            return
        self.responders.append(Responder(individual_address=source, response_ms=round((now - self.started) * 1000, 1)))
        # Without an expectation the first answer of any device settles the check.
        if self.expected_source is None or source == self.expected_source:
            self.expected_seen.set()


def ga_read_outcome(waiter: GroupReadWaiter, timeout_s: float) -> CheckOutcome:
    method = MonitoringMethod.GA_READ
    expected = next(
        (r for r in waiter.responders if waiter.expected_source is None or r.individual_address == waiter.expected_source),
        None,
    )
    params = {"group_address": waiter.group_address}
    if waiter.send_error is not None:
        return CheckOutcome(kind=OutcomeKind.BLOCKED, method=method, code="sendFailed", params={**params, "error": waiter.send_error})
    if expected is not None:
        return CheckOutcome(
            kind=OutcomeKind.SUCCESS, method=method, code="ok", response_ms=expected.response_ms, responders=waiter.responders, params=params
        )
    if waiter.responders:
        return CheckOutcome(
            kind=OutcomeKind.FAILURE,
            method=method,
            code="unexpectedResponder",
            responders=waiter.responders,
            params={**params, "responders": ", ".join(r.individual_address for r in waiter.responders)},
        )
    if waiter.secure_seen:
        # Data Secure: the response may have been among the encrypted frames — no reliable verdict.
        return CheckOutcome(kind=OutcomeKind.BLOCKED, method=method, code="dataSecure", params=params)
    return CheckOutcome(kind=OutcomeKind.FAILURE, method=method, code="noResponse", params={**params, "timeout_s": timeout_s})


def ga_passive_outcome(last_seen: datetime | None, window_s: int, now: datetime, group_address: str) -> CheckOutcome:
    method = MonitoringMethod.GA_PASSIVE
    params = {"group_address": group_address, "window_s": window_s}
    if last_seen is not None and (now - last_seen).total_seconds() <= window_s:
        return CheckOutcome(kind=OutcomeKind.SUCCESS, method=method, code="ok", params=params)
    return CheckOutcome(kind=OutcomeKind.FAILURE, method=method, code="notSeenInWindow", params=params)

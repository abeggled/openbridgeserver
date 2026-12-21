"""Concrete origin of KNX value events for the Monitor (#1472)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from xknx.dpt import DPTArray
from xknx.telegram import Telegram
from xknx.telegram.address import GroupAddress, IndividualAddress
from xknx.telegram.apci import GroupValueRead, GroupValueResponse, GroupValueWrite
from xknx.telegram.telegram import TelegramDirection

from obs.adapters.knx.adapter import KnxAdapter
from obs.adapters.knx.dpt_registry import DPTRegistry
from obs.adapters.knx.individual_address import try_normalize_pa
from obs.core.event_bus import ORIGIN_KNX_INDIVIDUAL_ADDRESS, ORIGIN_LOCAL, EventOrigin
from tests.adapters.conftest import make_binding


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1.1.42", "1.1.42"),
        (" 01.01.042 ", "1.1.42"),
        ("15.15.255", "15.15.255"),
        ("0.0.0", "0.0.0"),
        (IndividualAddress("2.3.10"), "2.3.10"),
        (None, None),
        ("", None),
        ("1.1", None),
        ("1.1.1.1", None),
        ("16.0.0", None),
        ("0.16.0", None),
        ("0.0.256", None),
        ("a.b.c", None),
        ("1.-1.2", None),
        ("١.1.1", None),
        ("1/2/3", None),
        # Leading zeros do not count against a part's length (#1472) ...
        ("0000000000000001.000.0000000255", "1.0.255"),
        ("00.00.000", "0.0.0"),
        # ... but an over-long part is rejected by its length, before int()
        # would raise past Python's 4300-digit limit.
        ("9" * 4301 + ".1.2", None),
        ("100.1.2", None),
        ("1.1.1000", None),
    ],
)
def test_try_normalize_pa(value, expected):
    assert try_normalize_pa(value) == expected


def _adapter(mock_bus, *, own_address: str | None = None, direction: str = "SOURCE") -> KnxAdapter:
    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    if own_address is not None:
        adapter._xknx = SimpleNamespace(current_address=IndividualAddress(own_address))
    dpt = DPTRegistry.get("DPT9.001")
    adapter._ga_source_map["1/2/3"] = [(make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction=direction), dpt)]
    return adapter


def _telegram(payload_cls=GroupValueWrite, *, source: str = "1.1.42", direction=TelegramDirection.INCOMING) -> Telegram:
    raw = DPTRegistry.get("DPT9.001").encoder(21.5)
    return Telegram(
        destination_address=GroupAddress("1/2/3"),
        source_address=IndividualAddress(source),
        direction=direction,
        payload=payload_cls(DPTArray(list(raw))),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("payload_cls", [GroupValueWrite, GroupValueResponse])
async def test_incoming_value_telegram_carries_sender_pa(mock_bus, payload_cls):
    adapter = _adapter(mock_bus, own_address="1.1.255")

    await adapter._on_telegram(_telegram(payload_cls, source="1.1.42"))

    event = mock_bus.publish.call_args.args[0]
    assert event.origin == EventOrigin(kind=ORIGIN_KNX_INDIVIDUAL_ADDRESS, address="1.1.42")
    assert event.origin.label is None


@pytest.mark.asyncio
async def test_incoming_telegram_without_running_xknx_keeps_sender_pa(mock_bus):
    """Before the connection is up there is no own PA to compare with."""
    adapter = _adapter(mock_bus)

    await adapter._on_telegram(_telegram(source="3.4.5"))

    assert mock_bus.publish.call_args.args[0].origin.address == "3.4.5"


@pytest.mark.asyncio
async def test_incoming_telegram_from_own_pa_is_local(mock_bus):
    """OBS's own PA must never show up as an external sender."""
    adapter = _adapter(mock_bus, own_address="1.1.255")

    await adapter._on_telegram(_telegram(source="1.1.255"))

    assert mock_bus.publish.call_args.args[0].origin == EventOrigin(kind=ORIGIN_LOCAL)


@pytest.mark.asyncio
async def test_outgoing_telegram_is_local_not_the_local_pa(mock_bus):
    adapter = _adapter(mock_bus, own_address="1.1.255")

    await adapter._on_telegram(_telegram(source="1.1.255", direction=TelegramDirection.OUTGOING))

    event = mock_bus.publish.call_args.args[0]
    assert event.origin == EventOrigin(kind=ORIGIN_LOCAL)
    assert event.origin.address is None


@pytest.mark.asyncio
async def test_outbound_confirmation_is_local(mock_bus):
    """An outbound confirmation of OBS's own write is attributed to OBS itself."""
    adapter = _adapter(mock_bus, own_address="1.1.255", direction="BOTH")
    binding, _dpt = adapter._ga_source_map["1/2/3"][0]
    telegram = _telegram(source="1.1.255", direction=TelegramDirection.OUTGOING)
    raw = bytes(telegram.payload.value.value)
    recent_write = adapter._remember_outbound_write(binding, "1/2/3", raw, 21.5, written_at=adapter._monotonic())
    adapter._outgoing_confirmation_owners[id(telegram)] = (str(binding.id), recent_write[0], telegram, recent_write)

    await adapter._on_telegram(telegram)

    event = mock_bus.publish.call_args.args[0]
    assert event.suppress_write_propagation is True
    assert event.origin == EventOrigin(kind=ORIGIN_LOCAL)


@pytest.mark.asyncio
async def test_incoming_telegram_without_valid_pa_has_no_origin(mock_bus):
    """Without a usable sender address the event falls back to the adapter type."""
    adapter = _adapter(mock_bus, own_address="1.1.255")
    telegram = _telegram()
    stub = SimpleNamespace(
        destination_address=telegram.destination_address,
        direction=telegram.direction,
        payload=telegram.payload,
        source_address="not-a-pa",
    )

    await adapter._on_telegram(stub)

    assert mock_bus.publish.call_args.args[0].origin is None


@pytest.mark.asyncio
async def test_group_value_read_still_produces_no_value_event(mock_bus):
    adapter = _adapter(mock_bus, own_address="1.1.255")
    telegram = Telegram(
        destination_address=GroupAddress("1/2/3"),
        source_address=IndividualAddress("1.1.42"),
        payload=GroupValueRead(),
    )

    await adapter._on_telegram(telegram)

    mock_bus.publish.assert_not_called()

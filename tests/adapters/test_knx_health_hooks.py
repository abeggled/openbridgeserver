"""KNX adapter ↔ health diagnostics hooks (#1474)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from xknx.core.connection_state import XknxConnectionState
from xknx.dpt import DPTArray
from xknx.telegram import Telegram
from xknx.telegram.address import GroupAddress
from xknx.telegram.apci import GroupValueResponse, GroupValueWrite
from xknx.telegram.telegram import TelegramDirection

from obs.adapters.knx import adapter as adapter_mod
from obs.adapters.knx.adapter import KnxAdapter
from obs.adapters.knx.dpt_registry import DPTRegistry
from tests.adapters.conftest import make_binding


class RecordingService:
    def __init__(self, *, window: bool = False) -> None:
        self.calls: list[tuple] = []
        self.window = window
        self.diag = MagicMock()
        self.diag.is_diagnostic_response = MagicMock(side_effect=lambda telegram, ga: self.window)

    def attach(self, adapter, xknx, connection_type):
        self.calls.append(("attach", xknx, connection_type, xknx.start.called))
        return self.diag

    def on_connection_state(self, instance_id, connected):
        self.calls.append(("state", instance_id, connected))

    def detach(self, instance_id):
        self.calls.append(("detach", instance_id))


def _mock_xknx(*, start_error: Exception | None = None):
    mock = MagicMock()
    mock.start = AsyncMock(side_effect=start_error)
    mock.stop = AsyncMock()
    mock.telegrams = MagicMock()
    mock.telegrams.put = AsyncMock()
    mock.devices = MagicMock()
    mock.devices.__iter__ = MagicMock(return_value=iter([]))
    return mock


@pytest.fixture
def service(monkeypatch):
    svc = RecordingService()
    monkeypatch.setattr(adapter_mod, "try_get_knx_health", lambda: svc)
    return svc


async def test_connect_attaches_before_start_and_reports_the_connection(mock_bus, service):
    adapter = KnxAdapter(event_bus=mock_bus, config={"connection_type": "routing", "individual_address": "1.1.1"})
    xknx = _mock_xknx()
    with patch("xknx.XKNX", return_value=xknx):
        await adapter._do_connect()
    instance_id = str(adapter._instance_id)
    assert service.calls[0] == ("attach", xknx, "routing", False)
    assert ("state", instance_id, True) in service.calls
    assert adapter._health_diag is service.diag

    await adapter.disconnect()
    assert ("detach", instance_id) in service.calls
    assert adapter._health_diag is None


async def test_failed_connect_reports_disconnected(mock_bus, service):
    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    with patch("xknx.XKNX", return_value=_mock_xknx(start_error=ConnectionRefusedError("refused"))):
        await adapter._do_connect()
    assert service.calls[-1] == ("state", str(adapter._instance_id), False)


async def test_xknx_connection_state_is_forwarded(mock_bus, service):
    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    adapter._on_xknx_connection_state(XknxConnectionState.DISCONNECTED)
    adapter._on_xknx_connection_state(XknxConnectionState.CONNECTED)
    adapter._on_xknx_connection_state(XknxConnectionState.CONNECTING)
    states = [call for call in service.calls if call[0] == "state"]
    assert states == [("state", str(adapter._instance_id), False), ("state", str(adapter._instance_id), True)]


async def test_hooks_without_the_service(mock_bus, monkeypatch):
    monkeypatch.setattr(adapter_mod, "try_get_knx_health", lambda: None)
    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    adapter._attach_health("tunneling")
    adapter._report_health_connection(True)
    adapter._detach_health()
    assert adapter._health_diag is None
    assert adapter._is_diagnostic_response(Telegram(destination_address=GroupAddress("1/2/3")), "1/2/3") is False


def _adapter_with_binding(mock_bus, service, *, window: bool):
    service.window = window
    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    adapter._health_diag = service.diag
    dpt = DPTRegistry.get("DPT9.001")
    binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="BOTH")
    adapter._ga_source_map["1/2/3"] = [(binding, dpt)]
    return adapter, dpt


@pytest.mark.parametrize("window", [True, False])
async def test_response_to_a_diagnostic_read_triggers_no_logic(mock_bus, service, window):
    adapter, dpt = _adapter_with_binding(mock_bus, service, window=window)
    telegram = Telegram(
        destination_address=GroupAddress("1/2/3"),
        payload=GroupValueResponse(DPTArray(list(dpt.encoder(21.5)))),
        direction=TelegramDirection.INCOMING,
    )
    await adapter._on_telegram(telegram)
    event = mock_bus.publish.call_args[0][0]
    assert abs(event.value - 21.5) < 0.1
    assert event.suppress_write_propagation is window
    assert event.suppress_action_triggers is window


async def test_a_write_during_a_diagnostic_read_is_normal(mock_bus, service):
    adapter, dpt = _adapter_with_binding(mock_bus, service, window=True)
    telegram = Telegram(
        destination_address=GroupAddress("1/2/3"),
        payload=GroupValueWrite(DPTArray(list(dpt.encoder(21.5)))),
        direction=TelegramDirection.INCOMING,
    )
    await adapter._on_telegram(telegram)
    event = mock_bus.publish.call_args[0][0]
    assert event.suppress_write_propagation is False and event.suppress_action_triggers is False


async def test_outgoing_responses_are_not_classified(mock_bus, service):
    adapter, dpt = _adapter_with_binding(mock_bus, service, window=True)
    telegram = Telegram(
        destination_address=GroupAddress("1/2/3"),
        payload=GroupValueResponse(DPTArray(list(dpt.encoder(21.5)))),
        direction=TelegramDirection.OUTGOING,
    )
    await adapter._on_telegram(telegram)
    service.diag.is_diagnostic_response.assert_not_called()


async def test_a_regular_read_is_queued_and_reported(mock_bus):
    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    adapter._xknx = _mock_xknx()
    await adapter._send_group_value_read("1/2/3")  # without diagnostics nothing to coordinate
    adapter._health_diag = MagicMock()
    adapter._health_diag.regular_read_delay.return_value = 0.0
    await adapter._send_group_value_read("1/2/3")
    telegram = adapter._xknx.telegrams.put.await_args.args[0]
    adapter._health_diag.regular_read_queued.assert_called_once_with(telegram, "1/2/3")
    assert adapter._xknx.telegrams.put.await_count == 2


async def test_a_read_during_a_check_waits_for_it(mock_bus, monkeypatch):
    monkeypatch.setattr(adapter_mod, "_DEFERRED_READ_RETRY_S", 0.001)
    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    adapter._xknx = _mock_xknx()
    monkeypatch.setattr(adapter, "_bus_connected", lambda: True)
    delays = [5.0, 5.0, 0.0, 0.0]
    adapter._health_diag = MagicMock()
    adapter._health_diag.regular_read_delay.side_effect = lambda ga: delays.pop(0)
    await adapter._send_group_value_read("1/2/3")
    await adapter._send_group_value_read("1/2/3")  # a second request joins the held-back read
    assert adapter._xknx.telegrams.put.await_count == 0 and list(adapter._deferred_reads) == ["1/2/3"]
    await adapter._deferred_reads["1/2/3"]
    assert adapter._xknx.telegrams.put.await_count == 1 and adapter._deferred_reads == {}


@pytest.mark.parametrize("situation", ["disconnected", "detached", "queue_fails"])
async def test_a_held_back_read_after_the_check(mock_bus, monkeypatch, situation):
    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    adapter._xknx = _mock_xknx()
    monkeypatch.setattr(adapter, "_bus_connected", lambda: situation != "disconnected")
    adapter._health_diag = MagicMock()
    adapter._health_diag.regular_read_delay.return_value = 0.0
    if situation == "detached":
        adapter._health_diag = None  # the instance went away: no check to wait for, the read goes out
    if situation == "queue_fails":
        adapter._xknx.telegrams.put.side_effect = RuntimeError("queue closed")
    await adapter._deferred_group_value_read("1/2/3")
    assert adapter._xknx.telegrams.put.await_count == (0 if situation == "disconnected" else 1)


async def test_a_held_back_read_without_xknx_is_dropped(mock_bus):
    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    await adapter._deferred_group_value_read("1/2/3")
    assert adapter._deferred_reads == {}


async def test_disconnect_cancels_held_back_reads(mock_bus):
    import asyncio

    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    adapter._xknx = _mock_xknx()
    adapter._health_diag = MagicMock()
    adapter._health_diag.regular_read_delay.return_value = 60.0
    await adapter._send_group_value_read("1/2/3")
    task = adapter._deferred_reads["1/2/3"]
    await asyncio.sleep(0)
    await adapter.disconnect()
    assert task.cancelled() and adapter._deferred_reads == {}
    adapter._xknx = None

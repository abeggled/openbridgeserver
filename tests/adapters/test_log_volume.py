"""A value change writes no log line at the default level INFO (#1555).

At INFO, OBS logged every value change several times: WriteRouter, KNX telegram and
sniffer, MQTT message. On a normal installation that came to several lines per second
and filled the 8 GB rootfs of the LXC template within weeks. These messages are DEBUG
now; INFO is left to state changes (connect, start, configuration).
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from xknx.dpt import DPTArray
from xknx.telegram import Telegram
from xknx.telegram.address import GroupAddress
from xknx.telegram.apci import GroupValueWrite
from xknx.telegram.telegram import TelegramDirection

from obs.adapters.knx.adapter import KnxAdapter, _build_sniffer
from obs.adapters.knx.dpt_registry import DPTRegistry
from obs.adapters.mqtt.adapter import MqttAdapter
from obs.core.event_bus import DataValueEvent
from obs.core.write_router import WriteRouter
from tests.adapters.conftest import make_binding


def _info_records(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.INFO]


@pytest.mark.asyncio
async def test_knx_telegram_logs_nothing_at_info(mock_bus, caplog):
    adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
    dpt = DPTRegistry.get("DPT9.001")
    binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
    adapter._ga_source_map["1/2/3"] = [(binding, dpt)]
    telegram = Telegram(destination_address=GroupAddress("1/2/3"), payload=GroupValueWrite(DPTArray(list(dpt.encoder(21.5)))))

    with caplog.at_level(logging.INFO):
        await adapter._on_telegram(telegram)

    mock_bus.publish.assert_awaited_once()
    assert _info_records(caplog) == []


@pytest.mark.asyncio
async def test_knx_sniffer_logs_nothing_at_info(caplog):
    adapter = MagicMock()
    adapter._on_telegram = AsyncMock()
    sniffer = _build_sniffer(MagicMock(), {"1/2/3": []}, adapter)
    telegram = Telegram(destination_address=GroupAddress("1/2/3"), direction=TelegramDirection.INCOMING, payload=GroupValueWrite(DPTArray([0])))

    with caplog.at_level(logging.INFO):
        assert sniffer.process(telegram) is True
        await asyncio.sleep(0)

    adapter._on_telegram.assert_awaited_once_with(telegram)
    assert _info_records(caplog) == []


@pytest.mark.asyncio
async def test_mqtt_message_logs_nothing_at_info(mock_bus, caplog):
    adapter = MqttAdapter(event_bus=mock_bus, config={"host": "localhost", "port": 1883})
    adapter._topic_map["test/status"] = [make_binding({"topic": "test/status"})]

    with caplog.at_level(logging.INFO):
        await adapter._on_message("test/status", b"21.5")

    mock_bus.publish.assert_awaited_once()
    assert _info_records(caplog) == []


@pytest.mark.asyncio
async def test_write_router_value_event_logs_nothing_at_info(caplog):
    binding = make_binding({"topic": "x"})
    registry = SimpleNamespace(
        get=lambda _dp_id: SimpleNamespace(data_type="FLOAT", name="Temperatur"),
        report_type_mismatch=AsyncMock(),
        clear_diagnostic=AsyncMock(),
    )
    router = WriteRouter(db=None, registry=registry)
    router._write_to_dest_bindings = AsyncMock()
    event = DataValueEvent(datapoint_id=binding.datapoint_id, value=21.5, quality="good", source_adapter="KNX", binding_id=binding.id)

    with caplog.at_level(logging.INFO):
        await router.handle_value_event(event)

    router._write_to_dest_bindings.assert_awaited_once()
    assert _info_records(caplog) == []

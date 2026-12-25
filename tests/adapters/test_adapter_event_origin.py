"""Concrete event origin of the polling adapters (#1472).

KNX has its own file (``test_knx_event_origin.py``); MQTT, ioBroker, Home
Assistant and Webhook assert the origin next to their existing event tests.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from obs.adapters.onewire.adapter import OneWireAdapter
from obs.adapters.snmp.adapter import SnmpAdapter
from obs.core.event_bus import ORIGIN_MODBUS_UNIT, ORIGIN_ONEWIRE_SENSOR, ORIGIN_SNMP_OID, EventOrigin, endpoint_address
from tests.adapters.conftest import make_binding
from tests.adapters.test_modbus_adapters import _HOLDING_CFG, _make_client, _make_rtu, _make_tcp, _ok_response


async def _run_briefly(coro, delay: float = 0.1) -> None:
    task = asyncio.create_task(coro)
    await asyncio.sleep(delay)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def _origins(bus) -> set[tuple[str, EventOrigin]]:
    return {(c.args[0].quality, c.args[0].origin) for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")}


def test_endpoint_address_joins_endpoint_and_item():
    assert endpoint_address("10.0.0.5:502", 3) == "10.0.0.5:502#3"


@pytest.mark.asyncio
async def test_modbus_tcp_origin_is_host_port_and_unit():
    adapter, bus = _make_tcp()
    adapter._adp_cfg = adapter._adp_cfg.model_copy(update={"host": "10.0.0.5", "port": 1502})
    adapter._client = _make_client(response=_ok_response([10]))
    good = make_binding({**_HOLDING_CFG, "unit_id": 7})
    await _run_briefly(adapter._poll_loop(good, apply_jitter=False))

    adapter._client.read_holding_registers = AsyncMock(side_effect=OSError("read error"))
    await _run_briefly(adapter._poll_loop(good, apply_jitter=False))

    origin = EventOrigin(kind=ORIGIN_MODBUS_UNIT, address="10.0.0.5:1502#7")
    assert _origins(bus) == {("good", origin), ("bad", origin)}


@pytest.mark.asyncio
async def test_modbus_rtu_origin_is_interface_and_unit():
    adapter, bus = _make_rtu()
    adapter._client = _make_client(response=_ok_response([10]))
    binding = make_binding({**_HOLDING_CFG, "unit_id": 3})
    await _run_briefly(adapter._poll_loop(binding))

    adapter._client.read_holding_registers = AsyncMock(side_effect=OSError("read error"))
    await _run_briefly(adapter._poll_loop(binding))

    origin = EventOrigin(kind=ORIGIN_MODBUS_UNIT, address="/dev/ttyUSB0#3")
    assert _origins(bus) == {("good", origin), ("bad", origin)}


@pytest.mark.asyncio
async def test_snmp_origin_is_host_port_and_oid(mock_bus):
    adapter = SnmpAdapter(event_bus=mock_bus, config={"version": "2c", "community": "public"})
    binding = make_binding({"host": "10.0.0.9", "port": 1161, "oid": "1.3.6.1.2.1.1.3.0", "poll_interval": 999})
    adapter._snmp_get = AsyncMock(return_value="42")
    await _run_briefly(adapter._poll_loop(binding), 0.05)

    adapter._snmp_get = AsyncMock(return_value=None)
    await _run_briefly(adapter._poll_loop(binding), 0.05)

    origin = EventOrigin(kind=ORIGIN_SNMP_OID, address="10.0.0.9:1161#1.3.6.1.2.1.1.3.0")
    assert _origins(mock_bus) == {("good", origin), ("bad", origin)}


@pytest.mark.asyncio
async def test_onewire_origin_is_normalized_rom_id_with_alias_label(mock_bus):
    adapter = OneWireAdapter(event_bus=mock_bus, config={"poll_interval": 999, "aliases": {"28.0000000abcde": "Vorlauf"}})
    adapter._read_property = AsyncMock(return_value=21.5)
    # A legacy sysfs ID is normalized to the OWFS form at the adapter boundary.
    aliased = make_binding({"sensor_id": "28-0000000abcde", "property": "temperature"})
    await _run_briefly(adapter._poll_loop(aliased), 0.05)

    adapter._read_property = AsyncMock(side_effect=RuntimeError("bus error"))
    await _run_briefly(adapter._poll_loop(aliased), 0.05)

    origin = EventOrigin(kind=ORIGIN_ONEWIRE_SENSOR, address="28.0000000abcde", label="Vorlauf")
    assert _origins(mock_bus) == {("good", origin), ("bad", origin)}

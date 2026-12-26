"""Unit tests for Modbus TCP and Modbus RTU adapters.

Both adapters share identical logic (_modbus_call, _read_register,
_write_register, _poll_loop) — they differ only in their config model
and the pymodbus client class they instantiate.

All pymodbus and network calls are mocked; no hardware required.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from obs.adapters.modbus_base import ModbusBindingConfig, decode_registers, encode_value
from obs.adapters.modbus_rtu.adapter import ModbusRtuAdapter, ModbusRtuAdapterConfig
from obs.adapters.modbus_tcp.adapter import ModbusTcpAdapter, ModbusTcpAdapterConfig
from tests.adapters.conftest import make_binding

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_DEFAULT_TCP_CFG = {"host": "127.0.0.1", "port": 502, "timeout": 1.0}
_DEFAULT_RTU_CFG = {
    "port": "/dev/ttyUSB0",
    "baudrate": 9600,
    "parity": "N",
    "stopbits": 1,
    "bytesize": 8,
    "timeout": 1.0,
}

_HOLDING_CFG = {
    "unit_id": 1,
    "register_type": "holding",
    "address": 0,
    "data_format": "uint16",
    "poll_interval": 0.05,
}
_INPUT_CFG = {
    "unit_id": 1,
    "register_type": "input",
    "address": 0,
    "data_format": "uint16",
    "poll_interval": 0.05,
}
_COIL_CFG = {
    "unit_id": 1,
    "register_type": "coil",
    "address": 0,
    "data_format": "uint16",
    "poll_interval": 0.05,
}
_DISCRETE_CFG = {
    "unit_id": 1,
    "register_type": "discrete_input",
    "address": 0,
    "data_format": "uint16",
    "poll_interval": 0.05,
}


def _mock_bus():
    bus = MagicMock()
    bus.publish = AsyncMock()
    return bus


def _ok_response(registers=None, bits=None):
    r = MagicMock()
    r.isError.return_value = False
    r.registers = registers or [42]
    r.bits = bits or [True, False]
    return r


def _error_response():
    r = MagicMock()
    r.isError.return_value = True
    return r


def _make_tcp(config=None) -> tuple[ModbusTcpAdapter, MagicMock]:
    bus = _mock_bus()
    adapter = ModbusTcpAdapter(bus, config or _DEFAULT_TCP_CFG)
    return adapter, bus


def _make_rtu(config=None) -> tuple[ModbusRtuAdapter, MagicMock]:
    bus = _mock_bus()
    adapter = ModbusRtuAdapter(bus, config or _DEFAULT_RTU_CFG)
    return adapter, bus


def _make_client(connected=True, response=None):
    client = MagicMock()
    client.connected = connected
    resp = response or _ok_response()
    client.read_holding_registers = AsyncMock(return_value=resp)
    client.read_input_registers = AsyncMock(return_value=resp)
    client.read_coils = AsyncMock(return_value=resp)
    client.read_discrete_inputs = AsyncMock(return_value=resp)
    client.write_coil = AsyncMock(return_value=_ok_response())
    client.write_register = AsyncMock(return_value=_ok_response())
    client.write_registers = AsyncMock(return_value=_ok_response())
    client.connect = AsyncMock()
    client.close = MagicMock()
    return client


def _install_client_factory(adapter, *clients):
    adapter._client_factory = MagicMock(side_effect=list(clients))


# ---------------------------------------------------------------------------
# Config models
# ---------------------------------------------------------------------------


class TestModbusTcpAdapterConfig:
    def test_defaults(self):
        cfg = ModbusTcpAdapterConfig()
        assert cfg.host == "192.168.1.1"
        assert cfg.port == 502
        assert cfg.timeout == 3.0

    def test_custom(self):
        cfg = ModbusTcpAdapterConfig(host="10.0.0.1", port=503, timeout=5.0)
        assert cfg.host == "10.0.0.1"


class TestModbusRtuAdapterConfig:
    def test_defaults(self):
        cfg = ModbusRtuAdapterConfig()
        assert cfg.port == "/dev/ttyUSB0"
        assert cfg.baudrate == 9600
        assert cfg.parity == "N"
        assert cfg.stopbits == 1
        assert cfg.bytesize == 8

    def test_custom(self):
        cfg = ModbusRtuAdapterConfig(port="COM3", baudrate=19200, parity="E")
        assert cfg.parity == "E"


# ---------------------------------------------------------------------------
# connect / disconnect — TCP
# ---------------------------------------------------------------------------


class TestModbusTcpConnect:
    async def test_connect_success_publishes_status(self):
        adapter, bus = _make_tcp()
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        bus.publish.assert_awaited()
        status_event = bus.publish.call_args_list[-1].args[0]
        assert status_event.connected is True

    async def test_connect_not_connected_publishes_failure(self):
        adapter, bus = _make_tcp()
        client = _make_client(connected=False)
        client.connect = AsyncMock()
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        status_event = bus.publish.call_args_list[-1].args[0]
        assert status_event.connected is False

    async def test_connect_exception_publishes_failure(self):
        adapter, bus = _make_tcp()
        client = MagicMock()
        client.connect = AsyncMock(side_effect=OSError("refused"))
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        status_event = bus.publish.call_args_list[-1].args[0]
        assert status_event.connected is False

    async def test_connect_import_error_publishes_failure(self):
        adapter, bus = _make_tcp()
        with patch.dict("sys.modules", {"pymodbus.client": None}):
            await adapter.connect()
        status_event = bus.publish.call_args_list[-1].args[0]
        assert status_event.connected is False

    async def test_disconnect_cancels_tasks_and_closes(self):
        adapter, _bus = _make_tcp()
        client = _make_client()
        adapter._client = client
        t = asyncio.create_task(asyncio.sleep(100))
        adapter._poll_tasks.append(t)
        await adapter.disconnect()
        await asyncio.sleep(0)  # let event loop process cancellation
        assert t.cancelled()
        client.close.assert_called_once()

    async def test_connect_success_emits_connected_code(self):
        adapter, bus = _make_tcp()
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        event = bus.publish.call_args_list[-1].args[0]
        assert event.detail_code == "connectedTo"
        assert event.detail_params == {"host": adapter._adp_cfg.host, "port": adapter._adp_cfg.port}

    async def test_publish_disconnected_if_needed_forwards_code(self):
        adapter, bus = _make_tcp()
        adapter._connected = True
        await adapter._publish_disconnected_if_needed("backoff", code="modbusReconnectBackoff")
        event = bus.publish.call_args_list[-1].args[0]
        assert event.connected is False
        assert event.detail_code == "modbusReconnectBackoff"

    async def test_publish_disconnected_if_needed_noop_when_disconnected(self):
        adapter, bus = _make_tcp()
        adapter._connected = False
        await adapter._publish_disconnected_if_needed("ignored", code="modbusReconnectBackoff")
        bus.publish.assert_not_awaited()


# ---------------------------------------------------------------------------
# connect / disconnect — RTU
# ---------------------------------------------------------------------------


class TestModbusRtuConnect:
    async def test_connect_success(self):
        adapter, bus = _make_rtu()
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusSerialClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        status_event = bus.publish.call_args_list[-1].args[0]
        assert status_event.connected is True

    async def test_connect_not_connected_publishes_failure(self):
        adapter, bus = _make_rtu()
        client = _make_client(connected=False)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusSerialClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        status_event = bus.publish.call_args_list[-1].args[0]
        assert status_event.connected is False

    async def test_connect_import_error(self):
        adapter, bus = _make_rtu()
        with patch.dict("sys.modules", {"pymodbus.client": None}):
            await adapter.connect()
        status_event = bus.publish.call_args_list[-1].args[0]
        assert status_event.connected is False

    async def test_disconnect_cancels_tasks(self):
        adapter, _bus = _make_rtu()
        client = _make_client()
        adapter._client = client
        t = asyncio.create_task(asyncio.sleep(100))
        adapter._poll_tasks.append(t)
        await adapter.disconnect()
        await asyncio.sleep(0)
        assert t.cancelled()
        client.close.assert_called_once()


# ---------------------------------------------------------------------------
# _modbus_call — version-safe dispatch (shared logic, tested via TCP)
# ---------------------------------------------------------------------------


class TestModbusCall:
    async def test_first_slave_variant_succeeds(self):
        adapter, _ = _make_tcp()
        fn = AsyncMock(return_value="ok")
        result = await adapter._modbus_call(fn, 0, 1, unit_id=1)
        assert result == "ok"

    async def test_falls_through_to_second_variant(self):
        adapter, _ = _make_tcp()
        call_count = 0

        async def fn(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if "device_id" in kwargs:
                raise TypeError("unexpected keyword device_id")
            return "ok"

        result = await adapter._modbus_call(fn, 0, 1, unit_id=1)
        assert result == "ok"

    async def test_keyword_fallback_when_all_positional_fail(self):
        """When all positional variants raise TypeError, try kwargs."""
        adapter, _ = _make_tcp()

        async def fn(**kwargs):
            if "device_id" in kwargs or "slave" in kwargs or "unit" in kwargs:
                raise TypeError("bad kwarg")
            # Only accepts address= and count= (keyword-only, no slave)
            if "address" in kwargs and "count" in kwargs:
                return "kw-ok"
            raise TypeError("unexpected")

        result = await adapter._modbus_call(fn, 0, 1, unit_id=1)
        assert result == "kw-ok"

    async def test_raises_when_all_variants_fail(self):
        adapter, _ = _make_tcp()

        async def fn(**kwargs):
            raise TypeError("always fails")

        with pytest.raises(RuntimeError, match="pymodbus"):
            await adapter._modbus_call(fn, 0, 1, unit_id=1)


# ---------------------------------------------------------------------------
# _read_register — all register types (TCP)
# ---------------------------------------------------------------------------


class TestReadRegisterTcp:
    async def _read(self, adapter, bc_config, client):
        adapter._client = client
        bc = ModbusBindingConfig(**bc_config)
        return await adapter._read_register(bc)

    async def test_holding_register_returns_value(self):
        adapter, _ = _make_tcp()
        client = _make_client(response=_ok_response([1234]))
        result = await self._read(adapter, _HOLDING_CFG, client)
        assert result == 1234

    async def test_input_register_returns_value(self):
        adapter, _ = _make_tcp()
        client = _make_client(response=_ok_response([5678]))
        result = await self._read(adapter, _INPUT_CFG, client)
        assert result == 5678

    async def test_input_register_uint32_big_byte_little_word(self):
        adapter, _ = _make_tcp()
        client = _make_client(response=_ok_response([0x5678, 0x1234]))
        cfg = {
            **_INPUT_CFG,
            "data_format": "uint32",
            "count": 2,
            "byte_order": "big",
            "word_order": "little",
        }
        result = await self._read(adapter, cfg, client)

        assert result == 0x12345678
        client.read_input_registers.assert_awaited_once()
        args = client.read_input_registers.await_args.args
        assert args[:2] == (0, 2)
        assert client.read_input_registers.await_args.kwargs.get("device_id") == 1

    async def test_coil_returns_bool(self):
        adapter, _ = _make_tcp()
        client = _make_client(response=_ok_response(bits=[True]))
        result = await self._read(adapter, _COIL_CFG, client)
        assert result is True

    async def test_discrete_input_returns_bool(self):
        adapter, _ = _make_tcp()
        client = _make_client(response=_ok_response(bits=[False]))
        result = await self._read(adapter, _DISCRETE_CFG, client)
        assert result is False

    async def test_error_response_returns_none(self):
        adapter, _ = _make_tcp()
        client = _make_client(response=_error_response())
        result = await self._read(adapter, _HOLDING_CFG, client)
        assert result is None

    async def test_not_connected_returns_none(self):
        adapter, _ = _make_tcp()
        client = _make_client(connected=False)
        result = await self._read(adapter, _HOLDING_CFG, client)
        assert result is None

    async def test_unknown_register_type_returns_none(self):
        """Patch ModbusBindingConfig to bypass Pydantic validation and test the else-branch."""
        adapter, _ = _make_tcp()
        client = _make_client()
        adapter._client = client
        bc = MagicMock(spec=ModbusBindingConfig)
        bc.data_format = "uint16"
        bc.count = 1
        bc.register_type = "unknown_type"
        bc.address = 0
        bc.unit_id = 1
        bc.byte_order = "big"
        bc.word_order = "big"
        bc.scale_factor = 1.0
        result = await adapter._read_register(bc)
        assert result is None

    async def test_float32_decoded(self):
        import struct

        adapter, _ = _make_tcp()
        regs = list(struct.unpack(">HH", struct.pack(">f", 3.14)))
        client = _make_client(response=_ok_response(registers=regs))
        bc = ModbusBindingConfig(**{**_HOLDING_CFG, "data_format": "float32"})
        adapter._client = client
        result = await adapter._read_register(bc)
        assert abs(result - 3.14) < 1e-5

    @pytest.mark.parametrize(
        ("byte_order", "word_order", "registers"),
        [
            ("big", "big", [0x1234, 0x5678]),
            ("big", "little", [0x5678, 0x1234]),
            ("little", "big", [0x3412, 0x7856]),
            ("little", "little", [0x7856, 0x3412]),
        ],
    )
    def test_uint32_endian_decode_and_encode_are_symmetric(self, byte_order, word_order, registers):
        assert decode_registers(registers, "uint32", byte_order, word_order) == 0x12345678
        assert encode_value(0x12345678, "uint32", byte_order, word_order) == registers


# ---------------------------------------------------------------------------
# _write_register — TCP
# ---------------------------------------------------------------------------


class TestWriteRegisterTcp:
    async def test_write_coil(self):
        adapter, _ = _make_tcp()
        client = _make_client()
        adapter._client = client
        bc = ModbusBindingConfig(**_COIL_CFG)
        await adapter._write_register(bc, True)
        client.write_coil.assert_awaited_once()

    async def test_write_holding_single_register(self):
        adapter, _ = _make_tcp()
        client = _make_client()
        adapter._client = client
        bc = ModbusBindingConfig(**_HOLDING_CFG)
        await adapter._write_register(bc, 42)
        client.write_register.assert_awaited_once()

    async def test_write_holding_multi_register_float32(self):
        adapter, _ = _make_tcp()
        client = _make_client()
        adapter._client = client
        bc = ModbusBindingConfig(**{**_HOLDING_CFG, "data_format": "float32"})
        await adapter._write_register(bc, 3.14)
        client.write_registers.assert_awaited_once()

    async def test_write_non_coil_non_holding_is_noop(self):
        adapter, _ = _make_tcp()
        client = _make_client()
        adapter._client = client
        bc = ModbusBindingConfig(**_INPUT_CFG)
        # Should not raise, just be a noop
        await adapter._write_register(bc, 1)
        client.write_register.assert_not_awaited()


# ---------------------------------------------------------------------------
# read() / write() public methods — TCP
# ---------------------------------------------------------------------------


class TestPublicReadWriteTcp:
    async def test_read_returns_value(self):
        adapter, _ = _make_tcp()
        client = _make_client(response=_ok_response([99]))
        adapter._client = client
        binding = make_binding(_HOLDING_CFG)
        result = await adapter.read(binding)
        assert result == 99

    async def test_read_exception_returns_none(self):
        adapter, _ = _make_tcp()
        adapter._client = MagicMock()
        adapter._client.connected = True
        adapter._client.read_holding_registers = AsyncMock(side_effect=Exception("boom"))
        binding = make_binding(_HOLDING_CFG)
        result = await adapter.read(binding)
        assert result is None

    async def test_write_calls_write_register(self):
        adapter, _ = _make_tcp()
        client = _make_client()
        adapter._client = client
        binding = make_binding(_HOLDING_CFG, direction="DEST")
        await adapter.write(binding, 100)
        client.write_register.assert_awaited_once()

    async def test_write_skipped_when_not_connected(self):
        adapter, _ = _make_tcp()
        adapter._client = _make_client(connected=False)
        binding = make_binding(_HOLDING_CFG, direction="DEST")
        await adapter.write(binding, 100)  # should not raise

    async def test_write_skipped_when_no_client(self):
        adapter, _ = _make_tcp()
        adapter._client = None
        binding = make_binding(_HOLDING_CFG)
        await adapter.write(binding, 1)  # should not raise

    async def test_write_exception_does_not_propagate(self):
        adapter, _ = _make_tcp()
        client = _make_client()
        client.write_register = AsyncMock(side_effect=Exception("write failed"))
        adapter._client = client
        binding = make_binding(_HOLDING_CFG)
        await adapter.write(binding, 42)  # should not raise


# ---------------------------------------------------------------------------
# read() / write() — RTU (same logic, just verify RTU adapter wires up)
# ---------------------------------------------------------------------------


class TestPublicReadWriteRtu:
    async def test_read_returns_value(self):
        adapter, _ = _make_rtu()
        client = _make_client(response=_ok_response([77]))
        adapter._client = client
        binding = make_binding(_HOLDING_CFG)
        result = await adapter.read(binding)
        assert result == 77

    async def test_write_coil(self):
        adapter, _ = _make_rtu()
        client = _make_client()
        adapter._client = client
        binding = make_binding(_COIL_CFG, direction="DEST")
        await adapter.write(binding, True)
        client.write_coil.assert_awaited_once()


# ---------------------------------------------------------------------------
# _on_bindings_reloaded — TCP
# ---------------------------------------------------------------------------


class TestBindingsReloadedTcp:
    async def test_creates_poll_tasks_for_source_bindings(self):
        adapter, _ = _make_tcp()
        client = _make_client()
        adapter._client = client
        b = make_binding(_HOLDING_CFG, direction="SOURCE")
        adapter._bindings = [b]

        with patch.object(adapter, "_poll_loop", new=AsyncMock()):
            await adapter._on_bindings_reloaded()
            assert len(adapter._poll_tasks) == 1

        for t in adapter._poll_tasks:
            t.cancel()

    async def test_dest_bindings_not_polled(self):
        adapter, _ = _make_tcp()
        adapter._client = _make_client()
        b = make_binding(_HOLDING_CFG, direction="DEST")
        adapter._bindings = [b]

        with patch.object(adapter, "_poll_loop", new=AsyncMock()):
            await adapter._on_bindings_reloaded()
            assert len(adapter._poll_tasks) == 0

    async def test_reload_cancels_old_tasks(self):
        adapter, _ = _make_tcp()
        adapter._client = _make_client()
        old_task = asyncio.create_task(asyncio.sleep(100))
        adapter._poll_tasks.append(old_task)
        adapter._bindings = []

        await adapter._on_bindings_reloaded()
        await asyncio.sleep(0)  # let cancellation propagate
        assert old_task.cancelled()
        assert len(adapter._poll_tasks) == 0


# ---------------------------------------------------------------------------
# _on_bindings_reloaded — RTU
# ---------------------------------------------------------------------------


class TestBindingsReloadedRtu:
    async def test_creates_poll_tasks(self):
        adapter, _ = _make_rtu()
        adapter._client = _make_client()
        b = make_binding(_HOLDING_CFG, direction="SOURCE")
        adapter._bindings = [b]

        with patch.object(adapter, "_poll_loop", new=AsyncMock()):
            await adapter._on_bindings_reloaded()
            assert len(adapter._poll_tasks) == 1

        for t in adapter._poll_tasks:
            t.cancel()


# ---------------------------------------------------------------------------
# _poll_loop — TCP (exercises value_formula, value_map, error paths)
# ---------------------------------------------------------------------------


class TestPollLoopTcp:
    async def test_poll_publishes_good_value(self):
        adapter, bus = _make_tcp()
        adapter._client = _make_client(response=_ok_response([10]))
        binding = make_binding(_HOLDING_CFG, direction="SOURCE")

        async def one_iteration():
            task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
            await asyncio.sleep(0.1)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        await one_iteration()
        events = [c.args[0] for c in bus.publish.call_args_list]
        good_events = [e for e in events if hasattr(e, "quality") and e.quality == "good"]
        assert len(good_events) >= 1
        assert good_events[0].value == 10

    async def test_poll_applies_value_formula(self):
        adapter, bus = _make_tcp()
        adapter._client = _make_client(response=_ok_response([10]))
        binding = make_binding(_HOLDING_CFG, direction="SOURCE", value_formula="x * 2")

        task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        good = [e for e in events if e.quality == "good"]
        assert good[0].value == 20

    async def test_poll_applies_value_map(self):
        adapter, bus = _make_tcp()
        adapter._client = _make_client(response=_ok_response([1]))
        binding = make_binding(_HOLDING_CFG, direction="SOURCE", value_map={"1": "ON", "0": "OFF"})

        task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        good = [e for e in events if e.quality == "good"]
        assert good[0].value == "ON"

    async def test_poll_publishes_bad_on_read_none(self):
        adapter, bus = _make_tcp()
        # Client disconnected → _read_register returns None
        adapter._client = _make_client(connected=False)
        binding = make_binding(_HOLDING_CFG, direction="SOURCE")

        task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        assert all(e.quality == "bad" for e in events)

    async def test_poll_publishes_bad_on_exception(self):
        adapter, bus = _make_tcp()
        adapter._client = _make_client()
        adapter._client.read_holding_registers = AsyncMock(side_effect=OSError("read error"))
        binding = make_binding(_HOLDING_CFG, direction="SOURCE")

        task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        assert any(e.quality == "bad" for e in events)

    async def test_poll_invalid_binding_config_returns_early(self):
        adapter, bus = _make_tcp()
        adapter._client = _make_client()
        # Pass a completely invalid config that will fail ModbusBindingConfig(**config)
        binding = make_binding({"register_type": "holding", "address": "not-an-int"}, direction="SOURCE")

        # Should return without raising
        await adapter._poll_loop(binding)
        bus.publish.assert_not_awaited()


# ---------------------------------------------------------------------------
# RTU — _read_register / _write_register / _poll_loop (mirror TCP tests)
# ---------------------------------------------------------------------------


class TestReadRegisterRtu:
    async def _read(self, adapter, bc_config, client):
        adapter._client = client
        bc = ModbusBindingConfig(**bc_config)
        return await adapter._read_register(bc)

    async def test_holding_register(self):
        adapter, _ = _make_rtu()
        client = _make_client(response=_ok_response([111]))
        assert await self._read(adapter, _HOLDING_CFG, client) == 111

    async def test_input_register(self):
        adapter, _ = _make_rtu()
        client = _make_client(response=_ok_response([222]))
        assert await self._read(adapter, _INPUT_CFG, client) == 222

    async def test_coil_returns_bool(self):
        adapter, _ = _make_rtu()
        client = _make_client(response=_ok_response(bits=[False]))
        assert await self._read(adapter, _COIL_CFG, client) is False

    async def test_discrete_input_returns_bool(self):
        adapter, _ = _make_rtu()
        client = _make_client(response=_ok_response(bits=[True]))
        assert await self._read(adapter, _DISCRETE_CFG, client) is True

    async def test_error_response_returns_none(self):
        adapter, _ = _make_rtu()
        client = _make_client(response=_error_response())
        assert await self._read(adapter, _HOLDING_CFG, client) is None

    async def test_not_connected_returns_none(self):
        adapter, _ = _make_rtu()
        client = _make_client(connected=False)
        assert await self._read(adapter, _HOLDING_CFG, client) is None

    async def test_unknown_register_type_returns_none(self):
        adapter, _ = _make_rtu()
        client = _make_client()
        adapter._client = client
        bc = MagicMock(spec=ModbusBindingConfig)
        bc.data_format = "uint16"
        bc.count = 1
        bc.register_type = "unknown_type"
        bc.address = 0
        bc.unit_id = 1
        bc.byte_order = "big"
        bc.word_order = "big"
        bc.scale_factor = 1.0
        assert await adapter._read_register(bc) is None

    async def test_float32_decoded(self):
        import struct

        adapter, _ = _make_rtu()
        regs = list(struct.unpack(">HH", struct.pack(">f", 2.71)))
        client = _make_client(response=_ok_response(registers=regs))
        bc = ModbusBindingConfig(**{**_HOLDING_CFG, "data_format": "float32"})
        adapter._client = client
        result = await adapter._read_register(bc)
        assert abs(result - 2.71) < 1e-5


class TestWriteRegisterRtu:
    async def test_write_coil(self):
        adapter, _ = _make_rtu()
        client = _make_client()
        adapter._client = client
        bc = ModbusBindingConfig(**_COIL_CFG)
        await adapter._write_register(bc, True)
        client.write_coil.assert_awaited_once()

    async def test_write_holding_single(self):
        adapter, _ = _make_rtu()
        client = _make_client()
        adapter._client = client
        bc = ModbusBindingConfig(**_HOLDING_CFG)
        await adapter._write_register(bc, 99)
        client.write_register.assert_awaited_once()

    async def test_write_holding_multi_float32(self):
        adapter, _ = _make_rtu()
        client = _make_client()
        adapter._client = client
        bc = ModbusBindingConfig(**{**_HOLDING_CFG, "data_format": "float32"})
        await adapter._write_register(bc, 1.5)
        client.write_registers.assert_awaited_once()

    async def test_write_non_coil_non_holding_noop(self):
        adapter, _ = _make_rtu()
        client = _make_client()
        adapter._client = client
        bc = ModbusBindingConfig(**_INPUT_CFG)
        await adapter._write_register(bc, 1)
        client.write_register.assert_not_awaited()


class TestPollLoopRtu:
    async def test_poll_publishes_good_value(self):
        adapter, bus = _make_rtu()
        adapter._client = _make_client(response=_ok_response([55]))
        binding = make_binding(_HOLDING_CFG, direction="SOURCE")

        task = asyncio.create_task(adapter._poll_loop(binding))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        good = [e for e in events if e.quality == "good"]
        assert len(good) >= 1
        assert good[0].value == 55

    async def test_poll_publishes_bad_on_exception(self):
        adapter, bus = _make_rtu()
        adapter._client = _make_client()
        adapter._client.read_holding_registers = AsyncMock(side_effect=OSError("serial error"))
        binding = make_binding(_HOLDING_CFG, direction="SOURCE")

        task = asyncio.create_task(adapter._poll_loop(binding))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        assert any(e.quality == "bad" for e in events)

    async def test_poll_invalid_config_returns_early(self):
        adapter, bus = _make_rtu()
        adapter._client = _make_client()
        binding = make_binding({"register_type": "holding", "address": "bad"}, direction="SOURCE")
        await adapter._poll_loop(binding)
        bus.publish.assert_not_awaited()

    async def test_poll_applies_formula(self):
        adapter, bus = _make_rtu()
        adapter._client = _make_client(response=_ok_response([5]))
        binding = make_binding(_HOLDING_CFG, direction="SOURCE", value_formula="x * 3")

        task = asyncio.create_task(adapter._poll_loop(binding))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        good = [e for e in events if e.quality == "good"]
        assert good[0].value == 15


class TestModbusCallRtu:
    async def test_first_variant_succeeds(self):
        adapter, _ = _make_rtu()
        fn = AsyncMock(return_value="rtu-ok")
        result = await adapter._modbus_call(fn, 0, 1, unit_id=1)
        assert result == "rtu-ok"

    async def test_raises_when_all_variants_fail(self):
        adapter, _ = _make_rtu()

        async def fn(**kwargs):
            raise TypeError("always fails")

        with pytest.raises(RuntimeError, match="pymodbus"):
            await adapter._modbus_call(fn, 0, 1, unit_id=1)


# ---------------------------------------------------------------------------
# RTU — additional branches not yet covered above
# ---------------------------------------------------------------------------


class TestModbusRtuAdditional:
    async def test_connect_exception_publishes_failure(self):
        adapter, bus = _make_rtu()
        client = MagicMock()
        client.connect = AsyncMock(side_effect=OSError("serial port busy"))
        fake_mod = MagicMock()
        fake_mod.AsyncModbusSerialClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        status_event = bus.publish.call_args_list[-1].args[0]
        assert status_event.connected is False

    async def test_disconnect_calls_close_on_client(self):
        adapter, _ = _make_rtu()
        client = _make_client()
        adapter._client = client
        await adapter.disconnect()
        client.close.assert_called_once()

    async def test_on_bindings_reloaded_cancels_old_tasks(self):
        adapter, _ = _make_rtu()
        adapter._client = _make_client()
        old_task = asyncio.create_task(asyncio.sleep(100))
        adapter._poll_tasks.append(old_task)
        adapter._bindings = []
        await adapter._on_bindings_reloaded()
        await asyncio.sleep(0)
        assert old_task.cancelled()

    async def test_poll_applies_value_map(self):
        adapter, bus = _make_rtu()
        adapter._client = _make_client(response=_ok_response([1]))
        binding = make_binding(_HOLDING_CFG, direction="SOURCE", value_map={"1": "ON", "0": "OFF"})

        task = asyncio.create_task(adapter._poll_loop(binding))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        good = [e for e in events if e.quality == "good"]
        assert good[0].value == "ON"

    async def test_read_exception_returns_none(self):
        adapter, _ = _make_rtu()
        adapter._client = _make_client()
        adapter._client.read_holding_registers = AsyncMock(side_effect=Exception("boom"))
        binding = make_binding(_HOLDING_CFG)
        result = await adapter.read(binding)
        assert result is None

    async def test_write_skipped_when_not_connected(self):
        adapter, _ = _make_rtu()
        adapter._client = _make_client(connected=False)
        binding = make_binding(_HOLDING_CFG)
        await adapter.write(binding, 1)  # should not raise

    async def test_write_skipped_when_no_client(self):
        adapter, _ = _make_rtu()
        adapter._client = None
        binding = make_binding(_HOLDING_CFG)
        await adapter.write(binding, 1)  # should not raise

    async def test_write_exception_does_not_propagate(self):
        adapter, _ = _make_rtu()
        client = _make_client()
        client.write_register = AsyncMock(side_effect=Exception("write error"))
        adapter._client = client
        binding = make_binding(_HOLDING_CFG)
        await adapter.write(binding, 99)  # should not raise


# ---------------------------------------------------------------------------
# Fix PR#714 — _on_bindings_reloaded: await gather + reconnect
# ---------------------------------------------------------------------------


class TestBindingsReloadedAwaitAndReconnect:
    """Tests for the fix in PR#714:
    - Old tasks must be fully awaited before new tasks start (no race condition)
    - Client is reconnected if it became disconnected during cancellation
    """

    async def test_old_tasks_are_fully_done_after_reload(self):
        """_on_bindings_reloaded must await old tasks, not just cancel them.

        Without asyncio.gather(), t.cancel() only *requests* cancellation.
        The old task keeps running until its next await point, which means it
        can still be executing a Modbus read concurrently with the new tasks.
        After the fix, every old task.done() must be True once reload returns.
        """
        adapter, _ = _make_tcp()
        adapter._client = _make_client()

        handled_cancel = asyncio.Event()

        async def slow_cancel():
            try:
                await asyncio.sleep(100)
            except asyncio.CancelledError:
                # Set event synchronously — asyncio.sleep(0) can race with gather() in Py3.13
                handled_cancel.set()
                raise

        old_task = asyncio.create_task(slow_cancel())
        adapter._poll_tasks.append(old_task)
        adapter._bindings = []

        await asyncio.sleep(0)  # let old_task reach its first await before cancellation
        await adapter._on_bindings_reloaded()

        assert old_task.done(), (
            "Old task is not done after _on_bindings_reloaded — "
            "asyncio.gather() was not awaited, leaving a race condition "
            "where old and new tasks read the same TCP client concurrently."
        )
        assert handled_cancel.is_set(), "Old task never processed its CancelledError"

    async def test_new_tasks_start_only_after_old_tasks_finish(self):
        """New poll tasks must not start before old tasks have finished.

        This is the core race condition: if a new task starts while an old
        task is still mid-read, both call read_holding_registers() on the
        same AsyncModbusTcpClient, corrupting the TCP stream.
        """
        adapter, _ = _make_tcp()
        adapter._client = _make_client()
        old_task_done_when_new_started = []

        async def slow_cancel():
            try:
                await asyncio.sleep(100)
            except asyncio.CancelledError:
                await asyncio.sleep(0)
                raise

        old_task = asyncio.create_task(slow_cancel())
        adapter._poll_tasks.append(old_task)

        binding = make_binding(_HOLDING_CFG, direction="SOURCE")
        adapter._bindings = [binding]

        original_create_task = asyncio.create_task

        def recording_create_task(coro, **kwargs):
            old_task_done_when_new_started.append(old_task.done())
            return original_create_task(coro, **kwargs)

        with patch.object(adapter, "_poll_loop", new=AsyncMock()), patch("asyncio.create_task", side_effect=recording_create_task):
            await adapter._on_bindings_reloaded()

        assert old_task_done_when_new_started, "No new task was created"
        assert all(old_task_done_when_new_started), "New task was created before old task finished — gather() was not awaited properly."

        for t in adapter._poll_tasks:
            t.cancel()

    async def test_reconnects_when_client_disconnected_after_cancel(self):
        """After cancelling tasks, if the TCP client is disconnected,
        _on_bindings_reloaded must reconnect before starting new pollers.

        Cancelled tasks may leave the AsyncModbusTcpClient in a bad state
        (a pending Modbus request was abandoned mid-flight). Reconnecting
        ensures a clean TCP session for the new poll tasks.
        """
        adapter, _ = _make_tcp()
        client = _make_client(connected=False)
        new_client = _make_client(connected=True)
        adapter._client = client
        _install_client_factory(adapter, new_client)
        adapter._initial_load_done = True
        adapter._bindings = []

        await adapter._on_bindings_reloaded()

        client.close.assert_called_once()
        new_client.connect.assert_awaited_once()
        assert adapter._client is new_client

    async def test_always_reconnects_after_reload_for_clean_tcp_state(self):
        """After reload the client is always closed and reconnected regardless of
        connected state — cancelled tasks may leave a pending in-flight request
        that corrupts the TCP stream even when connected=True.
        """
        adapter, _ = _make_tcp()
        client = _make_client(connected=True)
        new_client = _make_client(connected=True)
        adapter._client = client
        _install_client_factory(adapter, new_client)
        adapter._initial_load_done = True
        adapter._bindings = []

        await adapter._on_bindings_reloaded()

        client.close.assert_called_once()
        client.connect.assert_not_awaited()
        new_client.connect.assert_awaited_once()
        assert adapter._client is new_client

    async def test_reconnect_failure_is_swallowed_new_tasks_still_start(self):
        """A reconnect failure must not propagate — new tasks still start."""
        adapter, _ = _make_tcp()
        client = _make_client(connected=False)
        new_client = _make_client(connected=False)
        new_client.connect = AsyncMock(side_effect=OSError("connection refused"))
        adapter._client = client
        _install_client_factory(adapter, new_client)
        adapter._initial_load_done = True

        binding = make_binding(_HOLDING_CFG, direction="SOURCE")
        adapter._bindings = [binding]

        with patch.object(adapter, "_poll_loop", new=AsyncMock()):
            await adapter._on_bindings_reloaded()

        assert len(adapter._poll_tasks) == 1

        for t in adapter._poll_tasks:
            t.cancel()

    async def test_close_failure_on_previous_client_is_swallowed(self):
        """If closing the previous client raises, reload must still proceed to a new client."""
        adapter, _ = _make_tcp()
        client = _make_client(connected=True)
        client.close = MagicMock(side_effect=RuntimeError("close failed"))
        new_client = _make_client(connected=True)
        adapter._client = client
        _install_client_factory(adapter, new_client)
        adapter._initial_load_done = True
        adapter._bindings = []

        await adapter._on_bindings_reloaded()

        client.close.assert_called_once()
        new_client.connect.assert_awaited_once()
        assert adapter._client is new_client

    async def test_no_reconnect_attempt_when_no_client(self):
        """If _client is None, no AttributeError must be raised."""
        adapter, _ = _make_tcp()
        adapter._client = None
        adapter._bindings = []

        await adapter._on_bindings_reloaded()

    async def test_initial_binding_load_uses_existing_connection(self):
        """The first registry binding load follows connect() and must not reconnect.

        connect() already opened the TCP client before the registry calls
        reload_bindings(). Reconnecting here creates a second initial TCP session
        before any old poller or in-flight Modbus call exists.
        """
        adapter, _ = _make_tcp()
        client = _make_client(connected=True)
        new_client = _make_client(connected=True)
        adapter._client = client
        _install_client_factory(adapter, new_client)
        adapter._bindings = [make_binding(_HOLDING_CFG, direction="SOURCE")]

        with patch.object(adapter, "_poll_loop", new=AsyncMock()):
            await adapter._on_bindings_reloaded()

        client.close.assert_not_called()
        adapter._client_factory.assert_not_called()
        assert adapter._client is client
        assert adapter._initial_load_done
        assert len(adapter._poll_tasks) == 1

        for t in adapter._poll_tasks:
            t.cancel()


# ---------------------------------------------------------------------------
# Fix PR#714 — _poll_loop: auto-reconnect on disconnected client
# ---------------------------------------------------------------------------


class TestPollLoopAutoReconnect:
    """Tests for the auto-reconnect behaviour added to _poll_loop in PR#714."""

    async def test_reconnects_and_resumes_polling_when_disconnected(self):
        """When client is disconnected at the start of a poll iteration,
        _poll_loop must reconnect and then publish a good-quality value.
        """
        adapter, bus = _make_tcp()

        async def mock_connect():
            adapter._client.connected = True

        client = _make_client(connected=False, response=_ok_response([55]))
        client.connect = AsyncMock(side_effect=mock_connect)
        adapter._client = client

        binding = make_binding(_HOLDING_CFG, direction="SOURCE")
        task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
        await asyncio.sleep(0.15)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        client.connect.assert_awaited()
        good_events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality") and c.args[0].quality == "good"]
        assert len(good_events) >= 1, "No good-quality value published after reconnect — poll loop did not resume after re-establishing connection."
        assert good_events[0].value == 55

    async def test_publishes_bad_and_retries_when_reconnect_fails(self):
        """When reconnect fails, publish quality=bad and retry next cycle."""
        adapter, bus = _make_tcp()
        client = _make_client(connected=False)
        client.connect = AsyncMock(side_effect=OSError("refused"))
        adapter._client = client

        binding = make_binding(_HOLDING_CFG, direction="SOURCE")
        task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
        await asyncio.sleep(0.15)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        assert len(events) >= 1, "No events published when reconnect failed"
        assert all(e.quality == "bad" for e in events)

    async def test_recovers_after_transient_disconnect(self):
        """After a transient disconnect mid-loop, the poll loop reconnects
        and resumes publishing good values.
        """
        adapter, bus = _make_tcp()
        call_count = 0
        recovered_read = asyncio.Event()

        async def flaky_read(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                adapter._client.connected = False
                raise OSError("connection lost")
            if call_count >= 3:
                recovered_read.set()
            return _ok_response([77])

        async def mock_connect():
            adapter._client.connected = True

        client = _make_client(connected=True)
        client.read_holding_registers = AsyncMock(side_effect=flaky_read)
        client.connect = AsyncMock(side_effect=mock_connect)
        adapter._client = client

        binding = make_binding(_HOLDING_CFG, direction="SOURCE")
        task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
        try:
            await asyncio.wait_for(recovered_read.wait(), timeout=1.0)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        client.connect.assert_awaited()
        good_events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality") and c.args[0].quality == "good"]
        assert len(good_events) >= 1, "No good values published after recovery"


# ---------------------------------------------------------------------------
# Regression — delete+recreate cycle (the original production bug)
# ---------------------------------------------------------------------------


class TestBindingDeleteRecreateCycleRegression:
    """Regression tests for the full delete+recreate bug reported in PR#714.

    Before the fix, deleting a binding and creating a new one (two sequential
    _on_bindings_reloaded calls) caused the new binding to poll exactly once
    then stop permanently. Values appeared in the visu briefly then vanished.
    """

    async def test_new_binding_continues_polling_after_delete_recreate(self):
        """After a delete+recreate cycle the new binding must keep polling,
        not just fire once and stop.
        """
        adapter, bus = _make_tcp()
        client = _make_client(response=_ok_response([42]))
        reload_clients = [_make_client(response=_ok_response([42])) for _ in range(3)]
        adapter._client = client
        _install_client_factory(adapter, *reload_clients)

        b_original = make_binding(_HOLDING_CFG, direction="SOURCE")
        b_new = make_binding(_HOLDING_CFG, direction="SOURCE")

        # Step 1: original binding active
        adapter._bindings = [b_original]
        await adapter._on_bindings_reloaded()
        original_tasks = list(adapter._poll_tasks)

        # Step 2: DELETE — reload without original
        adapter._bindings = []
        await adapter._on_bindings_reloaded()
        for t in original_tasks:
            assert t.done(), "Old task not awaited — race condition risk"

        # Step 3: POST (recreate) — reload with new binding
        adapter._bindings = [b_new]
        await adapter._on_bindings_reloaded()
        assert len(adapter._poll_tasks) == 1

        # Step 4: new binding must poll multiple times, not just once
        bus.publish.reset_mock()

        def _good_events() -> list:
            return [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality") and c.args[0].quality == "good"]

        # Wait for the polls, not for a fixed time: a busy event loop (e.g. a garbage
        # collection on a CI runner) may leave room for a single cycle in a short window.
        deadline = time.monotonic() + 5
        while len(_good_events()) < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.05)

        good_events = _good_events()
        assert len(good_events) >= 2, (
            f"Expected >=2 good polls after delete+recreate, got {len(good_events)}. "
            "New binding only polled once then stopped — original bug not fixed."
        )

        for t in adapter._poll_tasks:
            t.cancel()
        await asyncio.gather(*adapter._poll_tasks, return_exceptions=True)

    async def test_rapid_reload_does_not_corrupt_tcp_connection(self):
        """Rapid _on_bindings_reloaded calls (bulk binding creation) must not
        corrupt the TCP client via concurrent reads.
        """
        adapter, bus = _make_tcp()
        client = _make_client(response=_ok_response([99]))
        reload_clients = [_make_client(response=_ok_response([99])) for _ in range(5)]
        adapter._client = client
        _install_client_factory(adapter, *reload_clients)

        bindings = [make_binding(_HOLDING_CFG, direction="SOURCE") for _ in range(5)]

        for i in range(len(bindings)):
            adapter._bindings = bindings[: i + 1]
            await adapter._on_bindings_reloaded()

        assert len(adapter._poll_tasks) == 5

        bus.publish.reset_mock()
        await asyncio.sleep(0.15)

        good_events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality") and c.args[0].quality == "good"]
        assert len(good_events) >= 5, (
            f"Expected >=5 good events after rapid reloads, got {len(good_events)}. TCP connection may be corrupted by concurrent reads."
        )

        for t in adapter._poll_tasks:
            t.cancel()
        await asyncio.gather(*adapter._poll_tasks, return_exceptions=True)


# ---------------------------------------------------------------------------
# Config options: serialize_reads + startup_jitter_s
# ---------------------------------------------------------------------------


class TestModbusTcpConfigOptions:
    """Tests for the two new adapter config options introduced in PR#714."""

    async def test_serialize_reads_true_creates_semaphore_1(self):
        """serialize_reads=True (default) must create a Semaphore(1)."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "serialize_reads": True})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        # Semaphore(1): first acquire succeeds, second blocks
        await adapter._io_sem.acquire()
        assert adapter._io_sem.locked()
        adapter._io_sem.release()

    async def test_serialize_reads_false_creates_unlimited_semaphore(self):
        """serialize_reads=False: _io_sem is None (no locking — unlimited concurrency)."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "serialize_reads": False})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        # With serialize_reads=False, _io_sem is None — no lock, unlimited concurrency
        assert adapter._io_sem is None

    async def test_default_config_has_serialize_reads_true(self):
        """Default adapter config must have serialize_reads=True (safe default)."""
        from obs.adapters.modbus_tcp.adapter import ModbusTcpAdapterConfig

        cfg = ModbusTcpAdapterConfig()
        assert cfg.serialize_reads is True

    async def test_default_config_has_startup_jitter_30s(self):
        """Default startup_jitter_s must be 30s."""
        from obs.adapters.modbus_tcp.adapter import ModbusTcpAdapterConfig

        cfg = ModbusTcpAdapterConfig()
        assert cfg.startup_jitter_s == 30.0

    async def test_startup_jitter_zero_skips_sleep(self):
        """startup_jitter_s=0 must skip the initial sleep entirely."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "startup_jitter_s": 0.0})
        client = _make_client(connected=True, response=_ok_response([1]))
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client

        sleep_calls = []

        async def recording_sleep(delay, *args, **kwargs):
            sleep_calls.append(delay)
            raise asyncio.CancelledError  # exit immediately after capturing the delay

        binding = make_binding(_HOLDING_CFG, direction="SOURCE")

        with patch("asyncio.sleep", side_effect=recording_sleep):
            task = asyncio.create_task(adapter._poll_loop(binding))
            try:
                await task
            except asyncio.CancelledError:
                pass

        # With jitter=0, no initial sleep (only poll_interval sleeps allowed)
        jitter_sleeps = [d for d in sleep_calls if d > 0]
        assert all(d >= _HOLDING_CFG["poll_interval"] for d in jitter_sleeps), "startup_jitter_s=0 produced an unexpected initial sleep"

    async def test_startup_jitter_nonzero_produces_initial_sleep(self):
        """startup_jitter_s > 0 must produce an initial sleep <= jitter_max."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "startup_jitter_s": 5.0})
        client = _make_client(connected=True, response=_ok_response([1]))
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client

        sleep_calls = []

        async def _sleep(delay, *args, **kwargs):
            sleep_calls.append(delay)
            raise asyncio.CancelledError

        binding = make_binding({**_HOLDING_CFG, "poll_interval": 60.0}, direction="SOURCE")

        with patch("asyncio.sleep", side_effect=_sleep):
            task = asyncio.create_task(adapter._poll_loop(binding))
            try:
                await task
            except asyncio.CancelledError:
                pass

        assert len(sleep_calls) >= 1, "No initial jitter sleep produced"
        assert sleep_calls[0] <= 5.0, f"Jitter sleep {sleep_calls[0]:.2f}s exceeds startup_jitter_s=5.0"

    async def test_startup_jitter_uses_configured_window_for_fast_polling(self):
        """startup_jitter_s is not capped by the binding poll interval."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "startup_jitter_s": 30.0})
        adapter._client = _make_client(connected=True)

        sleep_calls = []

        async def _sleep(delay, *args, **kwargs):
            sleep_calls.append(delay)
            raise asyncio.CancelledError

        binding = make_binding({**_HOLDING_CFG, "poll_interval": 1.0}, direction="SOURCE")

        with (
            patch("random.uniform", return_value=12.0) as uniform_mock,
            patch("asyncio.sleep", side_effect=_sleep),
        ):
            task = asyncio.create_task(adapter._poll_loop(binding))
            await asyncio.gather(task, return_exceptions=True)

        uniform_mock.assert_called_once_with(0, 30.0)
        assert sleep_calls[0] == 12.0


# ---------------------------------------------------------------------------
# Maintainer review fixes — write path, disconnect, jitter, None semaphore
# ---------------------------------------------------------------------------


class TestWritePathUsesIoSemaphore:
    """Fix 1: _write_register must hold _io_sem so reads and writes are mutually
    exclusive on the shared TCP socket.
    """

    async def test_write_acquires_io_sem_when_serialize_reads_true(self):
        """With serialize_reads=True, _write_register must acquire _io_sem."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "serialize_reads": True})
        client = _make_client()
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client

        # Acquire the semaphore manually — write must then block until released
        await adapter._io_sem.acquire()
        write_completed = False

        async def do_write():
            nonlocal write_completed
            bc = ModbusBindingConfig(**{**_HOLDING_CFG, "data_format": "uint16"})
            await adapter._write_register(bc, 42)
            write_completed = True

        write_task = asyncio.create_task(do_write())
        await asyncio.sleep(0.05)
        assert not write_completed, "_write_register completed despite locked semaphore"
        adapter._io_sem.release()
        await write_task
        assert write_completed

    async def test_write_skips_sem_when_serialize_reads_false(self):
        """With serialize_reads=False, _io_sem is None — write proceeds without locking."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "serialize_reads": False})
        client = _make_client()
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client

        assert adapter._io_sem is None
        bc = ModbusBindingConfig(**{**_HOLDING_CFG, "data_format": "uint16"})
        # Must not raise even without semaphore
        await adapter._write_register(bc, 42)
        client.write_register.assert_awaited_once()


class TestDisconnectAwaitsGather:
    """Fix 2: disconnect() must await gather() so cancelled tasks finish
    before the TCP client is closed.
    """

    async def test_disconnect_waits_for_tasks_before_closing(self):
        """All poll tasks must be done before self._client.close() is called."""
        adapter, _ = _make_tcp()
        client = _make_client()
        adapter._client = client

        task_done_at_close = []

        async def slow_task():
            await asyncio.sleep(100)

        task = asyncio.create_task(slow_task())
        adapter._poll_tasks.append(task)
        await asyncio.sleep(0)  # let task start

        original_close = client.close

        def recording_close():
            task_done_at_close.append(task.done())
            original_close()

        client.close = recording_close
        await adapter.disconnect()

        assert task_done_at_close, "close() was never called"
        assert task_done_at_close[0], "close() called before task finished — gather() not awaited"

    async def test_disconnect_resets_initial_load_flag(self):
        """After disconnect, jitter applies again on the next connect/reload cycle."""
        adapter, _ = _make_tcp()
        adapter._client = _make_client()
        adapter._initial_load_done = True

        await adapter.disconnect()

        assert not adapter._initial_load_done


class TestJitterOnlyOnInitialLoad:
    """Fix 3: Startup jitter is applied only on the first _on_bindings_reloaded()
    call after connect, not on subsequent binding changes.
    """

    async def test_jitter_applied_on_first_reload(self):
        """First _on_bindings_reloaded: apply_jitter=True passed to _poll_loop."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "startup_jitter_s": 5.0})
        adapter._client = _make_client()
        assert not adapter._initial_load_done

        jitter_flags = []

        async def recording_poll_loop(binding, *, apply_jitter=True):
            jitter_flags.append(apply_jitter)

        with patch.object(adapter, "_poll_loop", side_effect=recording_poll_loop):
            adapter._bindings = [make_binding(_HOLDING_CFG, direction="SOURCE")]
            await adapter._on_bindings_reloaded()
            await asyncio.sleep(0)  # let the created task(s) start and run recording_poll_loop

        assert jitter_flags == [True], "Jitter must be applied on first reload"
        assert adapter._initial_load_done

        for t in adapter._poll_tasks:
            t.cancel()

    async def test_jitter_skipped_on_subsequent_reloads(self):
        """After the first reload, apply_jitter=False for all new tasks."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "startup_jitter_s": 5.0})
        adapter._client = _make_client()
        adapter._initial_load_done = True  # simulate already-started adapter

        jitter_flags = []

        async def recording_poll_loop(binding, *, apply_jitter=True):
            jitter_flags.append(apply_jitter)

        with patch.object(adapter, "_poll_loop", side_effect=recording_poll_loop):
            adapter._bindings = [make_binding(_HOLDING_CFG, direction="SOURCE")]
            await adapter._on_bindings_reloaded()
            await asyncio.sleep(0)  # let tasks start

        assert jitter_flags == [False], "Jitter must NOT be applied on subsequent reloads"

        for t in adapter._poll_tasks:
            t.cancel()


class TestNoneIoSemaphore:
    """Fix 4: _io_sem is None when serialize_reads=False (no sys.maxsize hack).
    The None sentinel is used with `async with (sem or nullcontext())`.
    """

    async def test_io_sem_is_semaphore_when_serialize_reads_true(self):
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "serialize_reads": True})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        assert isinstance(adapter._io_sem, asyncio.Semaphore)

    async def test_io_sem_is_none_when_serialize_reads_false(self):
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "serialize_reads": False})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        assert adapter._io_sem is None


class TestSilentReconnectFailure:
    """Fix 5: When connect() returns without error but client.connected stays False,
    the poll loop publishes quality=bad and retries after poll_interval.
    """

    async def test_silent_reconnect_fail_publishes_bad_quality(self):
        """connect() no exception but still disconnected → bad quality + retry."""
        adapter, bus = _make_tcp()
        # Client stays disconnected even after connect()
        client = _make_client(connected=False)
        client.connect = AsyncMock()  # no exception, but connected stays False
        adapter._client = client

        binding = make_binding(_HOLDING_CFG, direction="SOURCE")
        task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
        await asyncio.sleep(0.15)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        assert any(e.quality == "bad" for e in events), "Expected bad-quality event when connect() succeeds but client stays disconnected"


# ---------------------------------------------------------------------------
# P2 review fixes — reload lock, backoff, io_sem around close/connect
# ---------------------------------------------------------------------------


class TestReloadLock:
    """_reload_lock prevents concurrent _on_bindings_reloaded() calls from
    interleaving their cancel/create sequences and producing orphan tasks.
    """

    async def test_concurrent_reloads_are_serialized(self):
        """Two concurrent reload calls must not interleave."""
        adapter, _ = _make_tcp()
        adapter._client = _make_client()
        _install_client_factory(adapter, _make_client(), _make_client())
        adapter._initial_load_done = True
        adapter._bindings = []

        reload_order = []
        active_lifecycle_sections = 0

        @contextlib.asynccontextmanager
        async def recording_lifecycle():
            nonlocal active_lifecycle_sections
            reload_order.append("enter")
            assert active_lifecycle_sections == 0
            active_lifecycle_sections += 1
            await asyncio.sleep(0.05)
            try:
                yield
            finally:
                active_lifecycle_sections -= 1
                reload_order.append("exit")

        adapter._client_lifecycle = recording_lifecycle

        t1 = asyncio.create_task(adapter._on_bindings_reloaded())
        t2 = asyncio.create_task(adapter._on_bindings_reloaded())
        await asyncio.gather(t1, t2)

        assert reload_order == ["enter", "exit", "enter", "exit"]


class TestReloadIoSemaphoreForCloseConnect:
    """_on_bindings_reloaded waits for in-flight I/O before close()+connect(),
    even when request serialization is disabled.
    """

    async def test_reload_waits_for_held_io_sem_before_closing(self):
        """A write in progress must finish before reload closes the socket."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._bindings = []

        write_started = asyncio.Event()
        release_write = asyncio.Event()

        async def slow_write_register(*args, **kwargs):
            write_started.set()
            await release_write.wait()
            return _ok_response()

        client.write_register = AsyncMock(side_effect=slow_write_register)
        bc = ModbusBindingConfig(**{**_HOLDING_CFG, "data_format": "uint16"})
        write_task = asyncio.create_task(adapter._write_register(bc, 42))
        await write_started.wait()

        reload_task = asyncio.create_task(adapter._on_bindings_reloaded())
        await asyncio.sleep(0.05)
        assert client.close.call_count == 0, "close() called while write was in flight"

        release_write.set()
        await write_task
        await reload_task
        client.close.assert_called_once()

    async def test_reload_waits_for_inflight_io_when_serialize_reads_false(self):
        adapter, _ = _make_tcp(
            {"host": "127.0.0.1", "port": 502, "timeout": 1.0, "serialize_reads": False},
        )
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._bindings = []
        assert adapter._io_sem is None

        read_started = asyncio.Event()
        release_read = asyncio.Event()

        async def slow_read_registers(*args, **kwargs):
            read_started.set()
            await release_read.wait()
            return _ok_response([42])

        client.read_holding_registers = AsyncMock(side_effect=slow_read_registers)
        bc = ModbusBindingConfig(**_HOLDING_CFG)
        read_task = asyncio.create_task(adapter._read_register(bc))
        await read_started.wait()

        reload_task = asyncio.create_task(adapter._on_bindings_reloaded())
        await asyncio.sleep(0.05)
        assert client.close.call_count == 0, "close() called while unserialized read was in flight"

        release_read.set()
        await read_task
        await reload_task
        client.close.assert_called_once()

    async def test_cancelled_lifecycle_wait_clears_busy_flag(self):
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()

        write_started = asyncio.Event()
        release_write = asyncio.Event()

        async def slow_write_register(*args, **kwargs):
            write_started.set()
            await release_write.wait()
            return _ok_response()

        client.write_register = AsyncMock(side_effect=slow_write_register)
        bc = ModbusBindingConfig(**{**_HOLDING_CFG, "data_format": "uint16"})
        write_task = asyncio.create_task(adapter._write_register(bc, 42))
        await write_started.wait()

        lifecycle_entered = asyncio.Event()

        async def wait_for_lifecycle():
            async with adapter._client_lifecycle():
                lifecycle_entered.set()

        lifecycle_task = asyncio.create_task(wait_for_lifecycle())
        await asyncio.sleep(0.05)
        assert adapter._lifecycle_busy is True
        assert not lifecycle_entered.is_set()

        lifecycle_task.cancel()
        await asyncio.gather(lifecycle_task, return_exceptions=True)
        assert adapter._lifecycle_busy is False

        release_write.set()
        await write_task

        await asyncio.wait_for(adapter._read_register(bc), timeout=0.5)

    async def test_queued_io_rechecks_client_after_lifecycle_wait(self):
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()

        lifecycle_entered = asyncio.Event()
        release_lifecycle = asyncio.Event()

        async def close_client_during_lifecycle():
            async with adapter._client_lifecycle():
                lifecycle_entered.set()
                await release_lifecycle.wait()

        lifecycle_task = asyncio.create_task(close_client_during_lifecycle())
        await lifecycle_entered.wait()

        bc = ModbusBindingConfig(**{**_HOLDING_CFG, "data_format": "uint16"})
        write_task = asyncio.create_task(adapter._write_register(bc, 42))
        read_task = asyncio.create_task(adapter._read_register(bc))
        await asyncio.sleep(0.05)
        assert not write_task.done()
        assert not read_task.done()

        client.connected = False
        release_lifecycle.set()
        read_result = await asyncio.wait_for(read_task, timeout=0.5)
        await asyncio.wait_for(write_task, timeout=0.5)
        await lifecycle_task

        assert read_result is None
        client.write_register.assert_not_awaited()
        client.read_holding_registers.assert_not_awaited()

        client.connected = True
        adapter._stopping = True
        assert await adapter._read_register(bc) is None
        await adapter._write_register(bc, 42)
        client.write_register.assert_not_awaited()
        client.read_holding_registers.assert_not_awaited()


class TestReloadPublishesStatus:
    """_on_bindings_reloaded publishes adapter status after reconnect."""

    async def test_reload_publishes_connected_on_success(self):
        adapter, bus = _make_tcp()
        client = _make_client(connected=True)
        new_client = _make_client(connected=True)
        adapter._client = client
        _install_client_factory(adapter, new_client)
        adapter._initial_load_done = True
        adapter._bindings = []

        await adapter._on_bindings_reloaded()

        status_events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "connected")]
        connected_events = [e for e in status_events if e.connected]
        assert connected_events, "No connected=True status published after reload reconnect"

    async def test_reload_success_clears_stale_reconnect_backoff(self):
        adapter, _ = _make_tcp()
        client = _make_client(connected=True)
        new_client = _make_client(connected=True)
        adapter._client = client
        _install_client_factory(adapter, new_client)
        adapter._bindings = []
        adapter._reconnect_ok_after = 999999.0
        adapter._initial_load_done = True

        await adapter._on_bindings_reloaded()

        assert adapter._reconnect_ok_after == 0.0

    async def test_reload_publishes_disconnected_on_failure(self):
        adapter, bus = _make_tcp()
        client = _make_client(connected=False)
        new_client = _make_client(connected=False)
        new_client.connect = AsyncMock(side_effect=OSError("refused"))
        adapter._client = client
        _install_client_factory(adapter, new_client)
        adapter._initial_load_done = True
        adapter._bindings = []

        await adapter._on_bindings_reloaded()

        status_events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "connected")]
        disconnected_events = [e for e in status_events if not e.connected]
        assert disconnected_events, "No connected=False status published after reload reconnect failure"

    async def test_reload_publishes_disconnected_when_connect_returns_but_stays_false(self):
        """connect() returns without raising but client.connected stays False (silent fail).

        P2 review: the else-branch must publish disconnected so a DEST-only instance
        does not continue to report connected while writes are silently skipped.
        """
        adapter, bus = _make_tcp()
        client = _make_client(connected=False)
        new_client = _make_client(connected=False)
        new_client.connect = AsyncMock()  # no exception — silent failure
        adapter._client = client
        _install_client_factory(adapter, new_client)
        adapter._initial_load_done = True
        adapter._bindings = []

        await adapter._on_bindings_reloaded()

        status_events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "connected")]
        disconnected_events = [e for e in status_events if not e.connected]
        assert disconnected_events, "No connected=False status published when connect() returned but client stayed disconnected"


class TestReconnectBackoff:
    """_reconnect_ok_after prevents N bindings from each firing a separate
    connect() timeout when the device is offline.
    """

    async def test_only_one_connect_attempt_per_backoff_window(self):
        """After a failed reconnect, subsequent tasks skip connect() until backoff clears.

        Uses poll_interval=10s so the backoff window (now+10s) outlasts the 0.15s test
        window, and apply_jitter=False so tasks reach the reconnect path immediately.
        With poll_interval=0.05s the backoff expires every cycle, producing one connect()
        call per cycle rather than one per backoff window.
        """
        adapter, _bus = _make_tcp()
        connect_calls = 0

        async def failing_connect():
            nonlocal connect_calls
            connect_calls += 1
            # Never sets connected=True

        client = _make_client(connected=False)
        client.connect = AsyncMock(side_effect=failing_connect)
        adapter._client = client

        long_interval_cfg = {**_HOLDING_CFG, "poll_interval": 10.0}
        binding1 = make_binding(long_interval_cfg, direction="SOURCE")
        binding2 = make_binding(long_interval_cfg, direction="SOURCE")

        t1 = asyncio.create_task(adapter._poll_loop(binding1, apply_jitter=False))
        t2 = asyncio.create_task(adapter._poll_loop(binding2, apply_jitter=False))
        await asyncio.sleep(0.15)
        t1.cancel()
        t2.cancel()
        await asyncio.gather(t1, t2, return_exceptions=True)

        assert connect_calls == 1, (
            f"Expected 1 connect() call due to backoff, got {connect_calls}. Without backoff, every binding fires its own timeout."
        )

    async def test_failed_reconnect_releases_lock_before_sleeping(self):
        """All bindings should observe backoff immediately, not wait behind sleep()."""
        adapter, bus = _make_tcp()
        connect_calls = 0

        async def failing_connect():
            nonlocal connect_calls
            connect_calls += 1

        client = _make_client(connected=False)
        client.connect = AsyncMock(side_effect=failing_connect)
        adapter._client = client

        long_interval_cfg = {**_HOLDING_CFG, "poll_interval": 10.0}
        binding1 = make_binding(long_interval_cfg, direction="SOURCE")
        binding2 = make_binding(long_interval_cfg, direction="SOURCE")

        t1 = asyncio.create_task(adapter._poll_loop(binding1, apply_jitter=False))
        t2 = asyncio.create_task(adapter._poll_loop(binding2, apply_jitter=False))
        await asyncio.sleep(0.15)
        t1.cancel()
        t2.cancel()
        await asyncio.gather(t1, t2, return_exceptions=True)

        bad_events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality") and c.args[0].quality == "bad"]
        assert connect_calls == 1
        assert len(bad_events) >= 2, (
            "Reconnect lock was held during poll_interval sleep; the second binding "
            "could not publish bad quality while the first binding was backing off."
        )

    async def test_backoff_uses_shortest_active_poll_interval(self):
        adapter, _ = _make_tcp()
        client = _make_client(connected=False)
        client.connect = AsyncMock()
        adapter._client = client

        slow_binding = make_binding({**_HOLDING_CFG, "poll_interval": 300.0}, direction="SOURCE")
        fast_binding = make_binding({**_HOLDING_CFG, "poll_interval": 1.0}, direction="SOURCE")
        adapter._bindings = [slow_binding, fast_binding]

        assert adapter._reconnect_backoff_delay(slow_binding.config["poll_interval"]) == 1.0

    async def test_backoff_skips_binding_with_invalid_config(self):
        """A binding whose config no longer validates must be skipped, not raise."""
        adapter, _ = _make_tcp()
        client = _make_client(connected=False)
        client.connect = AsyncMock()
        adapter._client = client

        fast_binding = make_binding({**_HOLDING_CFG, "poll_interval": 1.0}, direction="SOURCE")
        invalid_binding = make_binding({**_HOLDING_CFG, "poll_interval": "not-a-number"}, direction="SOURCE")
        adapter._bindings = [fast_binding, invalid_binding]

        assert adapter._reconnect_backoff_delay(fast_binding.config["poll_interval"]) == 1.0


class TestModbusTcpSharedBus:
    # shared_bus: instances on the same host:port share one I/O semaphore (PR#1045)

    async def test_shared_bus_sem_is_shared_per_endpoint(self):
        from obs.adapters.modbus_tcp.adapter import _shared_bus_sem

        s1 = _shared_bus_sem("10.9.9.1", 502)
        s2 = _shared_bus_sem("10.9.9.1", 502)
        s3 = _shared_bus_sem("10.9.9.1", 5020)
        assert s1 is s2  # same endpoint -> same semaphore
        assert s1 is not s3  # different port -> different semaphore

    async def test_shared_bus_true_shares_semaphore_across_instances(self):
        from obs.adapters.modbus_tcp.adapter import _shared_bus_sem

        cfg = {"host": "10.9.9.2", "port": 502, "timeout": 1.0, "shared_bus": True}
        a1, _ = _make_tcp(dict(cfg))
        a2, _ = _make_tcp(dict(cfg))
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await a1.connect()
            await a2.connect()
        assert a1._io_sem is a2._io_sem
        assert a1._io_sem is _shared_bus_sem("10.9.9.2", 502)

    def test_default_config_has_shared_bus_false(self):
        from obs.adapters.modbus_tcp.adapter import ModbusTcpAdapterConfig

        assert ModbusTcpAdapterConfig().shared_bus is False


# ---------------------------------------------------------------------------
# Codex review follow-ups on PR#1105 (inter_read_delay_ms)
# ---------------------------------------------------------------------------


class TestSpaceOutBus:
    """Coverage for _space_out_bus() (Codex P1, 2026-08-05 review: the delay
    helper and its branches had no dedicated tests)."""

    async def test_no_client_skips_delay(self):
        adapter, _ = _make_tcp()
        adapter._adp_cfg = ModbusTcpAdapterConfig(inter_read_delay_ms=50)
        with patch("asyncio.sleep", new=AsyncMock()) as sleep_mock:
            await adapter._space_out_bus(None)
        sleep_mock.assert_not_called()

    async def test_zero_delay_is_a_noop(self):
        adapter, _ = _make_tcp()
        adapter._adp_cfg = ModbusTcpAdapterConfig(inter_read_delay_ms=0)
        client = _make_client(connected=True)
        with patch("asyncio.sleep", new=AsyncMock()) as sleep_mock:
            await adapter._space_out_bus(client)
        sleep_mock.assert_not_called()

    async def test_positive_delay_sleeps_for_configured_duration(self):
        adapter, _ = _make_tcp()
        adapter._adp_cfg = ModbusTcpAdapterConfig(inter_read_delay_ms=250)
        client = _make_client(connected=True)
        with patch("asyncio.sleep", new=AsyncMock()) as sleep_mock:
            await adapter._space_out_bus(client)
        sleep_mock.assert_awaited_once_with(0.25)

    async def test_delay_runs_in_cleanup_even_when_body_raises(self):
        """_modbus_io_context must still invoke _space_out_bus after an exception
        raised inside the `async with` block (e.g. a pymodbus timeout)."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "inter_read_delay_ms": 10})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client

        with patch.object(adapter, "_space_out_bus", new=AsyncMock()) as spacer, pytest.raises(RuntimeError):
            async with adapter._modbus_io_context():
                raise RuntimeError("simulated transaction failure")
        spacer.assert_awaited_once_with(client)


class TestInterReadDelaySerialization:
    """Codex P2 (2026-08-04 review): when serialize_reads=False and
    shared_bus=False (_io_sem is None), inter_read_delay_ms must still
    enforce a minimum gap between bus transactions — concurrent poll tasks
    must not run their transactions back-to-back with overlapping sleeps.
    """

    async def test_delay_serializes_concurrent_calls_when_io_sem_is_none(self):
        adapter, _ = _make_tcp(
            {
                "host": "127.0.0.1",
                "port": 502,
                "timeout": 1.0,
                "serialize_reads": False,
                "shared_bus": False,
                "inter_read_delay_ms": 20,
            }
        )
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client
        assert adapter._io_sem is None  # sanity: this is the "no semaphore" path

        active = 0
        max_active = 0

        async def run_transaction():
            nonlocal active, max_active
            async with adapter._modbus_io_context():
                active += 1
                max_active = max(max_active, active)
                await asyncio.sleep(0.01)
                active -= 1

        await asyncio.gather(run_transaction(), run_transaction())

        assert max_active == 1, "transactions overlapped even though inter_read_delay_ms > 0"

    async def test_zero_delay_leaves_full_concurrency_when_io_sem_is_none(self):
        """Regression guard: without a configured delay, the no-semaphore path
        must keep its original unlimited concurrency (no serialization cost)."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "serialize_reads": False, "shared_bus": False})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client
        assert adapter._adp_cfg.inter_read_delay_ms == 0

        active = 0
        max_active = 0
        both_entered = asyncio.Event()

        async def run_transaction():
            nonlocal active, max_active
            async with adapter._modbus_io_context():
                active += 1
                max_active = max(max_active, active)
                if active == 2:
                    both_entered.set()
                await asyncio.wait_for(both_entered.wait(), timeout=1.0)
                active -= 1

        await asyncio.gather(run_transaction(), run_transaction())

        assert max_active == 2, "expected both transactions to run concurrently when no delay is configured"


class TestSpaceOutBusCancellation:
    """Codex P2 (2026-08-11 review): a disconnect / binding reload that cancels
    a poller mid-transaction must not stall on the inter-read turnaround sleep."""

    async def test_cancellation_skips_turnaround_sleep(self):
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "inter_read_delay_ms": 5000})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client

        started = asyncio.Event()

        async def blocked_transaction():
            async with adapter._modbus_io_context():
                started.set()
                await asyncio.Event().wait()  # block until cancelled

        with patch("asyncio.sleep", new=AsyncMock()) as sleep_mock:
            task = asyncio.create_task(blocked_transaction())
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        # A cancelled poller must not wait out the 5 s turnaround delay.
        sleep_mock.assert_not_awaited()

    async def test_ordinary_failure_still_delays(self):
        """The cancellation skip must not disable the delay for a normal
        transaction failure (pymodbus timeout / socket error)."""
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "inter_read_delay_ms": 40})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client

        with patch("asyncio.sleep", new=AsyncMock()) as sleep_mock, pytest.raises(RuntimeError):
            async with adapter._modbus_io_context():
                raise RuntimeError("simulated transaction failure")
        sleep_mock.assert_awaited_once_with(0.04)


class TestSharedEndpointDelayPolicy:
    """Codex P2 (2026-08-11 review): one inter-read delay policy must hold across
    all instances sharing a host:port, so a zero-delay sibling cannot release the
    shared bus without the configured turnaround gap."""

    async def _connect(self, adapter):
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client
        return client

    async def test_shared_endpoint_adopts_largest_sibling_delay(self):
        from obs.adapters.modbus_tcp.adapter import _SHARED_BUS_DELAYS

        host, port = "10.9.9.7", 502
        _SHARED_BUS_DELAYS.pop((host, port), None)
        base = {"host": host, "port": port, "timeout": 1.0, "shared_bus": True}
        a_delayed, _ = _make_tcp({**base, "inter_read_delay_ms": 200})
        a_zero, _ = _make_tcp({**base, "inter_read_delay_ms": 0})
        await self._connect(a_delayed)
        await self._connect(a_zero)

        assert _SHARED_BUS_DELAYS[(host, port)] == 200
        # both instances — including the zero-delay one — enforce 200 ms
        assert a_delayed._effective_delay() == 200
        assert a_zero._effective_delay() == 200

    async def test_zero_delay_sibling_spaces_out_by_endpoint_delay(self):
        from obs.adapters.modbus_tcp.adapter import _SHARED_BUS_DELAYS

        host, port = "10.9.9.8", 502
        _SHARED_BUS_DELAYS.pop((host, port), None)
        base = {"host": host, "port": port, "timeout": 1.0, "shared_bus": True}
        a_delayed, _ = _make_tcp({**base, "inter_read_delay_ms": 200})
        a_zero, _ = _make_tcp({**base, "inter_read_delay_ms": 0})
        await self._connect(a_delayed)
        client = await self._connect(a_zero)

        with patch("asyncio.sleep", new=AsyncMock()) as sleep_mock:
            await a_zero._space_out_bus(client)
        # the zero-delay sibling now honours the endpoint-wide 200 ms gap
        sleep_mock.assert_awaited_once_with(0.2)

    async def test_non_shared_instance_uses_own_delay(self):
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": 502, "timeout": 1.0, "shared_bus": False, "inter_read_delay_ms": 30})
        await self._connect(adapter)
        assert adapter._shared_bus_key is None
        assert adapter._effective_delay() == 30

    async def test_disconnect_drops_stale_endpoint_delay(self):
        """Codex P2 (2026-08-25): a high-delay instance that disconnects must stop
        throttling the endpoint, so a zero-delay replacement sees no turnaround gap."""
        from obs.adapters.modbus_tcp.adapter import _SHARED_BUS_DELAYS, _SHARED_BUS_MEMBERS

        host, port = "10.9.9.9", 502
        _SHARED_BUS_DELAYS.pop((host, port), None)
        _SHARED_BUS_MEMBERS.pop((host, port), None)
        base = {"host": host, "port": port, "timeout": 1.0, "shared_bus": True}

        old, _ = _make_tcp({**base, "inter_read_delay_ms": 5000})
        await self._connect(old)
        assert _SHARED_BUS_DELAYS[(host, port)] == 5000

        await old.disconnect()

        replacement, _ = _make_tcp({**base, "inter_read_delay_ms": 0})
        await self._connect(replacement)
        # the stale 5000 ms throttle must be gone
        assert replacement._effective_delay() == 0
        assert _SHARED_BUS_DELAYS.get((host, port)) == 0

    async def test_last_disconnect_removes_endpoint_entirely(self):
        from obs.adapters.modbus_tcp.adapter import _SHARED_BUS_DELAYS, _SHARED_BUS_MEMBERS

        host, port = "10.9.9.10", 502
        _SHARED_BUS_DELAYS.pop((host, port), None)
        _SHARED_BUS_MEMBERS.pop((host, port), None)
        base = {"host": host, "port": port, "timeout": 1.0, "shared_bus": True, "inter_read_delay_ms": 100}

        a, _ = _make_tcp(base)
        b, _ = _make_tcp(base)
        await self._connect(a)
        await self._connect(b)
        assert _SHARED_BUS_DELAYS[(host, port)] == 100

        await a.disconnect()
        assert _SHARED_BUS_DELAYS[(host, port)] == 100  # one sibling left
        await b.disconnect()
        assert (host, port) not in _SHARED_BUS_DELAYS  # last gone -> dropped
        assert (host, port) not in _SHARED_BUS_MEMBERS


class TestSharedBusAcquireTimeout:
    """A wedged cross-instance shared_bus semaphore must not block reads forever:
    the acquire is bounded and a timeout skips the read (yield None) with a
    warning, instead of hanging silently. Writes are never dropped: they wait
    for the bus unbounded."""

    def test_default_timeout_is_30s(self):
        assert ModbusTcpAdapterConfig().shared_bus_acquire_timeout_s == 30.0

    async def _connect_shared(self, host, timeout_s):
        adapter, _ = _make_tcp({"host": host, "port": 502, "timeout": 1.0, "shared_bus": True, "shared_bus_acquire_timeout_s": timeout_s})
        client = _make_client(connected=True)
        fake_mod = MagicMock()
        fake_mod.AsyncModbusTcpClient = MagicMock(return_value=client)
        with patch.dict("sys.modules", {"pymodbus.client": fake_mod}):
            await adapter.connect()
        adapter._client = client
        return adapter, client

    async def test_timeout_skips_transaction_when_semaphore_held(self):
        adapter, _ = await self._connect_shared("10.9.9.20", 0.2)
        assert adapter._shared_bus_key == ("10.9.9.20", 502)
        # Simulate a sibling holding the shared bus and never releasing it.
        await adapter._io_sem.acquire()
        try:
            async with adapter._modbus_io_context() as client:
                assert client is None  # acquire timed out -> transaction skipped
        finally:
            adapter._io_sem.release()

    async def test_acquires_and_yields_client_when_free(self):
        adapter, client = await self._connect_shared("10.9.9.21", 0.2)
        async with adapter._modbus_io_context() as c:
            assert c is client  # free semaphore -> normal transaction
        # semaphore released again after the context
        assert adapter._io_sem.locked() is False

    @staticmethod
    def _release_later(sem, delay):
        async def _release():
            await asyncio.sleep(delay)
            sem.release()

        return asyncio.create_task(_release())

    async def test_zero_timeout_disables_bounding(self):
        """With shared_bus_acquire_timeout_s=0 a read waits for a held bus
        (unbounded) instead of timing out immediately."""
        adapter, client = await self._connect_shared("10.9.9.22", 0.0)
        await adapter._io_sem.acquire()
        releaser = self._release_later(adapter._io_sem, 0.3)
        async with adapter._modbus_io_context() as c:
            assert c is client  # waited for the release, not skipped
        await releaser

    async def test_read_timeout_skips_and_warns(self, caplog):
        adapter, client = await self._connect_shared("10.9.9.23", 0.2)
        await adapter._io_sem.acquire()
        try:
            with caplog.at_level(logging.WARNING, logger="obs.adapters.modbus_tcp.adapter"):
                result = await adapter._read_register(ModbusBindingConfig(**_HOLDING_CFG))
        finally:
            adapter._io_sem.release()
        assert result is None
        client.read_holding_registers.assert_not_awaited()
        assert "no transaction completed for 0.2s" in caplog.text

    async def test_write_waits_for_busy_shared_bus(self):
        """A write queued behind a busy shared bus is delivered once the bus
        frees up, even past the acquire timeout (it must not be dropped)."""
        adapter, client = await self._connect_shared("10.9.9.24", 0.2)
        await adapter._io_sem.acquire()
        releaser = self._release_later(adapter._io_sem, 0.5)  # longer than the 0.2 s timeout
        await adapter.write(make_binding(_HOLDING_CFG, direction="DEST"), 42)
        await releaser
        client.write_register.assert_awaited_once()

    async def test_moving_queue_longer_than_timeout_is_not_a_wedge(self, caplog):
        """starwarsfan F1: a read queued behind several sibling transactions waits
        longer than shared_bus_acquire_timeout_s in total, but the bus keeps making
        progress, so the read must still run instead of being skipped as a wedge."""
        reader, client = await self._connect_shared("10.9.9.25", 0.3)
        sibling, _ = await self._connect_shared("10.9.9.25", 0.3)
        assert reader._io_sem is sibling._io_sem

        async def sibling_transaction():
            async with sibling._modbus_io_context(bounded=False):
                await asyncio.sleep(0.1)  # each one completes well within the timeout

        # Six transactions ahead of the read: 0.6 s of queue, twice the 0.3 s bound.
        queued = [asyncio.create_task(sibling_transaction()) for _ in range(6)]
        for _ in range(3):
            await asyncio.sleep(0)
        with caplog.at_level(logging.WARNING, logger="obs.adapters.modbus_tcp.adapter"):
            async with reader._modbus_io_context() as c:
                assert c is client  # waited through the moving queue, not skipped
        await asyncio.gather(*queued)
        assert "no transaction completed" not in caplog.text

    async def test_read_keeps_its_queue_place_behind_rejoining_pollers(self):
        """starwarsfan F1 (reopened): sibling pollers rejoin the shared bus queue as
        soon as they finish, so the queue ahead of a read stays longer than the
        bound. A read that gave up its waiter slot on every timeout would rejoin
        at the tail forever and starve silently; it must keep its place and run."""
        # The bound has to outlast scheduler stalls of a loaded CI runner (coverage
        # tracing, GC): with 0.3 s / 0.1 s a single stall above 0.3 s between two
        # completions made the read give up and yield None. Every timing below is
        # scaled by 3, so the queue ahead of the read still exceeds the bound.
        reader, client = await self._connect_shared("10.9.9.27", 1.0)
        sibling, _ = await self._connect_shared("10.9.9.27", 1.0)
        stop = asyncio.Event()

        async def poller():
            # Unbounded transactions never drop their waiter slot, so whoever leaves
            # the queue on a timeout always rejoins behind all of them.
            while not stop.is_set():
                async with sibling._modbus_io_context(bounded=False):
                    await asyncio.sleep(0.3)

        # Eight pollers keep ~2.4 s of transactions queued ahead of the read (bound 1.0 s).
        pollers = [asyncio.create_task(poller()) for _ in range(8)]
        await asyncio.sleep(0.05)
        try:

            async def read():
                async with reader._modbus_io_context() as c:
                    return c

            # With a fixed queue place the read runs after ~2.4 s; a read that rejoins
            # the tail on every timeout never gets there.
            assert await asyncio.wait_for(read(), timeout=6.0) is client
        finally:
            stop.set()
            await asyncio.gather(*pollers)

    async def test_cancelled_waiting_read_does_not_leak_the_semaphore(self):
        """A read cancelled while queued (disconnect / binding reload) leaves the
        queue cleanly: once the holder releases, the bus is free again."""
        adapter, _ = await self._connect_shared("10.9.9.29", 5.0)
        await adapter._io_sem.acquire()

        async def read():
            async with adapter._modbus_io_context():
                pass

        task = asyncio.create_task(read())
        await asyncio.sleep(0.05)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        adapter._io_sem.release()
        await asyncio.sleep(0)
        assert adapter._io_sem.locked() is False

    async def test_caller_cancel_while_abandoning_a_wedged_wait_propagates(self):
        """starwarsfan F3: a disconnect()/reload that cancels the poll task while it
        abandons the acquire on a wedged bus must not be swallowed, or the poller
        outlives disconnect() and reconnects the client."""
        adapter, _ = await self._connect_shared("10.9.9.30", 0.2)
        await adapter._io_sem.acquire()  # wedged holder
        original = adapter._abandon_acquire

        async def cancel_then_abandon(acquire, **kwargs):
            asyncio.current_task().cancel()  # lands exactly in the abandon window
            return await original(acquire, **kwargs)

        adapter._abandon_acquire = cancel_then_abandon
        try:
            with pytest.raises(asyncio.CancelledError):
                await adapter._acquire_shared_bus(0.2)
            asyncio.current_task().uncancel()  # the test task itself goes on
        finally:
            adapter._io_sem.release()
        await asyncio.sleep(0)
        assert adapter._io_sem.locked() is False

    async def test_abandon_after_permit_was_granted(self):
        """A permit granted while the wait is being abandoned is kept for the read
        (keep_if_granted) or released, never leaked."""
        adapter, _ = await self._connect_shared("10.9.9.31", 0.2)
        for keep in (True, False):
            acquire = asyncio.ensure_future(adapter._io_sem.acquire())
            await asyncio.sleep(0)  # free bus: the permit is granted right away
            assert await adapter._abandon_acquire(acquire, keep_if_granted=keep) is False
            assert adapter._io_sem.locked() is keep
            if keep:
                adapter._io_sem.release()

    async def test_caller_cancel_after_permit_was_granted_releases_it(self):
        """If the poll task is cancelled while abandoning and the permit had already
        been granted, the permit is released and the cancellation propagates."""
        adapter, _ = await self._connect_shared("10.9.9.32", 0.2)
        acquire = asyncio.ensure_future(adapter._io_sem.acquire())
        await asyncio.sleep(0)
        asyncio.current_task().cancel()
        with pytest.raises(asyncio.CancelledError):
            await adapter._abandon_acquire(acquire, keep_if_granted=True)
        asyncio.current_task().uncancel()  # the test task itself goes on
        assert adapter._io_sem.locked() is False

    async def test_wedge_timeout_does_not_leak_the_semaphore(self):
        """Giving up on a stalled bus must not leave a permit acquired on its behalf:
        once the holder releases, the bus is free again."""
        adapter, _ = await self._connect_shared("10.9.9.28", 0.2)
        await adapter._io_sem.acquire()
        async with adapter._modbus_io_context() as c:
            assert c is None
        adapter._io_sem.release()
        await asyncio.sleep(0)
        assert adapter._io_sem.locked() is False

    async def test_stalled_bus_still_times_out_after_earlier_progress(self):
        """Progress recorded long before the read started waiting does not extend
        the bound: a bus that stalls now still times out after the timeout."""
        from obs.adapters.modbus_tcp.adapter import _SHARED_BUS_PROGRESS

        adapter, _ = await self._connect_shared("10.9.9.26", 0.2)
        _SHARED_BUS_PROGRESS[adapter._shared_bus_key] = time.monotonic() - 100
        await adapter._io_sem.acquire()
        try:
            started = time.monotonic()
            async with adapter._modbus_io_context() as c:
                assert c is None
            assert 0.15 <= time.monotonic() - started < 1.0
        finally:
            adapter._io_sem.release()


# ---------------------------------------------------------------------------
# Wedged gateway recovery (#1136): swallowed cancellation, bounded drain,
# socket keepalive
# ---------------------------------------------------------------------------


async def _read_that_swallows_cancel(*_args, **_kwargs):
    """Mimics pymodbus 3.15: a cancel while awaiting the response is re-raised as
    ModbusIOException("Request cancelled outside library.")."""
    from pymodbus.exceptions import ModbusIOException

    try:
        await asyncio.sleep(100)
    except asyncio.CancelledError as exc:
        raise ModbusIOException("Request cancelled outside library.") from exc


class TestPollLoopHonoursSwallowedCancel:
    async def test_poll_loop_returns_when_cancel_is_converted_to_modbus_io_exception(self):
        adapter, bus = _make_tcp()
        adapter._client = _make_client()
        adapter._client.read_holding_registers = AsyncMock(side_effect=_read_that_swallows_cancel)
        binding = make_binding(_HOLDING_CFG, direction="SOURCE")

        task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
        await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.wait_for(task, timeout=1.0)

        assert task.done()
        bad = [c.args[0] for c in bus.publish.call_args_list if getattr(c.args[0], "quality", None) == "bad"]
        assert bad == []

    async def test_poll_error_without_cancel_publishes_bad_and_keeps_polling(self):
        adapter, bus = _make_tcp()
        adapter._client = _make_client()
        adapter._client.read_holding_registers = AsyncMock(side_effect=RuntimeError("boom"))
        binding = make_binding(_HOLDING_CFG, direction="SOURCE")

        task = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
        await asyncio.sleep(0.12)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

        bad = [c.args[0] for c in bus.publish.call_args_list if getattr(c.args[0], "quality", None) == "bad"]
        assert len(bad) >= 2


class TestDrainPollTasks:
    @pytest.fixture
    def short_drain(self, monkeypatch):
        monkeypatch.setattr("obs.adapters.modbus_tcp.adapter._DRAIN_TIMEOUT_S", 0.05)
        monkeypatch.setattr("obs.adapters.modbus_tcp.adapter._FORCE_CLOSE_GRACE_S", 0.05)

    async def test_prompt_cancel_does_not_force_close(self, short_drain):
        adapter, _ = _make_tcp()
        client = _make_client()
        adapter._client = client
        task = asyncio.create_task(asyncio.sleep(100))
        adapter._poll_tasks.append(task)
        await asyncio.sleep(0)

        await adapter._drain_poll_tasks()

        assert task.cancelled()
        client.close.assert_not_called()
        assert adapter._poll_tasks == []

    async def test_stuck_task_is_freed_by_force_closing_the_client(self, short_drain, caplog):
        adapter, _ = _make_tcp()
        released = asyncio.Event()
        client = _make_client()
        client.close = MagicMock(side_effect=released.set)
        adapter._client = client

        async def read_freed_only_by_close():
            while not released.is_set():
                with contextlib.suppress(asyncio.CancelledError):
                    await released.wait()

        task = asyncio.create_task(read_freed_only_by_close())
        adapter._poll_tasks.append(task)
        await asyncio.sleep(0)

        with caplog.at_level("WARNING", logger="obs.adapters.modbus_tcp.adapter"):
            await adapter._drain_poll_tasks()

        client.close.assert_called_once()
        assert task.done()
        assert "force-closing client" in caplog.text
        assert "still running after force-close" not in caplog.text
        assert adapter._poll_tasks == []

    async def test_task_still_running_after_force_close_is_logged(self, short_drain, caplog):
        adapter, _ = _make_tcp()
        client = _make_client()
        client.close = MagicMock(side_effect=OSError("close failed"))
        adapter._client = client
        released = asyncio.Event()

        async def never_freed():
            while not released.is_set():
                with contextlib.suppress(asyncio.CancelledError):
                    await released.wait()

        task = asyncio.create_task(never_freed())
        adapter._poll_tasks.append(task)
        await asyncio.sleep(0)

        with caplog.at_level("DEBUG", logger="obs.adapters.modbus_tcp.adapter"):
            await adapter._drain_poll_tasks()

        assert "force-close during drain failed" in caplog.text
        assert "still running after force-close" in caplog.text
        assert adapter._poll_tasks == []
        released.set()
        await asyncio.wait_for(task, timeout=1.0)

    async def test_stuck_task_without_client_skips_force_close(self, short_drain, caplog):
        adapter, _ = _make_tcp()
        adapter._client = None
        released = asyncio.Event()

        async def never_freed():
            while not released.is_set():
                with contextlib.suppress(asyncio.CancelledError):
                    await released.wait()

        task = asyncio.create_task(never_freed())
        adapter._poll_tasks.append(task)
        await asyncio.sleep(0)

        with caplog.at_level("DEBUG", logger="obs.adapters.modbus_tcp.adapter"):
            await adapter._drain_poll_tasks()

        assert "force-close during drain failed" not in caplog.text
        assert "still running after force-close" in caplog.text
        released.set()
        await asyncio.wait_for(task, timeout=1.0)

    async def test_caller_cancel_cancels_poll_tasks_again_and_propagates(self):
        adapter, _ = _make_tcp()
        adapter._client = _make_client()

        async def swallows_first_cancel():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.sleep(100)
            await asyncio.sleep(100)

        poll = asyncio.create_task(swallows_first_cancel())
        adapter._poll_tasks.append(poll)
        await asyncio.sleep(0)

        drain = asyncio.create_task(adapter._drain_poll_tasks())
        await asyncio.sleep(0.02)
        drain.cancel()
        with pytest.raises(asyncio.CancelledError):
            await drain
        await asyncio.sleep(0)

        assert poll.cancelled()
        assert adapter._poll_tasks == []

    async def test_poll_task_exception_is_retrieved_not_raised(self):
        adapter, _ = _make_tcp()
        adapter._client = _make_client()

        async def fails_on_cancel():
            try:
                await asyncio.sleep(100)
            except asyncio.CancelledError:
                raise RuntimeError("teardown failed") from None

        task = asyncio.create_task(fails_on_cancel())
        adapter._poll_tasks.append(task)
        await asyncio.sleep(0)

        await adapter._drain_poll_tasks()

        assert isinstance(task.exception(), RuntimeError)
        assert adapter._poll_tasks == []


def _client_with_socket(sock):
    client = _make_client()
    client.ctx.transport.get_extra_info = MagicMock(return_value=sock)
    return client


class TestSocketKeepalive:
    @pytest.fixture
    def tcp_opts(self, monkeypatch):
        """Deterministic platform: TCP_KEEPIDLE present, TCP_USER_TIMEOUT absent."""
        import socket

        monkeypatch.setattr(socket, "TCP_KEEPIDLE", 4, raising=False)
        monkeypatch.delattr(socket, "TCP_USER_TIMEOUT", raising=False)

    async def test_applies_supported_options_and_skips_missing_ones(self, tcp_opts):
        import socket

        adapter, _ = _make_tcp()
        sock = MagicMock()
        adapter._client = _client_with_socket(sock)

        adapter._apply_socket_keepalive()

        calls = sock.setsockopt.call_args_list
        assert calls[0].args == (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        assert ((socket.IPPROTO_TCP, 4, 10)) in [c.args for c in calls]
        assert all(c.args[2] != 15000 for c in calls)  # TCP_USER_TIMEOUT skipped

    async def test_same_socket_is_configured_once(self, tcp_opts):
        adapter, _ = _make_tcp()
        sock = MagicMock()
        adapter._client = _client_with_socket(sock)

        adapter._apply_socket_keepalive()
        count = sock.setsockopt.call_count
        adapter._apply_socket_keepalive()

        assert sock.setsockopt.call_count == count

    async def test_new_socket_after_reconnect_is_configured(self, tcp_opts):
        adapter, _ = _make_tcp()
        first, second = MagicMock(), MagicMock()
        adapter._client = _client_with_socket(first)
        adapter._apply_socket_keepalive()

        adapter._client.ctx.transport.get_extra_info.return_value = second
        adapter._apply_socket_keepalive()

        second.setsockopt.assert_called()

    async def test_no_client_is_a_no_op(self):
        adapter, _ = _make_tcp()
        adapter._client = None

        adapter._apply_socket_keepalive()

        assert adapter._keepalive_sock is None

    async def test_transport_lookup_failure_is_a_no_op(self):
        adapter, _ = _make_tcp()
        client = _make_client()
        client.ctx.transport.get_extra_info = MagicMock(side_effect=RuntimeError("closed"))
        adapter._client = client

        adapter._apply_socket_keepalive()

        assert adapter._keepalive_sock is None

    async def test_setsockopt_failure_never_raises(self, caplog):
        adapter, _ = _make_tcp()
        sock = MagicMock()
        sock.setsockopt.side_effect = OSError("not supported")
        adapter._client = _client_with_socket(sock)

        with caplog.at_level("DEBUG", logger="obs.adapters.modbus_tcp.adapter"):
            adapter._apply_socket_keepalive()

        assert "keepalive setsockopt failed" in caplog.text

    async def test_client_ready_configures_the_current_socket(self):
        adapter, _ = _make_tcp()
        sock = MagicMock()
        adapter._client = _client_with_socket(sock)

        assert adapter._client_ready() is True
        sock.setsockopt.assert_called()

    async def test_client_not_ready_skips_keepalive(self):
        adapter, _ = _make_tcp()
        sock = MagicMock()
        adapter._client = _client_with_socket(sock)
        adapter._stopping = True

        assert adapter._client_ready() is False
        sock.setsockopt.assert_not_called()


class TestRealPymodbusWedgedGateway:
    """Real pymodbus client against a local gateway that accepts but never answers."""

    @contextlib.asynccontextmanager
    async def _gateway(self, *, drop_first_after: float | None = None):
        """Started inside the test so it runs on the test's own event loop."""
        writers: list = []  # hold the writers, otherwise GC closes the gateway side

        async def handler(_reader, writer):
            writers.append(writer)
            if drop_first_after is not None and len(writers) == 1:
                await asyncio.sleep(drop_first_after)
                writer.close()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        try:
            yield server.sockets[0].getsockname()[1], writers
        finally:
            server.close()
            for w in writers:
                w.close()

    async def _connected_adapter(self, port):
        adapter, _ = _make_tcp({"host": "127.0.0.1", "port": port, "timeout": 30})
        adapter._publish_status = AsyncMock()
        await adapter.connect()
        assert adapter._client.connected
        return adapter

    async def test_disconnect_with_poll_awaiting_response_returns_promptly(self):
        async with self._gateway() as (port, writers):
            adapter = await self._connected_adapter(port)
            binding = make_binding({**_HOLDING_CFG, "poll_interval": 1.0}, direction="SOURCE")
            poll = asyncio.create_task(adapter._poll_loop(binding, apply_jitter=False))
            adapter._poll_tasks.append(poll)
            await asyncio.sleep(0.2)  # the read is now waiting for a response
            assert len(writers) == 1

            await asyncio.wait_for(adapter.disconnect(), timeout=2.0)

            assert poll.done()

    async def test_socket_from_pymodbus_auto_reconnect_gets_keepalive(self):
        import socket

        async with self._gateway(drop_first_after=0.3) as (port, writers):
            adapter = await self._connected_adapter(port)
            for _ in range(40):  # gateway drops the first connection, pymodbus reconnects itself
                await asyncio.sleep(0.05)
                if len(writers) >= 2 and adapter._client.connected:
                    break
            assert len(writers) >= 2

            assert adapter._client_ready()

            sock = adapter._client.ctx.transport.get_extra_info("socket")
            assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) != 0
            adapter._client.close()

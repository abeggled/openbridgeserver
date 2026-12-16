"""Modbus text registers: ``data_format: "string"`` (#1548).

Decoder, binding validation and the TCP/RTU read paths. The API validation is
covered end-to-end in ``tests/integration/test_bindings_api.py`` and
``tests/integration/test_config_api.py``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from obs.adapters.modbus_base import (
    ModbusBindingConfig,
    decode_registers,
    decode_string,
    encode_value,
    register_count,
    validate_binding_data_type,
    validate_binding_direction,
)
from obs.adapters.modbus_rtu.adapter import ModbusRtuAdapter
from obs.adapters.modbus_tcp.adapter import ModbusTcpAdapter
from tests.adapters.conftest import make_binding

# "SH20T" big-endian, NUL-padded: the example from the issue.
_SH20T = [0x5348, 0x3230, 0x5400]

_STRING_CFG = {
    "unit_id": 1,
    "register_type": "input",
    "address": 4989,
    "count": 3,
    "data_format": "string",
    "poll_interval": 0.05,
}

_TCP_CFG = {"host": "127.0.0.1", "port": 502}
_RTU_CFG = {"port": "/dev/ttyUSB0"}


def _client(registers):
    response = MagicMock()
    response.isError.return_value = False
    response.registers = registers
    client = MagicMock()
    client.connected = True
    client.read_holding_registers = AsyncMock(return_value=response)
    client.read_input_registers = AsyncMock(return_value=response)
    client.write_register = AsyncMock()
    client.write_registers = AsyncMock()
    return client


def _adapter(cls, registers):
    bus = MagicMock()
    bus.publish = AsyncMock()
    adapter = cls(bus, _TCP_CFG if cls is ModbusTcpAdapter else _RTU_CFG)
    adapter._client = _client(registers)
    return adapter, bus


# ---------------------------------------------------------------------------
# Decoder
# ---------------------------------------------------------------------------


class TestDecodeString:
    def test_issue_example_big_endian_with_nul_padding(self):
        assert decode_string(_SH20T, 3) == "SH20T"

    def test_little_byte_order_swaps_the_bytes_of_each_register(self):
        assert decode_string([0x4853, 0x3032, 0x0054], 3, byte_order="little") == "SH20T"

    def test_little_word_order_reads_registers_in_descending_address_order(self):
        assert decode_string([0x5400, 0x3230, 0x5348], 3, word_order="little") == "SH20T"

    def test_text_without_nul_fills_the_whole_block(self):
        assert decode_string([0x4142, 0x4344], 2) == "ABCD"

    def test_text_ends_at_the_first_nul(self):
        """NUL termination: what follows the terminator is not part of the text."""
        assert decode_string([0x4142, 0x00FF, 0xFFFF], 3) == "AB"

    def test_spaces_and_leading_zeros_are_kept(self):
        # " 007 " + NUL
        assert decode_string([0x2030, 0x3037, 0x2000], 3) == " 007 "

    def test_all_nul_block_is_the_empty_text(self):
        assert decode_string([0, 0], 2) == ""

    def test_only_the_configured_count_is_decoded(self):
        assert decode_string([0x4142, 0x4344], 1) == "AB"

    def test_too_short_block_raises(self):
        with pytest.raises(ValueError, match="too short"):
            decode_string([0x5348], 3)

    @pytest.mark.parametrize("register", [0x41E4, 0x4109, 0x417F], ids=["non-ascii", "control", "delete"])
    def test_byte_outside_printable_ascii_raises(self, register):
        with pytest.raises(ValueError, match="printable ASCII"):
            decode_string([register], 1)

    def test_decode_registers_dispatches_string_and_ignores_scale(self):
        assert decode_registers(_SH20T, "string", scale_factor=0.1, count=3) == "SH20T"


class TestRegisterCountString:
    def test_string_reads_count_registers(self):
        assert register_count("string", 17) == 17

    @pytest.mark.parametrize(("data_format", "expected"), [("uint16", 1), ("float32", 2), ("int64", 4)])
    def test_numeric_formats_keep_their_length_whatever_count_says(self, data_format, expected):
        assert register_count(data_format, 10) == expected


def test_encode_value_refuses_text():
    with pytest.raises(ValueError, match="read-only"):
        encode_value("SH20T", "string")


# ---------------------------------------------------------------------------
# Binding validation
# ---------------------------------------------------------------------------


class TestStringBindingConfig:
    @pytest.mark.parametrize("register_type", ["holding", "input"])
    def test_holding_and_input_registers_are_accepted(self, register_type):
        bc = ModbusBindingConfig(**{**_STRING_CFG, "register_type": register_type})
        assert bc.data_format == "string"

    @pytest.mark.parametrize("register_type", ["coil", "discrete_input"])
    def test_bit_registers_are_rejected(self, register_type):
        with pytest.raises(ValidationError, match="Holding- und Input-Register"):
            ModbusBindingConfig(**{**_STRING_CFG, "register_type": register_type})

    @pytest.mark.parametrize("count", [1, 125])
    def test_count_bounds_are_accepted(self, count):
        assert ModbusBindingConfig(**{**_STRING_CFG, "address": 0, "count": count}).count == count

    @pytest.mark.parametrize("count", [0, 126])
    def test_count_outside_bounds_is_rejected(self, count):
        with pytest.raises(ValidationError, match="zwischen 1 und 125"):
            ModbusBindingConfig(**{**_STRING_CFG, "count": count})

    def test_block_ending_at_the_last_address_is_accepted(self):
        assert ModbusBindingConfig(**{**_STRING_CFG, "address": 65533, "count": 3}).address == 65533

    @pytest.mark.parametrize(("address", "count"), [(65534, 3), (-1, 1)])
    def test_block_outside_the_address_space_is_rejected(self, address, count):
        with pytest.raises(ValidationError, match="Adressbereich"):
            ModbusBindingConfig(**{**_STRING_CFG, "address": address, "count": count})

    def test_numeric_formats_do_not_check_count(self):
        """Regression: a stored numeric binding with any count stays valid."""
        assert ModbusBindingConfig(register_type="coil", data_format="uint16", count=500).count == 500


class TestStringBindingHooks:
    def test_string_binding_reads(self):
        validate_binding_direction(ModbusBindingConfig(**_STRING_CFG), "SOURCE")

    @pytest.mark.parametrize("direction", ["DEST", "BOTH"])
    def test_string_binding_does_not_write(self, direction):
        with pytest.raises(ValueError, match="nur die Richtung SOURCE"):
            validate_binding_direction(ModbusBindingConfig(**_STRING_CFG), direction)

    def test_numeric_binding_writes(self):
        validate_binding_direction(ModbusBindingConfig(data_format="uint16"), "DEST")

    def test_string_binding_feeds_a_string_object(self):
        validate_binding_data_type(ModbusBindingConfig(**_STRING_CFG), "STRING")

    def test_string_binding_refuses_another_object_type(self):
        with pytest.raises(ValueError, match="Typ STRING, nicht INTEGER"):
            validate_binding_data_type(ModbusBindingConfig(**_STRING_CFG), "INTEGER")

    def test_numeric_binding_feeds_any_object_type(self):
        validate_binding_data_type(ModbusBindingConfig(data_format="uint16"), "STRING")

    @pytest.mark.parametrize("cls", [ModbusTcpAdapter, ModbusRtuAdapter])
    def test_both_adapters_expose_the_hooks(self, cls):
        assert cls.validate_binding_direction is validate_binding_direction
        assert cls.validate_binding_data_type is validate_binding_data_type


# ---------------------------------------------------------------------------
# TCP and RTU read paths
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cls", [ModbusTcpAdapter, ModbusRtuAdapter])
class TestReadPaths:
    async def test_reads_the_text_block_in_one_request(self, cls):
        adapter, _ = _adapter(cls, _SH20T)

        assert await adapter._read_register(ModbusBindingConfig(**_STRING_CFG)) == "SH20T"

        adapter._client.read_input_registers.assert_awaited_once()
        assert adapter._client.read_input_registers.await_args.args[:2] == (4989, 3)

    async def test_holding_register_text(self, cls):
        adapter, _ = _adapter(cls, _SH20T)

        assert await adapter._read_register(ModbusBindingConfig(**{**_STRING_CFG, "register_type": "holding"})) == "SH20T"
        assert adapter._client.read_holding_registers.await_args.args[:2] == (4989, 3)

    async def test_numeric_format_keeps_its_register_count(self, cls):
        """Regression: count does not change the length of a numeric read."""
        adapter, _ = _adapter(cls, [0x1234, 0x5678])

        bc = ModbusBindingConfig(register_type="holding", address=7, count=10, data_format="uint32")
        assert await adapter._read_register(bc) == 0x12345678
        assert adapter._client.read_holding_registers.await_args.args[:2] == (7, 2)

    async def test_short_block_is_published_with_bad_quality(self, cls):
        adapter, bus = _adapter(cls, [0x5348])
        binding = make_binding(_STRING_CFG, direction="SOURCE")

        kwargs = {"apply_jitter": False} if cls is ModbusTcpAdapter else {}
        task = asyncio.create_task(adapter._poll_loop(binding, **kwargs))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        assert events
        assert all(e.quality == "bad" and e.value is None for e in events)

    async def test_text_is_published_with_good_quality(self, cls):
        adapter, bus = _adapter(cls, _SH20T)
        binding = make_binding(_STRING_CFG, direction="SOURCE")

        kwargs = {"apply_jitter": False} if cls is ModbusTcpAdapter else {}
        task = asyncio.create_task(adapter._poll_loop(binding, **kwargs))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        events = [c.args[0] for c in bus.publish.call_args_list if hasattr(c.args[0], "quality")]
        assert events[0].quality == "good"
        assert events[0].value == "SH20T"

    async def test_write_sends_no_request(self, cls):
        """A stored text binding with a write direction never writes to the device."""
        adapter, _ = _adapter(cls, _SH20T)
        binding = make_binding({**_STRING_CFG, "register_type": "holding"}, direction="BOTH")

        await adapter.write(binding, "SH20T")

        adapter._client.write_register.assert_not_awaited()
        adapter._client.write_registers.assert_not_awaited()

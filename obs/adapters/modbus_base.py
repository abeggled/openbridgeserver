"""Modbus Shared Logic — Phase 3

Gemeinsame Datenformate und Hilfsklassen für TCP- und RTU-Adapter.
"""

from __future__ import annotations

import struct
from typing import Any, Literal

from pydantic import BaseModel, model_validator

# ---------------------------------------------------------------------------
# Binding Config (shared TCP + RTU)
# ---------------------------------------------------------------------------

# A text register block (#1548) is read in one request: 125 registers is the
# Modbus limit for one read of holding or input registers.
STRING_MAX_REGISTERS = 125
_ADDRESS_SPACE = 0x10000


class ModbusBindingConfig(BaseModel):
    unit_id: int = 1
    register_type: Literal["holding", "input", "coil", "discrete_input"] = "holding"
    address: int = 0
    count: int = 1  # number of registers; only data_format "string" reads it
    data_format: Literal[
        "uint16",
        "int16",
        "uint32",
        "int32",
        "float32",
        "uint64",
        "int64",
        "string",
    ] = "uint16"
    scale_factor: float = 1.0  # raw_value × scale_factor = engineering value
    byte_order: Literal["big", "little"] = "big"
    word_order: Literal["big", "little"] = "big"
    poll_interval: float = 1.0  # seconds (SOURCE / BOTH bindings)

    @model_validator(mode="after")
    def _check_string_block(self) -> ModbusBindingConfig:
        """A text is a block of ``count`` holding or input registers (#1548)."""
        if self.data_format != "string":
            return self
        if self.register_type not in ("holding", "input"):
            raise ValueError("Das Format 'string' gilt nur für Holding- und Input-Register")
        if not 1 <= self.count <= STRING_MAX_REGISTERS:
            raise ValueError(f"Für das Format 'string' muss die Registeranzahl zwischen 1 und {STRING_MAX_REGISTERS} liegen")
        if self.address < 0 or self.address + self.count > _ADDRESS_SPACE:
            raise ValueError(f"Der Registerblock {self.address}–{self.address + self.count - 1} liegt nicht im Adressbereich 0–65535")
        return self


def validate_binding_direction(binding_config: ModbusBindingConfig, direction: str) -> None:
    """A text register is only read: OBS writes no text to a device (raises ValueError)."""
    if binding_config.data_format == "string" and direction != "SOURCE":
        raise ValueError("Das Format 'string' unterstützt nur die Richtung SOURCE (Lesen)")


def validate_binding_data_type(binding_config: ModbusBindingConfig, data_type: str) -> None:
    """A text register feeds a STRING object (raises ValueError)."""
    if binding_config.data_format == "string" and data_type != "STRING":
        raise ValueError(f"Das Format 'string' braucht ein Objekt vom Typ STRING, nicht {data_type}")


# ---------------------------------------------------------------------------
# Register decode / encode
# ---------------------------------------------------------------------------


def decode_registers(
    registers: list[int],
    data_format: str,
    byte_order: str = "big",
    word_order: str = "big",
    scale_factor: float = 1.0,
    count: int = 1,
) -> Any:
    """Convert a list of 16-bit Modbus register values to a Python value.

    ``count`` is only read by ``data_format="string"``: the size of the text block.
    """
    bo = ">" if byte_order == "big" else "<"

    if data_format == "string":
        return decode_string(registers, count, byte_order, word_order)

    if data_format == "uint16":
        raw = registers[0]
        return int(raw * scale_factor) if scale_factor != 1.0 else raw

    if data_format == "int16":
        raw = struct.unpack(bo + "h", struct.pack(bo + "H", registers[0]))[0]
        return raw * scale_factor if scale_factor != 1.0 else raw

    if data_format in ("uint32", "int32", "float32"):
        if len(registers) < 2:
            return 0
        words = registers[:2] if word_order == "big" else registers[:2][::-1]
        word_bytes = b"".join(struct.pack(bo + "H", word) for word in words)
        if data_format == "uint32":
            raw = struct.unpack(">I", word_bytes)[0]
        elif data_format == "int32":
            raw = struct.unpack(">i", word_bytes)[0]
        else:  # float32
            raw = struct.unpack(">f", word_bytes)[0]
        return round(raw * scale_factor, 6) if scale_factor != 1.0 else raw

    if data_format in ("uint64", "int64"):
        if len(registers) < 4:
            return 0
        word_bytes = struct.pack(">HHHH", *registers[:4])
        fmt = ">Q" if data_format == "uint64" else ">q"
        raw = struct.unpack(fmt, word_bytes)[0]
        return raw * scale_factor if scale_factor != 1.0 else raw

    return registers[0]  # fallback


def decode_string(registers: list[int], count: int, byte_order: str = "big", word_order: str = "big") -> str:
    """Decode a block of ``count`` registers as ASCII text (#1548).

    - ``byte_order`` orders the two bytes of each register: ``big`` puts the
      high byte first, so ``0x5348`` reads ``"SH"``.
    - ``word_order`` orders the registers: ``big`` reads them in ascending
      address order, ``little`` in descending order.
    - The text ends at the first NUL byte: NUL termination and NUL padding are
      both supported. Spaces and leading zeros of the text itself are kept.

    A block shorter than ``count`` or a byte outside printable ASCII (0x20–0x7E)
    in the text raises ValueError, which the adapters publish as bad quality.
    """
    if len(registers) < count:
        raise ValueError(f"Text register block too short: {len(registers)} of {count} registers")
    block = registers[:count] if word_order == "big" else registers[:count][::-1]
    bo = ">" if byte_order == "big" else "<"
    raw = b"".join(struct.pack(bo + "H", register) for register in block)
    text = raw.split(b"\x00", 1)[0]
    invalid = next((b for b in text if not 0x20 <= b <= 0x7E), None)
    if invalid is not None:
        raise ValueError(f"Text register block holds a byte outside printable ASCII: 0x{invalid:02X}")
    return text.decode("ascii")


def encode_value(
    value: Any,
    data_format: str,
    byte_order: str = "big",
    word_order: str = "big",
    scale_factor: float = 1.0,
) -> list[int]:
    """Convert a Python value to a list of 16-bit Modbus register values."""
    if data_format == "string":
        raise ValueError("Text registers are read-only")
    bo = ">" if byte_order == "big" else "<"
    scaled = float(value) / scale_factor if scale_factor != 1.0 else float(value)

    if data_format == "uint16":
        return [int(scaled) & 0xFFFF]

    if data_format == "int16":
        return list(struct.unpack(">H", struct.pack(bo + "h", int(scaled))))

    if data_format in ("uint32", "int32", "float32"):
        if data_format == "uint32":
            word_bytes = struct.pack(">I", int(scaled) & 0xFFFFFFFF)
        elif data_format == "int32":
            word_bytes = struct.pack(">i", int(scaled))
        else:
            word_bytes = struct.pack(">f", scaled)
        words = [struct.unpack(bo + "H", word_bytes[i : i + 2])[0] for i in range(0, 4, 2)]
        return words if word_order == "big" else words[::-1]

    if data_format in ("uint64", "int64"):
        fmt = ">Q" if data_format == "uint64" else ">q"
        word_bytes = struct.pack(fmt, int(scaled))
        return list(struct.unpack(">HHHH", word_bytes))

    return [int(scaled) & 0xFFFF]


_FORMAT_REGISTER_COUNT: dict[str, int] = {
    "uint16": 1,
    "int16": 1,
    "uint32": 2,
    "int32": 2,
    "float32": 2,
    "uint64": 4,
    "int64": 4,
}


def register_count(data_format: str, count: int = 1) -> int:
    """Number of registers one read requests: fixed per numeric format, ``count`` for text."""
    if data_format == "string":
        return count
    return _FORMAT_REGISTER_COUNT.get(data_format, 1)

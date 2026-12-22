"""KNX individual addresses (PA) — normalization at the adapter boundary (#1472).

An individual address is ``area.line.device`` (4 + 4 + 8 bits). OBS keeps it in
the canonical text form without leading zeros or whitespace (``1.1.42``), the
same form the ``.knxproj`` import stores in ``knx_devices.individual_address``.
Pure Python, like :mod:`obs.adapters.knx.group_address`, so the result does not
depend on xknx.
"""

from __future__ import annotations

from typing import Any

_PART_LIMITS = (15, 15, 255)


def try_normalize_pa(value: Any) -> str | None:
    """Return the canonical text of an individual address, or None if it is none.

    Accepts the text form and objects whose ``str()`` is the text form, such as
    xknx's ``IndividualAddress``.
    """
    if value is None:
        return None
    parts = str(value).strip().split(".")
    if len(parts) != len(_PART_LIMITS) or not all(part.isdigit() and part.isascii() for part in parts):
        return None
    # Leading zeros go first, so an over-long part is rejected by its length
    # before int() could hit Python's digit limit for numeric strings.
    digits = [part.lstrip("0") or "0" for part in parts]
    if any(len(part) > len(str(limit)) for part, limit in zip(digits, _PART_LIMITS, strict=True)):
        return None
    numbers = [int(part) for part in digits]
    if any(number > limit for number, limit in zip(numbers, _PART_LIMITS, strict=True)):
        return None
    return ".".join(str(number) for number in numbers)

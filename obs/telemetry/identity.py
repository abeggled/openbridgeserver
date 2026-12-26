"""The random installation ID (issue #1237)."""

from __future__ import annotations

import uuid


def new_installation_id() -> str:
    """A fresh UUIDv4 — random, never derived from hardware, host name or configuration."""
    return str(uuid.uuid4())


def is_installation_id(value: str | None) -> bool:
    try:
        return value is not None and str(uuid.UUID(value, version=4)) == value
    except ValueError:
        return False

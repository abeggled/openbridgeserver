"""Helpers for redacting sensitive fields in API responses."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel

REDACTED = "[redacted]"


def secret_field_names(model: type[BaseModel] | None) -> tuple[str, ...]:
    """Return the top-level fields a config model marks as secret via ``format: "password"``."""
    if model is None:
        return ()
    return tuple(
        name
        for name, field in model.model_fields.items()
        if isinstance(field.json_schema_extra, dict) and field.json_schema_extra.get("format") == "password"
    )


def restore_redacted_fields(
    stored: Mapping[str, Any],
    incoming: Mapping[str, Any],
    sensitive_fields: Iterable[str],
    replacement: str = REDACTED,
) -> dict[str, Any]:
    """Return ``incoming`` with every echoed placeholder replaced by the stored value.

    A placeholder without a stored counterpart is dropped, so the model default applies.
    """
    restored = dict(incoming)
    for field in sensitive_fields:
        if restored.get(field) != replacement:
            continue
        if field in stored:
            restored[field] = stored[field]
        else:
            del restored[field]
    return restored


def redact_sensitive_fields(
    data: Mapping[str, Any],
    sensitive_fields: Iterable[str],
    replacement: str = REDACTED,
) -> dict[str, Any]:
    """Return a copy with non-empty sensitive fields replaced."""
    redacted = dict(data)
    for field in sensitive_fields:
        value = redacted.get(field)
        if isinstance(value, str) and value or value is not None and value != "":
            redacted[field] = replacement
    return redacted

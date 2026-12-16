"""Unit tests for `_validate_binding_data_type` (#1548).

The reachable paths are covered end-to-end in `tests/integration/test_bindings_api.py`
and `tests/integration/test_config_api.py`; these tests pin the lookups an API request
cannot easily produce.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

import obs.adapters.modbus_rtu.adapter  # noqa: F401  (registers MODBUS_RTU)
from obs.adapters.registry import get_class
from obs.api.v1.bindings import _validate_binding_data_type

_STRING_CFG = {"register_type": "input", "address": 0, "count": 2, "data_format": "string"}


def _validate(adapter_type, config, dp):
    registry = MagicMock()
    registry.get.return_value = dp
    with patch("obs.api.v1.bindings.get_registry", return_value=registry):
        _validate_binding_data_type(adapter_type, config, uuid.uuid4())


def test_unknown_datapoint_is_skipped():
    """A binding whose DataPoint is not in the registry is not checked here."""
    _validate("MODBUS_TCP", _STRING_CFG, None)


def test_adapter_without_hook_does_not_touch_the_registry():
    """Most adapters have no hook: the check must not need an initialized registry."""
    with patch("obs.api.v1.bindings.get_registry", side_effect=RuntimeError("not initialized")):
        _validate_binding_data_type("MQTT", {"topic": "a/b"}, uuid.uuid4())


def test_modbus_rtu_offers_the_hook():
    assert get_class("MODBUS_RTU").validate_binding_data_type is not None


def test_matching_object_type_passes():
    _validate("MODBUS_RTU", _STRING_CFG, SimpleNamespace(data_type="STRING"))


def test_mismatching_object_type_raises_422():
    with pytest.raises(HTTPException) as exc:
        _validate("MODBUS_RTU", _STRING_CFG, SimpleNamespace(data_type="BOOLEAN"))
    assert exc.value.status_code == 422
    assert "Typ STRING, nicht BOOLEAN" in exc.value.detail

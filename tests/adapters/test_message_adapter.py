"""Unit tests for the MESSAGE adapter."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import deque
from datetime import UTC, datetime
from functools import partial
from typing import ClassVar, Self
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import BaseModel

from obs import log_buffer
from obs.adapters.message.adapter import (
    MessageAdapter,
    MessageAdapterConfig,
    MessageBindingConfig,
    _datetime_settings,
    _lookup_datapoint,
    _values_equal,
    evaluate_condition,
    render_message,
)
from obs.adapters.message.providers.base import MessageSendResult
from obs.adapters.message.providers.pushover import PushoverProvider
from obs.adapters.message.providers.registry import register_provider
from obs.adapters.message.providers.sevenio import SevenIoProvider
from obs.adapters.message.providers.telegram import TelegramProvider
from obs.core.event_bus import DataValueEvent
from obs.message_archive import EntryQuery, MessageArchiveService, MessageArchiveStore
from tests.adapters.conftest import make_binding


class _DummyConfig(BaseModel):
    enabled: bool = True
    targets: dict[str, dict] = {}


class _DummyProvider:
    provider_type = "dummy"
    config_schema = _DummyConfig
    target_schema = BaseModel

    def __init__(self) -> None:
        self.send = AsyncMock(return_value=MessageSendResult("dummy", "default", True))


class _Dp:
    def __init__(self, dp_id: uuid.UUID, name: str = "Temperatur", unit: str | None = "°C") -> None:
        self.id = dp_id
        self.name = name
        self.unit = unit


class _Registry:
    def __init__(self, dp: _Dp) -> None:
        self._dp = dp

    def get(self, dp_id: uuid.UUID) -> _Dp | None:
        return self._dp if dp_id == self._dp.id else None


class _FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "100", json_body=None) -> None:
        self.status_code = status_code
        self.text = text
        self._json_body = json_body

    def json(self):
        if self._json_body is None:
            raise ValueError("not json")
        return self._json_body


class _FakeAsyncClient:
    calls: ClassVar[list[tuple[str, dict, float | None]]] = []
    json_body = None
    status_code = 200
    text = "100"

    def __init__(self, timeout: float | None = None) -> None:
        self.timeout = timeout

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def post(self, url: str, **kwargs):
        self.calls.append((url, kwargs, self.timeout))
        return _FakeResponse(self.status_code, self.text, self.json_body)


@pytest.mark.parametrize(
    ("value", "operator", "compare_value", "expected"),
    [
        ("anything", "any", None, True),
        (None, "any", "ignored", True),
        (29.4, ">=", 28, True),
        ("29.4", "<", "30", True),
        ("bad", "<", 30, False),
        ("open", "=", "open", True),
        (1, "==", "1", True),
        (True, "==", "true", True),
        (False, "==", "false", True),
        (True, "!=", "false", True),
        ("abc", "!=", "def", True),
        ("hello world", "contains", "world", True),
        ("hello world", "contains not", "mars", True),
        ("sensor/temp", "starts with", "sensor", True),
        ("sensor/temp", "ends with", "temp", True),
    ],
)
def test_evaluate_condition(value, operator, compare_value, expected):
    assert evaluate_condition(value, operator, compare_value) is expected


def test_values_equal_treats_comparison_error_as_unequal():
    class _RaisingEq:
        def __eq__(self, other):
            raise RuntimeError("comparison exploded")

        def __hash__(self):
            return id(self)

    assert _values_equal(_RaisingEq(), _RaisingEq()) is False


def test_lookup_datapoint_returns_none_when_registry_not_initialized(monkeypatch):
    def _raise_not_initialized():
        raise RuntimeError("registry not initialized")

    monkeypatch.setattr("obs.core.registry.get_registry", _raise_not_initialized)

    assert _lookup_datapoint(uuid.uuid4()) is None


def test_render_message_replaces_value_unit_and_metadata():
    dp_id = uuid.uuid4()
    ts = datetime(2026, 6, 28, 12, 0, tzinfo=UTC)

    rendered = render_message(
        "###DPN### ###DPI### ###DP### ###DPU### ###TS###",
        value=29.4,
        unit="°C",
        name="Temperatur",
        datapoint_id=dp_id,
        ts=ts,
    )

    # ###DP### is human-readable text: the German default regional format renders
    # the decimal separator as a comma (issue #1073).
    assert rendered == f"Temperatur {dp_id} 29,4 °C 2026-06-28T12:00:00+00:00"


@pytest.mark.parametrize(
    ("region_format", "language", "expected"),
    [
        ("auto", "de", "1.234,5"),
        ("auto", "en", "1,234.5"),
        ("de-CH", "de", "1'234.5"),
        ("en-US", "de", "1,234.5"),
    ],
)
def test_render_message_number_uses_configured_regional_format(region_format, language, expected):
    rendered = render_message(
        "###DP###",
        value=1234.5,
        unit=None,
        name="Sensor",
        datapoint_id=uuid.uuid4(),
        ts=datetime(2026, 6, 28, 12, 0, tzinfo=UTC),
        language=language,
        region_format=region_format,
    )

    assert rendered == expected


def test_render_message_keeps_non_numeric_values_locale_neutral():
    rendered = render_message(
        "###DP###",
        value={"a": 1.5},
        unit=None,
        name="Sensor",
        datapoint_id=uuid.uuid4(),
        ts=datetime(2026, 6, 28, 12, 0, tzinfo=UTC),
        region_format="de-DE",
    )

    assert rendered == '{"a": 1.5}'


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (float("inf"), "Infinity"),
        (float("-inf"), "-Infinity"),
        (float("nan"), "NaN"),
    ],
)
def test_render_message_keeps_non_finite_numbers_as_json(value, expected):
    """Infinities and NaN have no regional form — and must not raise (#1073)."""
    rendered = render_message(
        "###DP###",
        value=value,
        unit=None,
        name="Sensor",
        datapoint_id=uuid.uuid4(),
        ts=datetime(2026, 6, 28, 12, 0, tzinfo=UTC),
        region_format="de-DE",
    )

    assert rendered == expected


def test_render_message_handles_integers_beyond_the_float_range():
    """math.isfinite() would raise OverflowError on a valid Python int (#1073)."""
    rendered = render_message(
        "###DP###",
        value=10**309,
        unit=None,
        name="Sensor",
        datapoint_id=uuid.uuid4(),
        ts=datetime(2026, 6, 28, 12, 0, tzinfo=UTC),
        region_format="en-US",
    )

    assert rendered == "1" + "," + ",".join(["000"] * 103)


def test_render_message_formats_very_large_numbers_without_raising():
    rendered = render_message(
        "###DP###",
        value=1e30,
        unit=None,
        name="Sensor",
        datapoint_id=uuid.uuid4(),
        ts=datetime(2026, 6, 28, 12, 0, tzinfo=UTC),
        region_format="de-DE",
    )

    assert rendered == "1." + ".".join(["000"] * 10)


def test_render_message_keeps_booleans_as_json():
    rendered = render_message(
        "###DP###",
        value=True,
        unit=None,
        name="Sensor",
        datapoint_id=uuid.uuid4(),
        ts=datetime(2026, 6, 28, 12, 0, tzinfo=UTC),
        region_format="de-DE",
    )

    assert rendered == "true"


def test_render_message_formats_date_and_time_without_changing_timestamp():
    dp_id = uuid.uuid4()
    ts = datetime(2026, 6, 8, 2, 4, 5, tzinfo=UTC)

    rendered = render_message(
        "###DATE### ###TIME### ###TS###",
        value=1,
        unit=None,
        name="Sensor",
        datapoint_id=dp_id,
        ts=ts,
        date_format="EEEE, MMMM d, yyyy",
        time_format="H:m:s",
        language="en",
    )

    assert rendered == "Monday, June 8, 2026 2:4:5 2026-06-08T02:04:05+00:00"


def test_render_message_does_not_reprocess_inserted_placeholder_text():
    dp_id = uuid.uuid4()
    ts = datetime(2026, 6, 28, 12, 0, tzinfo=UTC)

    rendered = render_message(
        "value=###DP### ts=###TS###",
        value="###TS###",
        unit=None,
        name="Sensor",
        datapoint_id=dp_id,
        ts=ts,
    )

    assert rendered == "value=###TS### ts=2026-06-28T12:00:00+00:00"


def test_disabled_provider_allows_incomplete_hidden_targets():
    cfg = MessageAdapterConfig(providers={"telegram": {"enabled": False, "targets": {"default": {}}}})

    assert cfg.providers["telegram"]["enabled"] is False


def test_string_disabled_provider_allows_incomplete_hidden_targets():
    cfg = MessageAdapterConfig(providers={"telegram": {"enabled": "false", "targets": {"default": {}}}})

    assert cfg.providers["telegram"]["enabled"] == "false"


@pytest.mark.parametrize(
    ("provider", "config", "error"),
    [
        ("pushover", {"enabled": True, "api_token": "", "targets": {}}, "api_token"),
        ("telegram", {"enabled": True, "bot_token": " ", "targets": {}}, "bot_token"),
        ("seven.io", {"enabled": True, "api_key": "", "targets": {}}, "api_key"),
        ("pushover", {"enabled": True, "api_token": "app", "targets": {"default": {"user_key": ""}}}, "user_key"),
        ("telegram", {"enabled": True, "bot_token": "token", "targets": {"default": {"chat_id": " "}}}, "chat_id"),
        ("seven.io", {"enabled": True, "api_key": "key", "targets": {"default": {"to": ""}}}, "to"),
    ],
)
def test_enabled_provider_rejects_empty_credentials_and_recipients(provider, config, error):
    with pytest.raises(ValueError, match=error):
        MessageAdapterConfig(providers={provider: config})


def test_enabled_binding_requires_message_target():
    with pytest.raises(ValueError, match="at least one target"):
        MessageBindingConfig(providers=[])

    cfg = MessageBindingConfig(enabled=False, providers=[])

    assert cfg.enabled is False


def test_archive_only_binding_requires_archive_but_no_provider_target():
    with pytest.raises(ValueError, match="archive_id"):
        MessageBindingConfig(providers=[], archive_strategy="archive_only")

    cfg = MessageBindingConfig(providers=[], archive_strategy="archive_only", archive_id="notifications")

    assert cfg.archive_strategy == "archive_only"
    assert cfg.archive_id == "notifications"


def test_binding_rejects_blank_message_body():
    with pytest.raises(ValueError, match="message must not be empty"):
        MessageBindingConfig(
            message="   ",
            providers=[{"provider": "telegram", "target": "default"}],
        )


def test_binding_rejects_duplicate_message_targets():
    with pytest.raises(ValueError, match="Duplicate MESSAGE target"):
        MessageBindingConfig(
            providers=[
                {"provider": "telegram", "target": "default"},
                {"provider": "telegram", "target": "default"},
            ]
        )


def test_binding_rejects_pushover_emergency_priority_without_required_fields():
    with pytest.raises(ValueError, match="Pushover emergency priority"):
        MessageBindingConfig(
            priority=2,
            providers=[{"provider": "pushover", "target": "default"}],
        )


def test_binding_rejects_out_of_range_pushover_priority():
    with pytest.raises(ValueError, match="Pushover priority"):
        MessageBindingConfig(
            priority=3,
            providers=[{"provider": "pushover", "target": "default"}],
        )


@pytest.fixture
def dummy_provider():
    provider = _DummyProvider()
    register_provider(provider)
    return provider


@pytest.fixture
def bus():
    bus = MagicMock()
    bus.publish = AsyncMock()
    return bus


def _message_binding(dp_id: uuid.UUID, **config):
    binding = make_binding(
        {
            "operator": ">=",
            "compare_value": 28,
            "message": "Temperatur kritisch: ###DP### ###DPU###",
            "title": "OBS Alarm",
            "providers": [{"provider": "dummy", "target": "default"}],
            "send_on_change": True,
            **config,
        },
        direction="SOURCE",
    )
    binding.datapoint_id = dp_id
    return binding


async def _drain_sends(adapter: MessageAdapter) -> None:
    while adapter._send_tasks:
        await asyncio.gather(*list(adapter._send_tasks))
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_datapoint_update_sends_message_to_provider(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {"id": "x"}}}}},
    )
    binding = _message_binding(dp_id)
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=29.4, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    dummy_provider.send.assert_awaited_once()
    kwargs = dummy_provider.send.await_args.kwargs
    assert kwargs["title"] == "OBS Alarm"
    assert kwargs["message"] == "Temperatur kritisch: 29,4 °C"  # German default regional format
    assert kwargs["target_name"] == "default"


@pytest.mark.asyncio
async def test_direct_notification_uses_shared_provider_path_for_all_targets(bus, dummy_provider):
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"first": {}, "second": {}}}}},
    )

    results = await adapter.send_notification(
        message="Alarm",
        title="OBS",
        providers=[
            {"provider": "dummy", "target": "first"},
            {"provider": "dummy", "target": "second"},
        ],
    )

    assert [result.ok for result in results] == [True, True]
    assert [call.kwargs["target_name"] for call in dummy_provider.send.await_args_list] == ["first", "second"]
    assert all(call.kwargs["message"] == "Alarm" for call in dummy_provider.send.await_args_list)


@pytest.mark.asyncio
async def test_date_and_time_placeholders_use_event_timestamp(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    monkeypatch.setattr(
        "obs.adapters.message.adapter._datetime_settings",
        AsyncMock(return_value={"timezone": "Europe/Zurich", "date_format": "yyyy-MM-dd", "time_format": "HH:mm:ss", "language": "de"}),
    )
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, message="###DATE### ###TIME### ###TS###")
    await adapter.reload_bindings([binding])
    event_ts = datetime(2026, 1, 2, 23, 4, 5, tzinfo=UTC)

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=29.4, quality="good", source_adapter="test", ts=event_ts))
    await _drain_sends(adapter)

    assert dummy_provider.send.await_args.kwargs["message"] == "2026-01-03 00:04:05 2026-01-02T23:04:05+00:00"


@pytest.mark.asyncio
async def test_datetime_settings_use_defaults_before_database_initialization(monkeypatch):
    monkeypatch.setattr("obs.adapters.message.adapter.get_db", MagicMock(side_effect=RuntimeError))

    settings = await _datetime_settings()

    assert settings == {
        "timezone": "Europe/Zurich",
        "date_format": "dd.MM.yyyy",
        "time_format": "HH:mm:ss",
        "language": "de",
        "region_format": "auto",
        "currency": "auto",
    }


@pytest.mark.asyncio
async def test_datetime_settings_merge_database_values(monkeypatch):
    db = MagicMock()
    db.fetchall = AsyncMock(return_value=[{"key": "timezone", "value": "UTC"}, {"key": "language", "value": "en"}])
    monkeypatch.setattr("obs.adapters.message.adapter.get_db", lambda: db)

    settings = await _datetime_settings()

    assert settings["timezone"] == "UTC"
    assert settings["language"] == "en"
    assert settings["date_format"] == "dd.MM.yyyy"


@pytest.mark.asyncio
async def test_date_and_time_placeholders_fall_back_to_event_timezone_for_invalid_setting(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    monkeypatch.setattr(
        "obs.adapters.message.adapter._datetime_settings",
        AsyncMock(return_value={"timezone": "invalid", "date_format": "yyyy-MM-dd", "time_format": "HH:mm:ss", "language": "de"}),
    )
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, message="###DATE### ###TIME###")
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(
        DataValueEvent(datapoint_id=dp_id, value=29.4, quality="good", source_adapter="test", ts=datetime(2026, 1, 2, 23, 4, 5, tzinfo=UTC))
    )
    await _drain_sends(adapter)

    assert dummy_provider.send.await_args.kwargs["message"] == "2026-01-02 23:04:05"


@pytest.mark.asyncio
async def test_send_on_change_suppresses_repeated_true_condition(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id)
    await adapter.reload_bindings([binding])

    event = DataValueEvent(datapoint_id=dp_id, value=29.4, quality="good", source_adapter="test")
    await adapter._on_value_event(event)
    await _drain_sends(adapter)
    await adapter._on_value_event(event)
    await _drain_sends(adapter)

    dummy_provider.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_cooldown_suppresses_repeated_sends(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, send_on_change=False, cooldown_seconds=300)
    await adapter.reload_bindings([binding])

    event = DataValueEvent(datapoint_id=dp_id, value=29.4, quality="good", source_adapter="test")
    await adapter._on_value_event(event)
    await _drain_sends(adapter)
    await adapter._on_value_event(event)
    await _drain_sends(adapter)

    dummy_provider.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_condition_reset_allows_next_true_transition(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id)
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=29, quality="good", source_adapter="test"))
    await _drain_sends(adapter)
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=20, quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=30, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    assert dummy_provider.send.await_count == 2


@pytest.mark.asyncio
async def test_any_operator_sends_for_each_changed_value(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, operator="any", compare_value=None, send_on_change=True)
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=False, quality="good", source_adapter="test"))
    await _drain_sends(adapter)
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=False, quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=True, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    assert dummy_provider.send.await_count == 2


@pytest.mark.asyncio
async def test_any_operator_queues_each_changed_value_during_in_flight_send(bus, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id, unit=None)))
    release = asyncio.Event()
    messages: list[str] = []

    class _SlowProvider(_DummyProvider):
        provider_type = "slow-any"

        def __init__(self) -> None:
            pass

        async def send(self, **kwargs):
            messages.append(kwargs["message"])
            await release.wait()
            return MessageSendResult("slow-any", "default", True)

    provider = _SlowProvider()
    register_provider(provider)
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"slow-any": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(
        dp_id,
        operator="any",
        compare_value=None,
        message="###DP###",
        providers=[{"provider": "slow-any", "target": "default"}],
    )
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="A", quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="B", quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="C", quality="good", source_adapter="test"))

    release.set()
    await _drain_sends(adapter)

    assert messages == ["A", "B", "C"]


@pytest.mark.asyncio
async def test_any_operator_continues_draining_after_suppressed_pending_duplicate(bus, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id, unit=None)))
    release = asyncio.Event()
    messages: list[str] = []

    class _SlowProvider(_DummyProvider):
        provider_type = "slow-any-duplicate"

        def __init__(self) -> None:
            pass

        async def send(self, **kwargs):
            messages.append(kwargs["message"])
            await release.wait()
            return MessageSendResult("slow-any-duplicate", "default", True)

    provider = _SlowProvider()
    register_provider(provider)
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"slow-any-duplicate": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(
        dp_id,
        operator="any",
        compare_value=None,
        message="###DP###",
        providers=[{"provider": "slow-any-duplicate", "target": "default"}],
    )
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="A", quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="A", quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="B", quality="good", source_adapter="test"))

    release.set()
    await _drain_sends(adapter)

    assert messages == ["A", "B"]


@pytest.mark.asyncio
async def test_any_operator_preserves_return_to_in_flight_value_after_change(bus, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id, unit=None)))
    release = asyncio.Event()
    messages: list[str] = []

    class _SlowProvider(_DummyProvider):
        provider_type = "slow-any-return"

        def __init__(self) -> None:
            pass

        async def send(self, **kwargs):
            messages.append(kwargs["message"])
            await release.wait()
            return MessageSendResult("slow-any-return", "default", True)

    provider = _SlowProvider()
    register_provider(provider)
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"slow-any-return": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(
        dp_id,
        operator="any",
        compare_value=None,
        message="###DP###",
        providers=[{"provider": "slow-any-return", "target": "default"}],
    )
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="A", quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="B", quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="A", quality="good", source_adapter="test"))

    release.set()
    await _drain_sends(adapter)

    assert messages == ["A", "B", "A"]


@pytest.mark.asyncio
async def test_send_on_change_coalesces_duplicate_pending_failure_retries(bus, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id, unit=None)))
    release = asyncio.Event()
    messages: list[str] = []

    class _FailingSlowProvider(_DummyProvider):
        provider_type = "slow-failing-duplicate"

        def __init__(self) -> None:
            pass

        async def send(self, **kwargs):
            messages.append(kwargs["message"])
            await release.wait()
            return MessageSendResult("slow-failing-duplicate", "default", False, "down")

    provider = _FailingSlowProvider()
    register_provider(provider)
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"slow-failing-duplicate": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(
        dp_id,
        operator="any",
        compare_value=None,
        message="###DP###",
        providers=[{"provider": "slow-failing-duplicate", "target": "default"}],
    )
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="A", quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="A", quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value="A", quality="good", source_adapter="test"))

    release.set()
    await _drain_sends(adapter)

    assert messages == ["A"]


@pytest.mark.asyncio
async def test_in_flight_pending_events_are_bounded_to_newest_values(bus, monkeypatch):
    monkeypatch.setattr("obs.adapters.message.adapter.MAX_PENDING_EVENTS_PER_BINDING", 2)
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id, unit=None)))
    release = asyncio.Event()
    messages: list[str] = []

    class _SlowProvider(_DummyProvider):
        provider_type = "slow-bounded"

        def __init__(self) -> None:
            pass

        async def send(self, **kwargs):
            messages.append(kwargs["message"])
            await release.wait()
            return MessageSendResult("slow-bounded", "default", True)

    provider = _SlowProvider()
    register_provider(provider)
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"slow-bounded": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(
        dp_id,
        operator="any",
        compare_value=None,
        message="###DP###",
        providers=[{"provider": "slow-bounded", "target": "default"}],
        send_on_change=False,
    )
    await adapter.reload_bindings([binding])

    for value in ["A", "B", "C", "D", "E"]:
        await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=value, quality="good", source_adapter="test"))

    state = adapter._states[binding.id]
    assert len(state.pending_events) == 2

    release.set()
    await _drain_sends(adapter)

    assert messages == ["A", "D", "E"]


@pytest.mark.asyncio
async def test_write_path_sends_message_to_provider(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id, unit=None)))
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, operator="any")

    await adapter.write(binding, "manual")
    await _drain_sends(adapter)

    dummy_provider.send.assert_awaited_once()
    assert dummy_provider.send.await_args.kwargs["message"] == "Temperatur kritisch: manual "


@pytest.mark.asyncio
async def test_archive_only_binding_writes_message_archive(bus, dummy_provider, monkeypatch, tmp_path):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    store = MessageArchiveStore(str(tmp_path / "messages.sqlite3"))
    await store.connect()
    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: MessageArchiveService(store))
    adapter = MessageAdapter(event_bus=bus, config={"providers": {}})
    binding = _message_binding(
        dp_id,
        providers=[],
        archive_strategy="archive_only",
        archive_id="notifications",
    )
    await adapter.reload_bindings([binding])

    try:
        await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=31, quality="good", source_adapter="test"))
        await _drain_sends(adapter)

        dummy_provider.send.assert_not_awaited()
        result = await store.query_entries(EntryQuery(archive_ids=["notifications"], username="admin"))
        assert result["total"] == 1
        entry = result["items"][0]
        assert entry["type"] == "notification"
        assert entry["title"] == "OBS Alarm"
        assert entry["message"] == "Temperatur kritisch: 31 °C"
        assert entry["payload"]["delivery_status"] == "archived"
        assert "target" not in entry["payload"]
    finally:
        await store.disconnect()


@pytest.mark.asyncio
async def test_archive_only_binding_does_not_mark_failed_archive_write_as_sent(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))

    class _FailingArchiveService:
        async def record(self, *_args, **_kwargs):
            raise RuntimeError("archive down")

    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: _FailingArchiveService())
    adapter = MessageAdapter(event_bus=bus, config={"providers": {}})
    binding = _message_binding(
        dp_id,
        providers=[],
        archive_strategy="archive_only",
        archive_id="notifications",
    )
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=31, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    state = adapter._states[binding.id]
    assert state.last_sent_monotonic is None
    assert state.last_condition is False
    dummy_provider.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_none_archive_strategy_consumes_successful_event(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    adapter = MessageAdapter(event_bus=bus, config={"providers": {}})
    binding = _message_binding(dp_id, providers=[], archive_strategy="none")
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=31, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    state = adapter._states[binding.id]
    assert state.last_sent_monotonic is not None
    assert state.last_condition is True
    assert state.last_value == 31
    dummy_provider.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_and_archive_binding_preserves_throttle_when_archive_write_fails(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))

    class _FailingArchiveService:
        async def record(self, *_args, **_kwargs):
            raise RuntimeError("archive down")

    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: _FailingArchiveService())
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    statuses: list[dict] = []

    async def capture_status(connected, detail="", severity="ok", *, code=None, params=None):
        statuses.append({"connected": connected, "detail": detail, "severity": severity, "code": code, "params": params})

    adapter._publish_status = capture_status
    binding = _message_binding(
        dp_id,
        archive_strategy="send_and_archive",
        archive_id="notifications",
    )
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=31, quality="good", source_adapter="test"))
    await _drain_sends(adapter)
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=31, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    state = adapter._states[binding.id]
    assert state.last_sent_monotonic is not None
    assert state.last_condition is True
    dummy_provider.send.assert_awaited_once()
    assert statuses[-1]["code"] == "messageArchiveWriteFailed"
    assert all(status["code"] != "messageSent" for status in statuses)


@pytest.mark.asyncio
async def test_bad_quality_event_is_ignored(bus, dummy_provider):
    dp_id = uuid.uuid4()
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id)
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="bad", source_adapter="test"))

    dummy_provider.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_binding_config_is_skipped_on_reload(bus, dummy_provider):
    """A binding whose config fails MessageBindingConfig validation must be skipped, not raise."""
    dp_id = uuid.uuid4()
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, message="   ")  # blank message -> ValidationError

    await adapter.reload_bindings([binding])
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    assert binding.id not in adapter._states
    dummy_provider.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_disabled_binding_is_not_reloaded(bus, dummy_provider):
    dp_id = uuid.uuid4()
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, enabled=False)
    binding.enabled = False

    await adapter.reload_bindings([binding])
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))

    dummy_provider.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_binding_reload_uses_top_level_enabled_flag(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, enabled=False)
    binding.enabled = True

    await adapter.reload_bindings([binding])
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    dummy_provider.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_both_binding_is_not_observed(bus, dummy_provider):
    dp_id = uuid.uuid4()
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id)
    binding.direction = "BOTH"

    await adapter.reload_bindings([binding])
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    dummy_provider.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_provider_failures_publish_warning(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    dummy_provider.send.return_value = MessageSendResult("dummy", "default", False, "boom")
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, send_on_change=False)
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    assert any(getattr(call.args[0], "severity", None) == "warning" for call in bus.publish.call_args_list)


@pytest.mark.asyncio
async def test_complete_provider_failure_is_retried_for_same_condition(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    dummy_provider.send.return_value = MessageSendResult("dummy", "default", False, "temporary")
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id)
    await adapter.reload_bindings([binding])
    event = DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test")

    await adapter._on_value_event(event)
    await _drain_sends(adapter)
    await adapter._on_value_event(event)
    await _drain_sends(adapter)

    assert dummy_provider.send.await_count == 2


@pytest.mark.asyncio
async def test_partial_provider_failure_records_condition_for_same_value(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    dummy_provider.send.side_effect = [
        MessageSendResult("dummy", "ok", True),
        MessageSendResult("dummy", "fail", False, "temporary"),
        MessageSendResult("dummy", "ok", True),
        MessageSendResult("dummy", "fail", False, "temporary"),
    ]
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"ok": {}, "fail": {}}}}},
    )
    binding = _message_binding(
        dp_id,
        providers=[
            {"provider": "dummy", "target": "ok"},
            {"provider": "dummy", "target": "fail"},
        ],
    )
    await adapter.reload_bindings([binding])
    event = DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test")

    await adapter._on_value_event(event)
    await _drain_sends(adapter)
    await adapter._on_value_event(event)
    await _drain_sends(adapter)

    assert dummy_provider.send.await_count == 2


@pytest.mark.asyncio
async def test_value_event_does_not_wait_for_provider_http_call(bus, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    release = asyncio.Event()

    class _SlowProvider(_DummyProvider):
        provider_type = "slow"

        def __init__(self) -> None:
            pass

        async def send(self, **kwargs):
            await release.wait()
            return MessageSendResult("slow", "default", True)

    provider = _SlowProvider()
    register_provider(provider)
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"slow": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, providers=[{"provider": "slow", "target": "default"}])
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))

    assert len(adapter._send_tasks) == 1
    release.set()
    await _drain_sends(adapter)


@pytest.mark.asyncio
async def test_false_true_transition_during_in_flight_send_is_retried(bus, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    release = asyncio.Event()
    calls = 0

    class _SlowProvider(_DummyProvider):
        provider_type = "slow-transition"

        def __init__(self) -> None:
            pass

        async def send(self, **kwargs):
            nonlocal calls
            calls += 1
            await release.wait()
            return MessageSendResult("slow-transition", "default", True)

    provider = _SlowProvider()
    register_provider(provider)
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"slow-transition": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, providers=[{"provider": "slow-transition", "target": "default"}])
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=20, quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))

    release.set()
    await _drain_sends(adapter)

    assert calls == 2


@pytest.mark.asyncio
async def test_condition_reset_clears_pending_in_flight_send(bus, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    release = asyncio.Event()
    calls = 0

    class _SlowProvider(_DummyProvider):
        provider_type = "slow-reset"

        def __init__(self) -> None:
            pass

        async def send(self, **kwargs):
            nonlocal calls
            calls += 1
            await release.wait()
            return MessageSendResult("slow-reset", "default", True)

    provider = _SlowProvider()
    register_provider(provider)
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"slow-reset": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, providers=[{"provider": "slow-reset", "target": "default"}])
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=20, quality="good", source_adapter="test"))

    release.set()
    await _drain_sends(adapter)

    assert calls == 1


@pytest.mark.asyncio
async def test_cooldown_is_recorded_when_condition_resets_during_in_flight_send(bus, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    release = asyncio.Event()
    calls = 0

    class _SlowProvider(_DummyProvider):
        provider_type = "slow-cooldown"

        def __init__(self) -> None:
            pass

        async def send(self, **kwargs):
            nonlocal calls
            calls += 1
            await release.wait()
            return MessageSendResult("slow-cooldown", "default", True)

    provider = _SlowProvider()
    register_provider(provider)
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"slow-cooldown": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(
        dp_id,
        cooldown_seconds=300,
        providers=[{"provider": "slow-cooldown", "target": "default"}],
    )
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=20, quality="good", source_adapter="test"))
    release.set()
    await _drain_sends(adapter)
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    assert calls == 1


@pytest.mark.asyncio
async def test_binding_reload_drops_stale_pending_in_flight_send(bus, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    release = asyncio.Event()
    calls = 0

    class _SlowProvider(_DummyProvider):
        provider_type = "slow-reload"

        def __init__(self) -> None:
            pass

        async def send(self, **kwargs):
            nonlocal calls
            calls += 1
            await release.wait()
            return MessageSendResult("slow-reload", "default", True)

    provider = _SlowProvider()
    register_provider(provider)
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"slow-reload": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id, providers=[{"provider": "slow-reload", "target": "default"}])
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=100, quality="good", source_adapter="test"))
    await adapter.reload_bindings([])

    release.set()
    await _drain_sends(adapter)

    assert calls == 1


@pytest.mark.asyncio
async def test_binding_reload_resets_previous_condition_state(bus, dummy_provider, monkeypatch):
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {}}}}},
    )
    binding = _message_binding(dp_id)
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await _drain_sends(adapter)
    await adapter.reload_bindings([binding])
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test"))
    await _drain_sends(adapter)

    assert dummy_provider.send.await_count == 2


@pytest.mark.asyncio
async def test_send_to_targets_reports_missing_disabled_and_unknown_providers(bus):
    dp_id = uuid.uuid4()
    disabled = _DummyProvider()
    disabled.provider_type = "disabled"
    missing = _DummyProvider()
    missing.provider_type = "missing"
    register_provider(disabled)
    register_provider(missing)
    adapter = MessageAdapter(
        event_bus=bus,
        config={
            "providers": {
                "disabled": {"enabled": False, "targets": {"default": {}}},
                "missing": {"enabled": True, "targets": {}},
            },
        },
    )
    cfg = _message_binding(
        dp_id,
        providers=[
            {"provider": "unknown", "target": "default"},
            {"provider": "disabled", "target": "default"},
            {"provider": "missing", "target": "default"},
        ],
    ).config
    binding = _message_binding(dp_id)
    event = DataValueEvent(datapoint_id=dp_id, value=99, quality="good", source_adapter="test")

    results = await adapter._send_to_targets(adapter.binding_config_schema(**cfg), binding, event, "body")

    assert [result.detail for result in results] == ["provider not registered", "provider disabled", "target not configured"]


@pytest.mark.asyncio
async def test_pushover_provider_posts_payload(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.json_body = {"status": 1}
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = ""
    monkeypatch.setattr("obs.adapters.message.providers.pushover.httpx.AsyncClient", _FakeAsyncClient)

    result = await PushoverProvider().send(
        provider_config={"enabled": True, "api_token": "app", "targets": {}},
        target_name="phone",
        target_config={"user_key": "user", "device": "iphone", "sound": "pushover"},
        title="Alarm",
        message="Window open",
        context={"priority": 1},
    )

    assert result.ok is True
    url, kwargs, timeout = _FakeAsyncClient.calls[0]
    assert url == "https://api.pushover.net/1/messages.json"
    assert timeout == 10.0
    assert kwargs["data"] == {
        "token": "app",
        "user": "user",
        "message": "Window open",
        "title": "Alarm",
        "device": "iphone",
        "sound": "pushover",
        "priority": 1,
    }


@pytest.mark.asyncio
async def test_pushover_provider_reports_http_error(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.json_body = None
    _FakeAsyncClient.status_code = 500
    _FakeAsyncClient.text = "100"
    monkeypatch.setattr("obs.adapters.message.providers.pushover.httpx.AsyncClient", _FakeAsyncClient)

    result = await PushoverProvider().send(
        provider_config={"enabled": True, "api_token": "app", "targets": {}},
        target_name="phone",
        target_config={"user_key": "user"},
        title=None,
        message="Body",
        context={},
    )

    assert result.ok is False
    assert result.detail == "HTTP 500"


@pytest.mark.asyncio
async def test_pushover_provider_reports_body_failure(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.json_body = {"status": 0, "errors": ["application token is invalid"]}
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = ""
    monkeypatch.setattr("obs.adapters.message.providers.pushover.httpx.AsyncClient", _FakeAsyncClient)

    result = await PushoverProvider().send(
        provider_config={"enabled": True, "api_token": "app", "targets": {}},
        target_name="phone",
        target_config={"user_key": "user"},
        title=None,
        message="Body",
        context={},
    )

    assert result.ok is False
    assert result.detail == "application token is invalid"


@pytest.mark.asyncio
async def test_pushover_provider_treats_non_json_success_body_as_ok(monkeypatch):
    """A 2xx response whose body isn't valid JSON must still be treated as success."""
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.json_body = None  # _FakeResponse.json() raises ValueError
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = "not json"
    monkeypatch.setattr("obs.adapters.message.providers.pushover.httpx.AsyncClient", _FakeAsyncClient)

    result = await PushoverProvider().send(
        provider_config={"enabled": True, "api_token": "app", "targets": {}},
        target_name="phone",
        target_config={"user_key": "user"},
        title=None,
        message="Body",
        context={},
    )

    assert result.ok is True


@pytest.mark.asyncio
async def test_pushover_provider_rejects_priority_two_before_posting(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.json_body = {"status": 1}
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = ""
    monkeypatch.setattr("obs.adapters.message.providers.pushover.httpx.AsyncClient", _FakeAsyncClient)

    result = await PushoverProvider().send(
        provider_config={"enabled": True, "api_token": "app", "targets": {}},
        target_name="phone",
        target_config={"user_key": "user"},
        title=None,
        message="Body",
        context={"priority": 2},
    )

    assert result.ok is False
    assert result.detail == "invalid Pushover options: Pushover emergency priority (2) requires retry and expire"
    assert _FakeAsyncClient.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "diagnostic"),
    [
        ("success", "200 OK"),
        ("http_error", "403 Forbidden"),
        ("echoed_reason", "403 Rejected"),
        ("connect_error", "ConnectError"),
        ("url_in_error", "ConnectError"),
        ("api_error", "Rejected"),
    ],
)
async def test_telegram_request_logs(bus, monkeypatch, caplog, case, diagnostic):
    token = "123456:synthetic_test-token"
    telegram = {"enabled": True, "bot_token": token, "targets": {"demo": {"chat_id": "demo"}}}
    adapter = MessageAdapter(event_bus=bus, config={"providers": {"telegram": telegram}})
    cfg = MessageBindingConfig(providers=[{"provider": "telegram", "target": "demo"}])
    binding = make_binding(cfg.model_dump())
    event = DataValueEvent(datapoint_id=binding.datapoint_id, value=True, quality="good", source_adapter="test")
    requests = []

    def respond(request):
        requests.append(request)
        if case == "connect_error":
            raise httpx.ConnectError("connection refused")
        if case == "url_in_error":
            raise httpx.ConnectError(f"cannot connect to {request.url}")
        if case == "echoed_reason":
            return httpx.Response(403, extensions={"reason_phrase": f"Rejected {token}".encode()})
        if case == "api_error":
            return httpx.Response(200, json={"ok": False, "description": f"Rejected {request.url}"})
        return httpx.Response(403 if case == "http_error" else 200, json={"ok": True})

    # Keep HTTPX's own request logging and the adapter's exception handling active.
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", partial(client, transport=httpx.MockTransport(respond)))
    httpx_logger = logging.getLogger("httpx")
    monkeypatch.setattr(httpx_logger, "filters", httpx_logger.filters.copy())
    caplog.set_level(logging.INFO)
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [*root.handlers, log_buffer.LogBufferHandler()])
    monkeypatch.setattr(log_buffer, "_buffer", deque())
    monkeypatch.setattr(log_buffer, "_loop", None)

    (result,) = await adapter._send_to_targets(cfg, binding, event, "Hello")
    async with client(transport=httpx.MockTransport(lambda _: httpx.Response(204))) as other:
        await other.get("https://example.org/health")

    assert [str(req.url) for req in requests] == [f"https://api.telegram.org/bot{token}/sendMessage"]
    assert result.ok is (case == "success")
    buffered = "\n".join(entry["message"] for entry in log_buffer.get_log_buffer())
    for output in (caplog.text, buffered):
        assert token not in output
        assert "GET https://example.org/health" in output
        if case not in {"connect_error", "url_in_error"}:
            assert "POST https://api.telegram.org/bot[redacted]/sendMessage" in output
    assert diagnostic in caplog.text
    assert token not in result.detail
    if case in {"http_error", "echoed_reason"}:
        assert result.detail == "HTTP 403"


@pytest.mark.asyncio
async def test_telegram_provider_posts_message(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.json_body = {"ok": True}
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = ""
    monkeypatch.setattr("obs.adapters.message.providers.telegram.httpx.AsyncClient", _FakeAsyncClient)

    result = await TelegramProvider().send(
        provider_config={"enabled": True, "bot_token": "secret", "targets": {}},
        target_name="chat",
        target_config={"chat_id": "123", "disable_notification": True},
        title="OBS",
        message="Hello",
        context={},
    )

    assert result.ok is True
    url, kwargs, _timeout = _FakeAsyncClient.calls[0]
    assert url == "https://api.telegram.org/botsecret/sendMessage"
    assert kwargs["json"] == {"chat_id": "123", "text": "OBS\nHello", "disable_notification": True}


@pytest.mark.asyncio
async def test_telegram_provider_reports_body_failure(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.json_body = {"ok": False, "description": "Bad Request: chat not found"}
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = ""
    monkeypatch.setattr("obs.adapters.message.providers.telegram.httpx.AsyncClient", _FakeAsyncClient)

    result = await TelegramProvider().send(
        provider_config={"enabled": True, "bot_token": "secret", "targets": {}},
        target_name="chat",
        target_config={"chat_id": "123"},
        title=None,
        message="Hello",
        context={},
    )

    assert result.ok is False
    assert result.detail == "Bad Request: chat not found"


@pytest.mark.asyncio
async def test_telegram_provider_treats_non_json_success_body_as_ok(monkeypatch):
    """A 2xx response whose body isn't valid JSON must still be treated as success."""
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.json_body = None  # _FakeResponse.json() raises ValueError
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = "not json"
    monkeypatch.setattr("obs.adapters.message.providers.telegram.httpx.AsyncClient", _FakeAsyncClient)

    result = await TelegramProvider().send(
        provider_config={"enabled": True, "bot_token": "secret", "targets": {}},
        target_name="chat",
        target_config={"chat_id": "123"},
        title=None,
        message="Hello",
        context={},
    )

    assert result.ok is True


@pytest.mark.asyncio
async def test_sevenio_provider_posts_voice_payload(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.json_body = None
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = "100"
    monkeypatch.setattr("obs.adapters.message.providers.sevenio.httpx.AsyncClient", _FakeAsyncClient)

    result = await SevenIoProvider().send(
        provider_config={"enabled": True, "api_key": "key", "sender": "OBS", "targets": {}},
        target_name="voice",
        target_config={"to": "+4100000000", "channel": "voice", "sender": "Home"},
        title="Alarm",
        message="Door",
        context={},
    )

    assert result.ok is True
    url, kwargs, _timeout = _FakeAsyncClient.calls[0]
    assert url == "https://gateway.seven.io/api/voice"
    assert kwargs["headers"] == {"X-Api-Key": "key", "Accept": "application/json"}
    assert kwargs["data"] == {"to": "+4100000000", "text": "Alarm: Door", "from": "Home"}


@pytest.mark.asyncio
async def test_sevenio_provider_reports_body_failure(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = "101"
    _FakeAsyncClient.json_body = None
    monkeypatch.setattr("obs.adapters.message.providers.sevenio.httpx.AsyncClient", _FakeAsyncClient)

    result = await SevenIoProvider().send(
        provider_config={"enabled": True, "api_key": "key", "targets": {}},
        target_name="sms",
        target_config={"to": "+4100000000", "channel": "sms"},
        title=None,
        message="Door",
        context={},
    )

    assert result.ok is False
    assert result.detail == "seven.io code 101"


@pytest.mark.asyncio
async def test_sevenio_provider_reports_json_success_false(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = ""
    _FakeAsyncClient.json_body = {"messages": [{"success": True}, {"success": False}]}
    monkeypatch.setattr("obs.adapters.message.providers.sevenio.httpx.AsyncClient", _FakeAsyncClient)

    result = await SevenIoProvider().send(
        provider_config={"enabled": True, "api_key": "key", "targets": {}},
        target_name="sms",
        target_config={"to": "+4100000000", "channel": "sms"},
        title=None,
        message="Door",
        context={},
    )

    assert result.ok is False
    assert result.detail == "seven.io response success=false"


@pytest.mark.asyncio
async def test_sevenio_provider_reports_json_success_error_code(monkeypatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.text = ""
    _FakeAsyncClient.json_body = {"success": "101"}
    monkeypatch.setattr("obs.adapters.message.providers.sevenio.httpx.AsyncClient", _FakeAsyncClient)

    result = await SevenIoProvider().send(
        provider_config={"enabled": True, "api_key": "key", "targets": {}},
        target_name="sms",
        target_config={"to": "+4100000000", "channel": "sms"},
        title=None,
        message="Door",
        context={},
    )

    assert result.ok is False
    assert result.detail == "seven.io response success=false"


@pytest.mark.asyncio
async def test_initialization_event_does_not_send_message(bus, dummy_provider, monkeypatch):
    """Save-time seeding by the logic initialization pass (issue #1031) is
    not a value change — no notification may be sent for it."""
    dp_id = uuid.uuid4()
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry(_Dp(dp_id)))
    adapter = MessageAdapter(
        event_bus=bus,
        config={"providers": {"dummy": {"enabled": True, "targets": {"default": {"id": "x"}}}}},
    )
    binding = _message_binding(dp_id)
    await adapter.reload_bindings([binding])

    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=29.4, quality="good", source_adapter="logic", initialization=True))
    await _drain_sends(adapter)

    dummy_provider.send.assert_not_awaited()

    # A real event afterwards still notifies
    await adapter._on_value_event(DataValueEvent(datapoint_id=dp_id, value=30.1, quality="good", source_adapter="test"))
    await _drain_sends(adapter)
    dummy_provider.send.assert_awaited_once()

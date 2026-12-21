"""
Unit-Tests für den ioBroker Adapter.

Keine echte ioBroker-Instanz erforderlich — Socket.IO-Client wird gemockt.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from obs.adapters.iobroker.adapter import (
    WATCHDOG_SUBSCRIBE_WARNING_DETAIL,
    IoBrokerAdapter,
    IoBrokerAdapterConfig,
    _coerce_iobroker_value,
    _EngineIOQueueFilter,
)
from obs.core.event_bus import ORIGIN_IOBROKER_STATE, AdapterStatusEvent, DataValueEvent, EventOrigin
from tests.adapters.conftest import make_binding


@pytest.fixture
def adapter(mock_bus):
    a = IoBrokerAdapter(
        event_bus=mock_bus,
        config={
            "host": "192.168.1.50",
            "port": 8084,
            "username": "obs",
            "password": "secret",
            "ssl": False,
            "path": "/socket.io",
        },
    )
    socket = MagicMock()
    socket.connected = True
    socket.call = AsyncMock()
    socket.disconnect = AsyncMock()
    a._socket = socket
    a._cfg = a.config_schema(**a._config)
    return a


class TestCoerceIoBrokerValue:
    def test_boolean_strings(self):
        assert _coerce_iobroker_value("true") is True
        assert _coerce_iobroker_value("false") is False
        assert _coerce_iobroker_value("on") is True
        assert _coerce_iobroker_value("off") is False

    def test_numbers(self):
        assert _coerce_iobroker_value("42") == 42
        assert _coerce_iobroker_value("22.5") == pytest.approx(22.5)

    def test_json_object(self):
        assert _coerce_iobroker_value('{"val": 12}') == {"val": 12}

    def test_non_numeric_non_json_string_returned_as_is(self):
        assert _coerce_iobroker_value("Hello World") == "Hello World"


class TestCallSocket:
    @pytest.mark.asyncio
    async def test_callback_tuple_returns_value(self, adapter):
        adapter._socket.call = AsyncMock(return_value=[None, {"val": 21.5}])

        result = await adapter._call_socket("getState", "foo")

        assert result == {"val": 21.5}
        adapter._socket.call.assert_awaited_once_with("getState", "foo", timeout=10.0)

    @pytest.mark.asyncio
    async def test_callback_error_raises(self, adapter):
        adapter._socket.call = AsyncMock(return_value=["not allowed", None])

        with pytest.raises(RuntimeError):
            await adapter._call_socket("getState", "foo")

    def test_connected_property_uses_engineio_state(self, adapter):
        adapter._socket.connected = False
        adapter._socket.eio = MagicMock()
        adapter._socket.eio.state = "connected"

        assert adapter.connected is True


class TestRead:
    @pytest.mark.asyncio
    async def test_get_state_extracts_val(self, adapter):
        binding = make_binding({"state_id": "0_userdata.0.temp"})
        adapter._socket.call = AsyncMock(return_value=[None, {"val": 21.5, "ack": True}])

        value = await adapter.read(binding)

        assert value == pytest.approx(21.5)
        adapter._socket.call.assert_awaited_once_with("getState", "0_userdata.0.temp", timeout=10.0)

    @pytest.mark.asyncio
    async def test_get_state_text_is_coerced(self, adapter):
        binding = make_binding({"state_id": "hm-rpc.0.foo.STATE"})
        adapter._socket.call = AsyncMock(return_value=[None, "true"])

        value = await adapter.read(binding)

        assert value is True


class TestStateChange:
    @pytest.mark.asyncio
    async def test_state_change_publishes_bound_state(self, adapter, mock_bus):
        binding = make_binding({"state_id": "0_userdata.0.temp", "source_data_type": "float"})
        adapter._state_map["0_userdata.0.temp"] = [binding]

        await adapter._on_state_change_event("0_userdata.0.temp", {"val": "21.75"})

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.value == pytest.approx(21.75)
        assert event.quality == "good"
        assert event.datapoint_id == binding.datapoint_id
        assert event.origin == EventOrigin(kind=ORIGIN_IOBROKER_STATE, address="0_userdata.0.temp")  # #1472
        assert event.source_adapter == "IOBROKER"

    @pytest.mark.asyncio
    async def test_state_change_send_on_change_skips_duplicate_values(self, adapter, mock_bus):
        binding = make_binding(
            {"state_id": "0_userdata.0.light", "source_data_type": "bool"},
            send_on_change=True,
        )
        adapter._state_map["0_userdata.0.light"] = [binding]

        await adapter._on_state_change_event("0_userdata.0.light", {"val": True})
        await adapter._on_state_change_event("0_userdata.0.light", {"val": True})
        await adapter._on_state_change_event("0_userdata.0.light", {"val": False})

        assert mock_bus.publish.call_count == 2
        assert mock_bus.publish.await_args_list[0].args[0].value is True
        assert mock_bus.publish.await_args_list[1].args[0].value is False

    @pytest.mark.asyncio
    async def test_state_change_min_delta_skips_small_numeric_changes(self, adapter, mock_bus):
        binding = make_binding(
            {"state_id": "0_userdata.0.temp", "source_data_type": "float"},
            send_min_delta=1.0,
        )
        adapter._state_map["0_userdata.0.temp"] = [binding]

        await adapter._on_state_change_event("0_userdata.0.temp", {"val": 20.0})
        await adapter._on_state_change_event("0_userdata.0.temp", {"val": 20.5})
        await adapter._on_state_change_event("0_userdata.0.temp", {"val": 21.1})

        assert mock_bus.publish.call_count == 2
        assert mock_bus.publish.await_args_list[0].args[0].value == pytest.approx(20.0)
        assert mock_bus.publish.await_args_list[1].args[0].value == pytest.approx(21.1)

    @pytest.mark.asyncio
    async def test_publish_binding_value_accepts_time_values(self, adapter, mock_bus):
        binding = make_binding({"state_id": "0_userdata.0.time"})

        await adapter._publish_binding_value(binding, time(10, 30, 0))

        event = mock_bus.publish.call_args[0][0]
        assert event.value == time(10, 30, 0)
        assert event.quality == "good"

    @pytest.mark.asyncio
    async def test_unknown_state_ignored(self, adapter, mock_bus):
        await adapter._on_state_change_event("unknown.state", {"val": 1})

        mock_bus.publish.assert_not_called()


class TestSubscribe:
    @staticmethod
    def _data_events(mock_bus):
        return [call.args[0] for call in mock_bus.publish.await_args_list if isinstance(call.args[0], DataValueEvent)]

    @pytest.mark.asyncio
    async def test_subscribe_uses_state_list_and_initial_read(self, adapter, mock_bus):
        binding = make_binding({"state_id": "0_userdata.0.temp"})
        adapter._state_map["0_userdata.0.temp"] = [binding]
        adapter._socket.call = AsyncMock(
            side_effect=[
                [None, None],  # subscribe
                [None, {"val": 22.0}],  # getState initial read
            ]
        )

        await adapter._subscribe_bound_states()

        assert adapter._socket.call.await_args_list[0].args == (
            "subscribe",
            ["0_userdata.0.temp"],
        )
        event = self._data_events(mock_bus)[-1]
        assert event.value == pytest.approx(22.0)

    @pytest.mark.asyncio
    async def test_watchdog_resync_skips_unchanged_initial_values(self, adapter, mock_bus):
        binding = make_binding({"state_id": "0_userdata.0.temp"})
        adapter._state_map["0_userdata.0.temp"] = [binding]
        adapter._socket.call = AsyncMock(
            side_effect=[
                [None, None],
                [None, {"val": 22.0}],
                [None, None],
                [None, {"val": 22.0}],
            ]
        )

        await adapter._subscribe_bound_states(force_publish_initial=True)
        await adapter._subscribe_bound_states(force_publish_initial=False)

        assert len(self._data_events(mock_bus)) == 1

    @pytest.mark.asyncio
    async def test_watchdog_resync_publishes_changed_initial_values(self, adapter, mock_bus):
        binding = make_binding({"state_id": "0_userdata.0.temp"})
        adapter._state_map["0_userdata.0.temp"] = [binding]
        adapter._socket.call = AsyncMock(
            side_effect=[
                [None, None],
                [None, {"val": 22.0}],
                [None, None],
                [None, {"val": 23.0}],
            ]
        )

        await adapter._subscribe_bound_states(force_publish_initial=True)
        await adapter._subscribe_bound_states(force_publish_initial=False)

        assert len(self._data_events(mock_bus)) == 2
        event = self._data_events(mock_bus)[-1]
        assert event.value == pytest.approx(23.0)

    @pytest.mark.asyncio
    async def test_watchdog_resync_skips_failed_reads(self, adapter, mock_bus):
        binding = make_binding({"state_id": "0_userdata.0.light", "source_data_type": "bool"})
        adapter._state_map["0_userdata.0.light"] = [binding]
        adapter._socket.call = AsyncMock(
            side_effect=[
                [None, None],
                [None, {"val": True}],
                [None, None],
                TimeoutError("temporary getState timeout"),
            ]
        )

        await adapter._subscribe_bound_states(force_publish_initial=True)
        await adapter._subscribe_bound_states(force_publish_initial=False)

        events = self._data_events(mock_bus)
        assert len(events) == 1
        assert events[0].value is True

    @pytest.mark.asyncio
    async def test_initial_read_seeds_source_filter_state(self, adapter, mock_bus):
        binding = make_binding({"state_id": "0_userdata.0.light"}, send_on_change=True)
        adapter._state_map["0_userdata.0.light"] = [binding]
        adapter._socket.call = AsyncMock(
            side_effect=[
                [None, None],
                [None, {"val": True}],
            ]
        )

        await adapter._subscribe_bound_states(force_publish_initial=True)
        await adapter._on_state_change_event("0_userdata.0.light", {"val": True})

        assert len(self._data_events(mock_bus)) == 1

    @pytest.mark.asyncio
    async def test_subscribe_marks_connected_when_engineio_is_connected(self, adapter, mock_bus):
        binding = make_binding({"state_id": "0_userdata.0.temp"})
        adapter._state_map["0_userdata.0.temp"] = [binding]
        adapter._socket.connected = False
        adapter._socket.eio = MagicMock()
        adapter._socket.eio.state = "connected"
        adapter._socket.call = AsyncMock(
            side_effect=[
                [None, None],
                [None, {"val": 22.0}],
            ]
        )

        await adapter._subscribe_bound_states(force_publish_initial=True)

        status_events = [call.args[0] for call in mock_bus.publish.await_args_list if isinstance(call.args[0], AdapterStatusEvent)]
        assert status_events
        assert status_events[-1].connected is True

    @pytest.mark.asyncio
    async def test_initial_subscribe_failure_publishes_error_severity(self, adapter, mock_bus):
        binding = make_binding({"state_id": "0_userdata.0.temp"})
        adapter._state_map["0_userdata.0.temp"] = [binding]
        adapter._socket.call = AsyncMock(side_effect=RuntimeError("subscribe failed"))

        result = await adapter._subscribe_bound_states(force_publish_initial=True)

        assert result is False
        status_events = [call.args[0] for call in mock_bus.publish.await_args_list if isinstance(call.args[0], AdapterStatusEvent)]
        assert status_events[-1].severity == "error"
        assert status_events[-1].connected is False
        assert status_events[-1].detail == "Subscribe fehlgeschlagen"

    @pytest.mark.asyncio
    async def test_watchdog_subscribe_failure_publishes_warning_severity(self, adapter, mock_bus):
        binding = make_binding({"state_id": "0_userdata.0.temp"})
        adapter._state_map["0_userdata.0.temp"] = [binding]
        adapter._socket.call = AsyncMock(side_effect=RuntimeError("subscribe failed"))

        result = await adapter._subscribe_bound_states(force_publish_initial=False)

        assert result is False
        status_events = [call.args[0] for call in mock_bus.publish.await_args_list if isinstance(call.args[0], AdapterStatusEvent)]
        assert status_events[-1].severity == "warning"
        assert status_events[-1].connected is True
        assert "Subscription-Watchdog" in status_events[-1].detail


class TestReconnect:
    def test_build_socket_disables_socketio_internal_reconnect(self, adapter):
        class FakeSocket:
            def event(self, handler):
                return handler

            def on(self, _event):
                def decorator(handler):
                    return handler

                return decorator

        class FakeSocketIO:
            def __init__(self):
                self.kwargs = None

            def AsyncClient(self, **kwargs):
                self.kwargs = kwargs
                return FakeSocket()

        fake_socketio = FakeSocketIO()
        adapter._socketio = fake_socketio

        adapter._build_socket()

        assert fake_socketio.kwargs["reconnection"] is False
        assert fake_socketio.kwargs["logger"] is False
        assert fake_socketio.kwargs["engineio_logger"] is False

    @pytest.mark.asyncio
    async def test_disconnect_handler_detaches_socket_and_starts_single_reconnect(self, adapter):
        class FakeSocket:
            def event(self, handler):
                setattr(self, handler.__name__, handler)
                return handler

            def on(self, _event):
                def decorator(handler):
                    return handler

                return decorator

        socket = FakeSocket()
        adapter._socket = socket
        adapter._disconnect_requested = False
        adapter._publish_status = AsyncMock()
        adapter._ensure_reconnect_task = MagicMock()

        adapter._register_socket_handlers(socket)
        await socket.disconnect()
        await socket.disconnect()

        assert adapter._socket is None
        adapter._publish_status.assert_awaited_once_with(False, "Socket.IO getrennt", code="socketDisconnected")
        adapter._ensure_reconnect_task.assert_called_once()

    @pytest.mark.asyncio
    async def test_connect_socket_closes_stale_socket_before_replacing_it(self, adapter):
        adapter._connect_url = "http://192.168.1.50:8084"
        adapter._connect_kwargs = {"socketio_path": "socket.io"}
        stale_socket = MagicMock()
        stale_socket.connected = False
        stale_socket.disconnect = AsyncMock()
        new_socket = MagicMock()
        new_socket.connect = AsyncMock()
        adapter._socket = stale_socket
        adapter._build_socket = MagicMock(return_value=new_socket)

        connected = await adapter._connect_socket()

        assert connected is True
        stale_socket.disconnect.assert_awaited_once()
        assert adapter._socket is new_socket

    @pytest.mark.asyncio
    async def test_connect_socket_retries_open_packet_error_with_websocket(self, adapter):
        adapter._connect_url = "http://192.168.1.50:8084"
        adapter._connect_kwargs = {"socketio_path": "socket.io"}
        polling_socket = MagicMock()
        polling_socket.connect = AsyncMock(side_effect=Exception("OPEN packet not returned by server"))
        websocket_socket = MagicMock()
        websocket_socket.connect = AsyncMock()
        adapter._build_socket = MagicMock(side_effect=[polling_socket, websocket_socket])

        connected = await adapter._connect_socket()

        assert connected is True
        polling_socket.connect.assert_awaited_once_with(
            "http://192.168.1.50:8084",
            wait_timeout=10,
            socketio_path="socket.io",
        )
        websocket_socket.connect.assert_awaited_once_with(
            "http://192.168.1.50:8084",
            wait_timeout=10,
            socketio_path="socket.io",
            transports=["websocket"],
        )
        assert adapter._socket is websocket_socket
        assert adapter._connect_kwargs["transports"] == ["websocket"]

    @pytest.mark.asyncio
    async def test_connect_socket_does_not_retry_unrelated_errors(self, adapter):
        adapter._connect_url = "http://192.168.1.50:8084"
        adapter._connect_kwargs = {"socketio_path": "socket.io"}
        socket = MagicMock()
        socket.connect = AsyncMock(side_effect=Exception("connection refused"))
        adapter._build_socket = MagicMock(return_value=socket)

        connected = await adapter._connect_socket()

        assert connected is False
        assert adapter._build_socket.call_count == 1
        socket.connect.assert_awaited_once()
        assert adapter._socket is None

    @pytest.mark.asyncio
    async def test_reconnect_loop_retries_until_connect_succeeds(self, adapter, monkeypatch):
        adapter._disconnect_requested = False
        adapter._cfg = adapter.config_schema(**{**adapter._config, "reconnect_interval_seconds": 1})
        adapter._socket.connected = False
        adapter._connect_socket = AsyncMock(side_effect=[False, False, True])
        sleep_mock = AsyncMock()
        monkeypatch.setattr("obs.adapters.iobroker.adapter.asyncio.sleep", sleep_mock)

        await adapter._reconnect_loop()

        assert adapter._connect_socket.await_count == 3
        assert sleep_mock.await_count == 2

    @pytest.mark.asyncio
    async def test_reconnect_loop_stops_when_disconnect_requested(self, adapter):
        adapter._disconnect_requested = True
        adapter._cfg = adapter.config_schema(**adapter._config)
        adapter._connect_socket = AsyncMock()

        await adapter._reconnect_loop()

        adapter._connect_socket.assert_not_called()


class TestSeverityDiagnostics:
    @staticmethod
    def _status_events(mock_bus):
        return [call.args[0] for call in mock_bus.publish.await_args_list if isinstance(call.args[0], AdapterStatusEvent)]

    @staticmethod
    def _severity_events(mock_bus, severity):
        return [event for event in TestSeverityDiagnostics._status_events(mock_bus) if event.severity == severity]

    def test_socket_instability_config_defaults(self):
        cfg = IoBrokerAdapterConfig()

        assert cfg.socket_instability_threshold == 3
        assert cfg.socket_instability_window_s == 300

    @pytest.mark.asyncio
    async def test_disconnect_older_than_window_is_pruned(self, adapter, monkeypatch):
        t0 = datetime(2026, 5, 19, 12, 0, 0, tzinfo=UTC)
        adapter._cfg = adapter.config_schema(
            **{
                **adapter._config,
                "socket_instability_threshold": 3,
                "socket_instability_window_s": 300,
            }
        )

        monkeypatch.setattr(adapter, "_now", lambda: t0)
        await adapter._record_disconnect()
        monkeypatch.setattr(adapter, "_now", lambda: t0 + timedelta(seconds=301))
        await adapter._record_disconnect()

        assert list(adapter._disconnect_times) == [t0 + timedelta(seconds=301)]

    @pytest.mark.asyncio
    async def test_below_threshold_publishes_no_warning(self, adapter, mock_bus, monkeypatch):
        t0 = datetime(2026, 5, 19, 12, 0, 0, tzinfo=UTC)
        adapter._cfg = adapter.config_schema(
            **{
                **adapter._config,
                "socket_instability_threshold": 3,
                "socket_instability_window_s": 300,
            }
        )

        for offset in (0, 30):
            monkeypatch.setattr(adapter, "_now", lambda offset=offset: t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()

        assert self._severity_events(mock_bus, "warning") == []

    @pytest.mark.asyncio
    async def test_threshold_reached_publishes_single_warning(self, adapter, mock_bus, monkeypatch):
        t0 = datetime(2026, 5, 19, 12, 0, 0, tzinfo=UTC)
        adapter._cfg = adapter.config_schema(
            **{
                **adapter._config,
                "socket_instability_threshold": 3,
                "socket_instability_window_s": 300,
            }
        )

        for offset in (0, 30, 60, 90):
            monkeypatch.setattr(adapter, "_now", lambda offset=offset: t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()

        warnings = self._severity_events(mock_bus, "warning")
        assert len(warnings) == 1
        assert warnings[0].adapter_type == "IOBROKER"
        assert warnings[0].severity == "warning"
        assert "Socket.IO-Verbindung instabil" in warnings[0].detail

    @pytest.mark.asyncio
    async def test_reconnect_inside_window_keeps_warning_active(self, adapter, mock_bus, monkeypatch):
        t0 = datetime(2026, 5, 19, 12, 0, 0, tzinfo=UTC)
        adapter._cfg = adapter.config_schema(
            **{
                **adapter._config,
                "socket_instability_threshold": 3,
                "socket_instability_window_s": 300,
            }
        )

        for offset in (0, 30, 60):
            monkeypatch.setattr(adapter, "_now", lambda offset=offset: t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()

        monkeypatch.setattr(adapter, "_now", lambda: t0 + timedelta(seconds=90))
        await adapter._publish_connected_status("Verbunden mit 192.168.1.50:8084")

        assert adapter._instability_warning_active is True
        assert self._status_events(mock_bus)[-1].severity == "warning"
        assert self._status_events(mock_bus)[-1].connected is True

    @pytest.mark.asyncio
    async def test_reconnect_after_quiet_window_clears_warning(self, adapter, mock_bus, monkeypatch):
        t0 = datetime(2026, 5, 19, 12, 0, 0, tzinfo=UTC)
        adapter._cfg = adapter.config_schema(
            **{
                **adapter._config,
                "socket_instability_threshold": 3,
                "socket_instability_window_s": 300,
            }
        )

        for offset in (0, 30, 60):
            monkeypatch.setattr(adapter, "_now", lambda offset=offset: t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()

        monkeypatch.setattr(adapter, "_now", lambda: t0 + timedelta(seconds=400))
        await adapter._publish_connected_status("Verbunden mit 192.168.1.50:8084")

        assert adapter._instability_warning_active is False
        assert self._status_events(mock_bus)[-1].severity == "ok"
        assert self._status_events(mock_bus)[-1].connected is True
        assert self._status_events(mock_bus)[-1].detail == "ioBroker Socket.IO-Verbindung stabil."

    @pytest.mark.asyncio
    async def test_connect_handler_subscribe_success_keeps_recovery_status(self, adapter, mock_bus, monkeypatch):
        class FakeSocket:
            connected = True

            def __init__(self):
                self.calls = []

            def event(self, handler):
                setattr(self, handler.__name__, handler)
                return handler

            def on(self, _event):
                def decorator(handler):
                    setattr(self, handler.__name__, handler)
                    return handler

                return decorator

            async def call(self, event, *args, timeout=10.0):
                self.calls.append((event, args, timeout))
                if event == "subscribe":
                    return [None, None]
                if event == "getState":
                    return [None, {"val": 22.0}]
                raise AssertionError(f"unexpected ioBroker call: {event}")

        t0 = datetime(2026, 5, 19, 12, 0, 0, tzinfo=UTC)
        adapter._cfg = adapter.config_schema(
            **{
                **adapter._config,
                "socket_instability_threshold": 3,
                "socket_instability_window_s": 300,
            }
        )
        adapter._connect_url = "http://192.168.1.50:8084"
        binding = make_binding({"state_id": "0_userdata.0.temp"})
        adapter._state_map["0_userdata.0.temp"] = [binding]

        socket = FakeSocket()
        adapter._socket = socket
        adapter._register_socket_handlers(socket)

        for offset in (0, 30, 60):
            monkeypatch.setattr(adapter, "_now", lambda offset=offset: t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()

        monkeypatch.setattr(adapter, "_now", lambda: t0 + timedelta(seconds=400))
        await socket.connect()

        status_events = self._status_events(mock_bus)
        data_events = [call.args[0] for call in mock_bus.publish.await_args_list if isinstance(call.args[0], DataValueEvent)]
        assert status_events[-1].severity == "ok"
        assert status_events[-1].connected is True
        assert status_events[-1].detail == "ioBroker Socket.IO-Verbindung stabil."
        assert socket.calls[0][0] == "subscribe"
        assert socket.calls[0][1] == (["0_userdata.0.temp"],)
        assert socket.calls[1][0] == "getState"
        assert data_events[-1].value == pytest.approx(22.0)

    @pytest.mark.asyncio
    async def test_connect_failure_publishes_error_severity(self, mock_bus):
        adapter = IoBrokerAdapter(event_bus=mock_bus, config={"host": "127.0.0.1", "port": 8084})
        adapter._connect_socket = AsyncMock(return_value=False)
        adapter._ensure_reconnect_task = MagicMock()

        await adapter.connect()

        status_events = self._status_events(mock_bus)
        assert status_events[-1].severity == "error"
        assert status_events[-1].connected is False
        assert status_events[-1].detail == "Socket.IO Verbindung fehlgeschlagen"


class TestBrowseStates:
    @pytest.mark.asyncio
    async def test_short_query_prefers_iobroker_namespace(self, adapter):
        adapter._socket.call = AsyncMock(
            side_effect=[
                [
                    None,
                    {
                        "rows": [
                            {
                                "id": "hue.0.SZ_Hue_white_lamp_1.on",
                                "value": {
                                    "common": {
                                        "name": "Lamp on",
                                        "type": "boolean",
                                        "role": "switch.light",
                                        "write": True,
                                    }
                                },
                            },
                        ]
                    },
                ],
                [
                    None,
                    {
                        "rows": [
                            {
                                "id": "system.adapter.hue.0.alive",
                                "value": {
                                    "common": {
                                        "name": "hue alive",
                                        "type": "boolean",
                                        "role": "indicator.state",
                                        "write": False,
                                    }
                                },
                            },
                        ]
                    },
                ],
                [None, {"val": False}],
                [None, {"val": True}],
            ]
        )

        result = await adapter.browse_states("hue", 10)

        assert [item["id"] for item in result] == [
            "hue.0.SZ_Hue_white_lamp_1.on",
            "system.adapter.hue.0.alive",
        ]
        first_options = adapter._socket.call.await_args_list[0].args[1][2]
        assert first_options["startkey"] == "hue."

    @pytest.mark.asyncio
    async def test_short_query_falls_back_to_full_text(self, adapter):
        adapter._socket.call = AsyncMock(
            side_effect=[
                [None, {"rows": []}],
                [
                    None,
                    {
                        "rows": [
                            {
                                "id": "system.adapter.hue.0.alive",
                                "value": {
                                    "common": {
                                        "name": "hue alive",
                                        "type": "boolean",
                                        "role": "indicator.state",
                                    }
                                },
                            },
                        ]
                    },
                ],
                [None, {"val": True}],
            ]
        )

        result = await adapter.browse_states("alive", 10)

        assert [item["id"] for item in result] == ["system.adapter.hue.0.alive"]
        assert adapter._socket.call.await_args_list[0].args[1][2]["startkey"] == "alive."
        assert adapter._socket.call.await_args_list[1].args[1][2]["startkey"] == ""

    @pytest.mark.asyncio
    async def test_get_state_failure_during_enrichment_is_handled(self, adapter):
        """A getState failure while enriching browse results must be swallowed, not raised."""
        adapter._socket.call = AsyncMock(
            side_effect=[
                [
                    None,
                    {
                        "rows": [
                            {
                                "id": "hue.0.SZ_Hue_white_lamp_1.on",
                                "value": {
                                    "common": {
                                        "name": "Lamp on",
                                        "type": "boolean",
                                        "role": "switch.light",
                                        "write": True,
                                    }
                                },
                            },
                        ]
                    },
                ],
                [
                    None,
                    {"rows": []},
                ],
                ["not allowed", None],  # getState fails for the matched row
            ]
        )

        result = await adapter.browse_states("hue", 10)

        assert [item["id"] for item in result] == ["hue.0.SZ_Hue_white_lamp_1.on"]
        assert result[0]["value"] is None


class TestBuildSocket:
    def test_reconnection_is_disabled(self, adapter):
        mock_sio = MagicMock()
        adapter._socketio = MagicMock()
        adapter._socketio.AsyncClient = MagicMock(return_value=mock_sio)

        adapter._build_socket()

        adapter._socketio.AsyncClient.assert_called_once()
        _, kwargs = adapter._socketio.AsyncClient.call_args
        assert kwargs["reconnection"] is False

    def test_engineio_queue_filter_passes_normal_messages(self):
        f = _EngineIOQueueFilter()
        record = MagicMock()
        record.getMessage.return_value = "some other error"
        assert f.filter(record) is True

    def test_engineio_queue_filter_suppresses_queue_empty_error(self):
        f = _EngineIOQueueFilter()
        record = MagicMock()
        record.getMessage.return_value = "packet queue is empty, aborting"
        assert f.filter(record) is False


class TestWrite:
    @pytest.mark.asyncio
    async def test_set_state_write(self, adapter):
        binding = make_binding({"state_id": "0_userdata.0.light", "ack": False})
        adapter._socket.call = AsyncMock(return_value=[None, None])

        await adapter.write(binding, True)

        adapter._socket.call.assert_awaited_once_with(
            "setState",
            ("0_userdata.0.light", {"val": True, "ack": False}),
            timeout=10.0,
        )

    @pytest.mark.asyncio
    async def test_write_uses_command_state_id_and_ack(self, adapter):
        binding = make_binding(
            {
                "state_id": "device.0.light.STATE",
                "command_state_id": "device.0.light.SET",
                "ack": True,
            }
        )
        adapter._socket.call = AsyncMock(return_value=[None, None])

        await adapter.write(binding, "ON")

        adapter._socket.call.assert_awaited_once_with(
            "setState",
            ("device.0.light.SET", {"val": "ON", "ack": True}),
            timeout=10.0,
        )

    @pytest.mark.asyncio
    async def test_write_serializes_time_value_for_set_state(self, adapter):
        binding = make_binding({"state_id": "0_userdata.0.time", "ack": False})
        adapter._socket.call = AsyncMock(return_value=[None, None])

        await adapter.write(binding, time(10, 30, 0))

        adapter._socket.call.assert_awaited_once_with(
            "setState",
            ("0_userdata.0.time", {"val": "10:30:00", "ack": False}),
            timeout=10.0,
        )


@pytest.mark.asyncio
async def test_subscription_watchdog_publishes_warning_on_failure(adapter):
    """The watchdog loop emits the watchdogSubscribeFailed code when a resync raises."""
    adapter._cfg = adapter.config_schema(**{**adapter._config, "resubscribe_interval_seconds": 0})
    adapter._publish_warning_status = AsyncMock()

    async def _boom(**_kwargs):
        raise RuntimeError("subscribe failed")

    adapter._subscribe_bound_states = _boom

    task = asyncio.create_task(adapter._subscription_watchdog())
    for _ in range(10):
        await asyncio.sleep(0)
        if adapter._publish_warning_status.await_count:
            break
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    adapter._publish_warning_status.assert_awaited_with(WATCHDOG_SUBSCRIBE_WARNING_DETAIL, code="watchdogSubscribeFailed")

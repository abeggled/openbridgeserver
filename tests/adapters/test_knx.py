"""Unit tests for the KNX adapter.

Tests that require xknx (Telegram objects) are skipped automatically if
xknx is not installed — so the test suite stays green on environments
without the optional dependency.
"""

from __future__ import annotations

import asyncio
import inspect
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from xknx.core.connection_state import XknxConnectionState
from xknx.dpt import DPTArray, DPTBinary
from xknx.telegram import Telegram
from xknx.telegram.address import GroupAddress
from xknx.telegram.apci import GroupValueRead, GroupValueResponse, GroupValueWrite
from xknx.telegram.telegram import TelegramDirection

from obs.adapters.base import ConfirmationActionToken, ConfirmationOrderTracker
from obs.adapters.knx.adapter import (
    ECHO_SUPPRESSION_WINDOW_S,
    READ_INTERVAL_MAX_S,
    READ_INTERVAL_MIN_S,
    READ_POLL_START_SPREAD_S,
    STATE_CONFIRMATION_WINDOW_S,
    KnxAdapter,
    KnxAdapterConfig,
    KnxBindingConfig,
    _build_sniffer,
    _knx_connect_error_detail,
    _secure_config_from_keyfile,
    _telegram_to_bytes,
)
from obs.adapters.knx.dpt_registry import DPTRegistry
from obs.core.event_bus import AdapterStatusEvent
from tests.adapters.conftest import make_binding

# ---------------------------------------------------------------------------
# Helpers — skip markers
# ---------------------------------------------------------------------------

xknx = pytest.importorskip("xknx", reason="xknx not installed")

# ---------------------------------------------------------------------------
# KnxAdapterConfig validation
# ---------------------------------------------------------------------------


class TestKnxAdapterConfig:
    def test_defaults(self):
        cfg = KnxAdapterConfig()
        assert cfg.connection_type == "tunneling"
        assert cfg.host == "192.168.1.100"
        assert cfg.port == 3671
        assert cfg.individual_address == "1.1.255"
        assert cfg.local_ip is None
        assert cfg.multicast_group == "224.0.23.12"
        assert cfg.multicast_port == 3671
        assert cfg.user_id == 2
        assert cfg.user_password is None
        assert cfg.device_authentication_password is None
        assert cfg.backbone_key is None
        assert cfg.knxkeys_file_path is None
        assert cfg.knxkeys_password is None

    def test_tunneling_secure_fields(self):
        cfg = KnxAdapterConfig(
            connection_type="tunneling_secure",
            host="192.168.1.50",
            user_id=3,
            user_password="secret",
            device_authentication_password="devauth",
        )
        assert cfg.connection_type == "tunneling_secure"
        assert cfg.user_id == 3
        assert cfg.user_password == "secret"
        assert cfg.device_authentication_password == "devauth"

    def test_routing_secure_fields(self):
        cfg = KnxAdapterConfig(
            connection_type="routing_secure",
            backbone_key="0102030405060708090a0b0c0d0e0f10",
        )
        assert cfg.connection_type == "routing_secure"
        assert cfg.backbone_key == "0102030405060708090a0b0c0d0e0f10"

    def test_user_id_bounds(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            KnxAdapterConfig(user_id=0)
        with pytest.raises(pydantic.ValidationError):
            KnxAdapterConfig(user_id=128)

    def test_keyfile_fields(self):
        cfg = KnxAdapterConfig(
            connection_type="tunneling_secure",
            host="192.168.1.50",
            knxkeys_file_path="/data/knxkeys/abc.knxkeys",
            knxkeys_password="geheim",
            individual_address="1.1.100",
        )
        assert cfg.knxkeys_file_path == "/data/knxkeys/abc.knxkeys"
        assert cfg.knxkeys_password == "geheim"
        assert cfg.individual_address == "1.1.100"

    def test_password_fields_in_json_schema(self):
        """Passwort-Felder müssen format=password im JSON-Schema haben."""
        schema = KnxAdapterConfig.model_json_schema()
        props = schema["properties"]
        for field_name in (
            "user_password",
            "device_authentication_password",
            "backbone_key",
            "knxkeys_password",
        ):
            assert props[field_name].get("format") == "password", f"{field_name} muss format=password im Schema haben"

    def test_individual_address_default(self):
        cfg = KnxAdapterConfig()
        assert cfg.individual_address == "1.1.255"

    def test_individual_address_custom(self):
        cfg = KnxAdapterConfig(individual_address="2.3.10")
        assert cfg.individual_address == "2.3.10"

    def test_local_ip_for_routing(self):
        cfg = KnxAdapterConfig(connection_type="routing", local_ip="192.168.1.5")
        assert cfg.local_ip == "192.168.1.5"

    def test_routing_multicast_defaults(self):
        cfg = KnxAdapterConfig(connection_type="routing")
        assert cfg.multicast_group == "224.0.23.12"
        assert cfg.multicast_port == 3671

    def test_routing_custom_multicast(self):
        cfg = KnxAdapterConfig(connection_type="routing_secure", multicast_group="239.0.0.1")
        assert cfg.multicast_group == "239.0.0.1"

    def test_tunneling_tcp(self):
        cfg = KnxAdapterConfig(connection_type="tunneling_tcp", host="10.0.0.1", port=3671)
        assert cfg.connection_type == "tunneling_tcp"
        assert cfg.host == "10.0.0.1"


# ---------------------------------------------------------------------------
# _do_connect — SecureConfig Aufbau (ohne echte Netzwerkverbindung)
# ---------------------------------------------------------------------------


class TestDoConnectSecure:
    @pytest.mark.asyncio
    async def test_routing_secure_missing_backbone_key_publishes_error(self, mock_bus):
        """routing_secure ohne backbone_key → Status-Fehler, kein Absturz."""
        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={"connection_type": "routing_secure", "host": "239.0.0.1"},
        )
        await adapter._do_connect()

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.connected is False
        assert "backbone_key" in event.detail.lower() or "backbone" in event.detail.lower()

    @pytest.mark.asyncio
    async def test_routing_secure_keyfile_without_backbone_publishes_error(self, mock_bus, monkeypatch):
        """Keyfile yields no backbone entry → knxNoBackboneKeyInKeyfile code (issue #779)."""
        import obs.adapters.knx.adapter as knx_mod

        monkeypatch.setattr(knx_mod, "_secure_config_from_keyfile", lambda *a, **k: None)
        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={
                "connection_type": "routing_secure",
                "host": "239.0.0.1",
                "knxkeys_file_path": "/tmp/does-not-matter.knxkeys",
                "knxkeys_password": "pw",
            },
        )
        await adapter._do_connect()

        event = mock_bus.publish.call_args[0][0]
        assert event.connected is False
        assert event.detail_code == "knxNoBackboneKeyInKeyfile"

    @pytest.mark.asyncio
    async def test_routing_secure_invalid_backbone_key_publishes_error(self, mock_bus):
        """routing_secure mit ungültigem Hex → Status-Fehler, kein Absturz."""
        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={
                "connection_type": "routing_secure",
                "host": "239.0.0.1",
                "backbone_key": "KEIN-HEX",
            },
        )
        await adapter._do_connect()

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.connected is False


# ---------------------------------------------------------------------------
# Config validation
# ---------------------------------------------------------------------------


class TestKnxBindingConfig:
    def test_defaults(self):
        bc = KnxBindingConfig(group_address="1/2/3")
        assert bc.dpt_id == "DPT1.001"
        assert bc.state_group_address is None
        assert bc.respond_to_read is False

    def test_custom_values(self):
        bc = KnxBindingConfig(
            group_address="5/6/7",
            dpt_id="DPT9.001",
            state_group_address="5/6/8",
            respond_to_read=True,
        )
        assert bc.group_address == "5/6/7"
        assert bc.dpt_id == "DPT9.001"
        assert bc.state_group_address == "5/6/8"
        assert bc.respond_to_read is True

    def test_read_interval_defaults_to_disabled(self):
        assert KnxBindingConfig(group_address="1/2/3").read_interval_s is None

    @pytest.mark.parametrize("interval", [0, READ_INTERVAL_MIN_S, 3600, READ_INTERVAL_MAX_S])
    def test_read_interval_accepts_off_and_bounds(self, interval):
        assert KnxBindingConfig(group_address="1/2/3", read_interval_s=interval).read_interval_s == interval

    @pytest.mark.parametrize("interval", [-1, 1, READ_INTERVAL_MIN_S - 1, READ_INTERVAL_MAX_S + 1, 10**12])
    def test_read_interval_rejects_negative_and_out_of_bounds(self, interval):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            KnxBindingConfig(group_address="1/2/3", read_interval_s=interval)


# ---------------------------------------------------------------------------
# _telegram_to_bytes
# ---------------------------------------------------------------------------


class TestTelegramToBytes:
    def _make_telegram(self, ga: str, raw_bytes: bytes) -> Telegram:
        return Telegram(
            destination_address=GroupAddress(ga),
            payload=GroupValueWrite(DPTArray(list(raw_bytes))),
        )

    def _make_bool_telegram(self, ga: str, bit: int) -> Telegram:
        return Telegram(
            destination_address=GroupAddress(ga),
            payload=GroupValueWrite(DPTBinary(bit)),
        )

    def test_dpt_array_two_bytes(self):
        t = self._make_telegram("1/2/3", b"\x0c\x7a")
        result = _telegram_to_bytes(t)
        assert isinstance(result, bytes)
        assert result == b"\x0c\x7a"

    def test_dpt_array_single_byte(self):
        t = self._make_telegram("1/2/3", b"\xff")
        result = _telegram_to_bytes(t)
        assert result == b"\xff"

    def test_dpt_binary_true(self):
        t = self._make_bool_telegram("0/0/1", 1)
        result = _telegram_to_bytes(t)
        assert isinstance(result, bytes)
        assert len(result) == 1

    def test_dpt_binary_false(self):
        t = self._make_bool_telegram("0/0/1", 0)
        result = _telegram_to_bytes(t)
        assert isinstance(result, bytes)
        assert result == b"\x00"


# ---------------------------------------------------------------------------
# _on_telegram — DataValueEvent dispatch
# ---------------------------------------------------------------------------


class TestOnTelegram:
    def _make_adapter(self, mock_bus) -> KnxAdapter:
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        return adapter

    def _make_telegram(self, ga: str, raw_bytes: bytes) -> Telegram:
        return Telegram(
            destination_address=GroupAddress(ga),
            payload=GroupValueWrite(DPTArray(list(raw_bytes))),
        )

    @pytest.mark.asyncio
    async def test_known_ga_fires_data_value_event(self, mock_bus):
        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")  # Temperature, 2-byte float
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})

        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        # Encode 21.5 °C
        raw = dpt.encoder(21.5)
        telegram = self._make_telegram("1/2/3", raw)

        await adapter._on_telegram(telegram)

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.datapoint_id == binding.datapoint_id
        assert abs(event.value - 21.5) < 0.1
        assert event.quality == "good"
        assert event.source_adapter == "KNX"

    @pytest.mark.asyncio
    async def test_unknown_ga_does_not_fire_event(self, mock_bus):
        adapter = self._make_adapter(mock_bus)
        # _ga_source_map is empty → GA unknown
        # KNX middle group is 0-7, use valid address 2/7/255
        telegram = self._make_telegram("2/7/255", b"\x00\x00")

        await adapter._on_telegram(telegram)

        mock_bus.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_group_value_read_does_not_fire_value_event(self, mock_bus):
        """GroupValueRead triggers _handle_read_request, never DataValueEvent."""
        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            payload=GroupValueRead(),
        )

        await adapter._on_telegram(telegram)

        mock_bus.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_group_value_response_fires_event(self, mock_bus):
        """GroupValueResponse is treated the same as GroupValueWrite."""
        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        raw = dpt.encoder(10.0)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            payload=GroupValueResponse(DPTArray(list(raw))),
        )

        await adapter._on_telegram(telegram)

        assert mock_bus.publish.called

    @pytest.mark.asyncio
    async def test_boolean_dpt1_decoded_correctly(self, mock_bus):
        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT1.001")  # Switch
        binding = make_binding({"group_address": "0/0/1", "dpt_id": "DPT1.001"})
        adapter._ga_source_map["0/0/1"] = [(binding, dpt)]

        raw = dpt.encoder(True)
        telegram = Telegram(
            destination_address=GroupAddress("0/0/1"),
            payload=GroupValueWrite(DPTBinary(raw[0])),
        )

        await adapter._on_telegram(telegram)

        event = mock_bus.publish.call_args[0][0]
        assert event.value is True
        assert event.quality == "good"

    @pytest.mark.asyncio
    async def test_multiple_bindings_on_same_ga_all_get_event(self, mock_bus):
        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        b1 = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        b2 = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_source_map["1/2/3"] = [(b1, dpt), (b2, dpt)]

        raw = dpt.encoder(5.0)
        telegram = self._make_telegram("1/2/3", raw)
        await adapter._on_telegram(telegram)

        assert mock_bus.publish.call_count == 2


# ---------------------------------------------------------------------------
# DPTRegistry
# ---------------------------------------------------------------------------


class TestDPTRegistry:
    def test_get_known_dpt(self):
        dpt = DPTRegistry.get("DPT9.001")
        assert dpt.dpt_id == "DPT9.001"
        assert dpt.data_type == "FLOAT"

    def test_get_unknown_returns_fallback(self):
        dpt = DPTRegistry.get("NONEXISTENT.999")
        assert dpt.dpt_id == "UNKNOWN"

    def test_dpt1_encoder_decoder_round_trip(self):
        dpt = DPTRegistry.get("DPT1.001")
        for val in (True, False):
            assert dpt.decoder(dpt.encoder(val)) == val

    def test_dpt9_encoder_decoder_round_trip(self):
        dpt = DPTRegistry.get("DPT9.001")
        val = 21.5
        assert abs(dpt.decoder(dpt.encoder(val)) - val) < 0.1


# ---------------------------------------------------------------------------
# Tunnel-Pool overload detection — issue #466
# ---------------------------------------------------------------------------


def _warning_events(mock_bus) -> list[AdapterStatusEvent]:
    return [c.args[0] for c in mock_bus.publish.call_args_list if isinstance(c.args[0], AdapterStatusEvent) and c.args[0].severity == "warning"]


def _ok_status_events(mock_bus) -> list[AdapterStatusEvent]:
    return [c.args[0] for c in mock_bus.publish.call_args_list if isinstance(c.args[0], AdapterStatusEvent) and c.args[0].severity == "ok"]


class TestTunnelOverloadDetection:
    """Issue #466: detect repeated KNX/IP tunnel disconnects (pool overload)
    and surface them as a visible AdapterStatusEvent with severity=warning."""

    def _make_adapter(self, mock_bus, *, threshold: int = 3, window_s: int = 300) -> KnxAdapter:
        return KnxAdapter(
            event_bus=mock_bus,
            config={
                "host": "127.0.0.1",
                "tunnel_overload_threshold": threshold,
                "tunnel_overload_window_s": window_s,
            },
        )

    def _pin_now(self, monkeypatch, adapter: KnxAdapter, when: datetime) -> None:
        monkeypatch.setattr(adapter, "_now", lambda: when)

    # ------------------------------------------------------------------
    # Config schema
    # ------------------------------------------------------------------

    def test_config_defaults_match_issue_spec(self):
        cfg = KnxAdapterConfig()
        assert cfg.tunnel_overload_threshold == 3
        assert cfg.tunnel_overload_window_s == 300

    def test_config_accepts_custom_values(self):
        cfg = KnxAdapterConfig(tunnel_overload_threshold=5, tunnel_overload_window_s=600)
        assert cfg.tunnel_overload_threshold == 5
        assert cfg.tunnel_overload_window_s == 600

    # ------------------------------------------------------------------
    # Sliding window
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_disconnect_older_than_window_is_pruned(self, mock_bus, monkeypatch):
        adapter = self._make_adapter(mock_bus, threshold=3, window_s=300)
        t0 = datetime(2026, 5, 15, 12, 0, 0, tzinfo=UTC)

        self._pin_now(monkeypatch, adapter, t0)
        await adapter._record_disconnect()
        self._pin_now(monkeypatch, adapter, t0 + timedelta(seconds=301))
        await adapter._record_disconnect()

        # The first event aged out — only the most recent one remains.
        assert len(adapter._disconnect_times) == 1
        assert adapter._disconnect_times[0] == t0 + timedelta(seconds=301)

    # ------------------------------------------------------------------
    # Warning publication
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_below_threshold_publishes_no_warning(self, mock_bus, monkeypatch):
        adapter = self._make_adapter(mock_bus, threshold=3, window_s=300)
        t0 = datetime(2026, 5, 15, 12, 0, 0, tzinfo=UTC)

        for offset in (0, 30):
            self._pin_now(monkeypatch, adapter, t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()

        assert _warning_events(mock_bus) == []

    @pytest.mark.asyncio
    async def test_threshold_reached_publishes_warning_status(self, mock_bus, monkeypatch):
        adapter = self._make_adapter(mock_bus, threshold=3, window_s=300)
        t0 = datetime(2026, 5, 15, 12, 0, 0, tzinfo=UTC)

        for offset in (0, 30, 60):
            self._pin_now(monkeypatch, adapter, t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()

        warnings = _warning_events(mock_bus)
        assert len(warnings) == 1
        evt = warnings[0]
        assert evt.adapter_type == "KNX"
        assert evt.severity == "warning"
        # Issue #466 wording — the GUI/admin uses detail verbatim.
        assert "Tunnel" in evt.detail
        assert "anderem Client" in evt.detail or "anderer Client" in evt.detail

    @pytest.mark.asyncio
    async def test_further_disconnects_do_not_republish_warning(self, mock_bus, monkeypatch):
        adapter = self._make_adapter(mock_bus, threshold=3, window_s=300)
        t0 = datetime(2026, 5, 15, 12, 0, 0, tzinfo=UTC)

        for offset in (0, 30, 60, 90, 120):
            self._pin_now(monkeypatch, adapter, t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()

        # Exactly one warning event — no spam while overload persists.
        assert len(_warning_events(mock_bus)) == 1

    # ------------------------------------------------------------------
    # Recovery
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_connected_after_quiet_period_clears_warning(self, mock_bus, monkeypatch):
        adapter = self._make_adapter(mock_bus, threshold=3, window_s=300)
        t0 = datetime(2026, 5, 15, 12, 0, 0, tzinfo=UTC)

        for offset in (0, 30, 60):
            self._pin_now(monkeypatch, adapter, t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()
        assert len(_warning_events(mock_bus)) == 1

        # Window passes without further disconnects, then xknx reports CONNECTED.
        self._pin_now(monkeypatch, adapter, t0 + timedelta(seconds=400))
        await adapter._record_reconnect()

        # A status event with severity="ok" must be published exactly once on recovery.
        ok_events = _ok_status_events(mock_bus)
        assert len(ok_events) >= 1
        assert ok_events[-1].severity == "ok"
        assert adapter._warning_active is False

    @pytest.mark.asyncio
    async def test_reconnect_during_active_window_does_not_clear_warning(self, mock_bus, monkeypatch):
        adapter = self._make_adapter(mock_bus, threshold=3, window_s=300)
        t0 = datetime(2026, 5, 15, 12, 0, 0, tzinfo=UTC)

        for offset in (0, 30, 60):
            self._pin_now(monkeypatch, adapter, t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()
        ok_before = len(_ok_status_events(mock_bus))

        # Ping-pong reconnect still inside the window — must NOT publish an ok event.
        self._pin_now(monkeypatch, adapter, t0 + timedelta(seconds=90))
        await adapter._record_reconnect()

        assert adapter._warning_active is True
        assert len(_ok_status_events(mock_bus)) == ok_before

    # ------------------------------------------------------------------
    # xknx callback wiring
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_xknx_disconnected_callback_records_event(self, mock_bus, monkeypatch):
        adapter = self._make_adapter(mock_bus, threshold=3, window_s=300)
        t0 = datetime(2026, 5, 15, 12, 0, 0, tzinfo=UTC)
        self._pin_now(monkeypatch, adapter, t0)

        # The xknx ConnectionManager calls the sync callback in the main event loop.
        adapter._on_xknx_connection_state(XknxConnectionState.DISCONNECTED)
        # Allow the scheduled async record task to run.
        await asyncio.sleep(0)

        assert len(adapter._disconnect_times) == 1

    @pytest.mark.asyncio
    async def test_xknx_disconnected_callback_preserves_pending_transmissions(
        self,
        mock_bus,
    ):
        adapter = self._make_adapter(mock_bus, threshold=3, window_s=300)
        adapter._pending_transmissions[123] = (
            object(),
            "1/2/3",
            None,
            b"\x01",
            True,
            False,
        )

        adapter._on_xknx_connection_state(XknxConnectionState.DISCONNECTED)
        await asyncio.sleep(0)

        assert 123 in adapter._pending_transmissions

    @pytest.mark.asyncio
    async def test_xknx_connected_callback_runs_reconnect_handler(self, mock_bus, monkeypatch):
        adapter = self._make_adapter(mock_bus, threshold=3, window_s=300)
        t0 = datetime(2026, 5, 15, 12, 0, 0, tzinfo=UTC)

        # First trip the warning, then advance time past the window.
        for offset in (0, 30, 60):
            self._pin_now(monkeypatch, adapter, t0 + timedelta(seconds=offset))
            await adapter._record_disconnect()

        self._pin_now(monkeypatch, adapter, t0 + timedelta(seconds=400))
        adapter._on_xknx_connection_state(XknxConnectionState.CONNECTED)
        await asyncio.sleep(0)

        assert adapter._warning_active is False
        assert any(e.severity == "ok" for e in _ok_status_events(mock_bus))

    @pytest.mark.asyncio
    async def test_xknx_connecting_callback_is_ignored(self, mock_bus, monkeypatch):
        adapter = self._make_adapter(mock_bus, threshold=3, window_s=300)
        t0 = datetime(2026, 5, 15, 12, 0, 0, tzinfo=UTC)
        self._pin_now(monkeypatch, adapter, t0)

        adapter._on_xknx_connection_state(XknxConnectionState.CONNECTING)
        await asyncio.sleep(0)

        assert len(adapter._disconnect_times) == 0
        assert _warning_events(mock_bus) == []


# ---------------------------------------------------------------------------
# _now() and set_value_getter()
# ---------------------------------------------------------------------------


class TestKnxAdapterMiscSetters:
    def test_now_returns_utc_datetime(self):
        from datetime import UTC

        result = KnxAdapter._now()
        assert result.tzinfo is UTC

    def test_set_value_getter(self, mock_bus):
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})

        def getter(_dp_id):
            return None

        adapter.set_value_getter(getter)
        assert adapter._value_getter is getter


# ---------------------------------------------------------------------------
# _prune_disconnects — TypeError/ValueError fallback
# ---------------------------------------------------------------------------


class TestPruneDisconnectsEdgeCases:
    @pytest.mark.asyncio
    async def test_invalid_window_type_falls_back_to_300(self, mock_bus, monkeypatch):
        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={"host": "127.0.0.1", "tunnel_overload_window_s": "not-a-number"},
        )
        from datetime import UTC, datetime

        now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
        monkeypatch.setattr(adapter, "_now", lambda: now)
        # Should not raise — TypeError path uses 300 s default
        await adapter._record_disconnect()
        assert len(adapter._disconnect_times) == 1

    @pytest.mark.asyncio
    async def test_invalid_threshold_type_falls_back_to_3(self, mock_bus, monkeypatch):
        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={"host": "127.0.0.1", "tunnel_overload_threshold": None},
        )
        from datetime import UTC, datetime

        now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
        monkeypatch.setattr(adapter, "_now", lambda: now)
        await adapter._record_disconnect()
        assert len(adapter._disconnect_times) == 1


# ---------------------------------------------------------------------------
# connect() / disconnect() lifecycle (mocked xknx)
# ---------------------------------------------------------------------------


class TestKnxAdapterConnectDisconnect:
    def _make_mock_xknx(self):
        from unittest.mock import AsyncMock, MagicMock

        mock = MagicMock()
        mock.start = AsyncMock()
        mock.stop = AsyncMock()
        mock.telegrams = MagicMock()
        mock.telegrams.put = AsyncMock()
        mock.devices = MagicMock()
        mock.devices.__iter__ = MagicMock(return_value=iter([]))
        mock.devices.async_add = MagicMock()
        mock.devices.async_remove = MagicMock()
        return mock

    @pytest.mark.asyncio
    async def test_connect_tunneling_publishes_connected(self, mock_bus, monkeypatch):
        from unittest.mock import patch

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1", "port": 3671})
        mock_xknx_instance = self._make_mock_xknx()

        with patch("xknx.XKNX", return_value=mock_xknx_instance):
            await adapter._do_connect()

        assert mock_xknx_instance.start.called
        events = [c.args[0] for c in mock_bus.publish.call_args_list]
        connected = [e for e in events if hasattr(e, "connected") and e.connected]
        assert connected

    @pytest.mark.asyncio
    async def test_connect_routing_publishes_connected(self, mock_bus):
        from unittest.mock import patch

        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={
                "connection_type": "routing",
                "multicast_group": "224.0.23.12",
                "multicast_port": 3671,
                "individual_address": "1.1.1",
            },
        )
        mock_xknx_instance = self._make_mock_xknx()

        with patch("xknx.XKNX", return_value=mock_xknx_instance):
            await adapter._do_connect()

        assert mock_xknx_instance.start.called
        events = [c.args[0] for c in mock_bus.publish.call_args_list]
        connected = [e for e in events if hasattr(e, "connected") and e.connected]
        assert connected

    @pytest.mark.asyncio
    async def test_connect_failure_publishes_error(self, mock_bus):
        from unittest.mock import AsyncMock, MagicMock, patch

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        failing_mock = MagicMock()
        failing_mock.start = AsyncMock(side_effect=ConnectionRefusedError("refused"))
        failing_mock.stop = AsyncMock()
        failing_mock.devices = MagicMock()
        failing_mock.devices.__iter__ = MagicMock(return_value=iter([]))

        with patch("xknx.XKNX", return_value=failing_mock):
            await adapter._do_connect()

        events = [c.args[0] for c in mock_bus.publish.call_args_list]
        error_events = [e for e in events if hasattr(e, "connected") and not e.connected]
        assert error_events

    @pytest.mark.asyncio
    async def test_do_connect_tunneling_secure_keyfile(self, mock_bus):
        from unittest.mock import MagicMock, patch

        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={
                "connection_type": "tunneling_secure",
                "host": "192.168.1.50",
                "knxkeys_file_path": "/tmp/test.knxkeys",
                "knxkeys_password": "secret",
            },
        )
        mock_xknx_instance = self._make_mock_xknx()
        mock_secure_config = MagicMock()
        mock_secure_config.knxkeys_file_path = None

        with (
            patch("xknx.XKNX", return_value=mock_xknx_instance),
            patch("obs.adapters.knx.adapter._secure_config_from_keyfile", return_value=(mock_secure_config, "1.1.100")),
        ):
            await adapter._do_connect()

        assert mock_xknx_instance.start.called

    @pytest.mark.asyncio
    async def test_do_connect_tunneling_secure_manual(self, mock_bus):
        from unittest.mock import MagicMock, patch

        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={
                "connection_type": "tunneling_secure",
                "host": "192.168.1.50",
                "user_id": 3,
                "user_password": "userpass",
                "device_authentication_password": "devauth",
            },
        )
        mock_xknx_instance = self._make_mock_xknx()
        mock_secure_config = MagicMock()

        with patch("xknx.XKNX", return_value=mock_xknx_instance), patch("xknx.io.SecureConfig", return_value=mock_secure_config):
            await adapter._do_connect()

        assert mock_xknx_instance.start.called

    @pytest.mark.asyncio
    async def test_do_connect_routing_secure_valid_backbone(self, mock_bus):
        from unittest.mock import MagicMock, patch

        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={
                "connection_type": "routing_secure",
                "backbone_key": "0102030405060708090a0b0c0d0e0f10",
            },
        )
        mock_xknx_instance = self._make_mock_xknx()
        mock_secure_config = MagicMock()

        with patch("xknx.XKNX", return_value=mock_xknx_instance), patch("xknx.io.SecureConfig", return_value=mock_secure_config):
            await adapter._do_connect()

        assert mock_xknx_instance.start.called

    @pytest.mark.asyncio
    async def test_connect_cleans_up_previous_xknx(self, mock_bus):
        from unittest.mock import patch

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        old_xknx = self._make_mock_xknx()
        adapter._xknx = old_xknx

        new_xknx = self._make_mock_xknx()
        with patch("xknx.XKNX", return_value=new_xknx):
            await adapter._do_connect()

        old_xknx.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_reconnect_preserves_transmitted_markers_for_scheduled_dispatch(
        self,
        mock_bus,
    ):
        from unittest.mock import patch

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        old_xknx = self._make_mock_xknx()
        adapter._xknx = old_xknx
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        adapter._bindings = [binding]
        adapter._monotonic = lambda: 100.0
        dpt = DPTRegistry.get("DPT9.001")
        raw = dpt.encoder(5.0)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            direction=TelegramDirection.OUTGOING,
            payload=GroupValueWrite(DPTArray(list(raw))),
        )
        recent_write = adapter._remember_outbound_write(
            binding,
            "1/2/3",
            bytes(raw),
            50.0,
            written_at=100.0,
        )
        adapter._outgoing_confirmation_owners[id(telegram)] = (
            str(binding.id),
            100.0,
            telegram,
            recent_write,
        )
        signature = adapter._confirmation_binding_signature(binding)
        adapter._local_read_responses[1] = (
            object(),
            str(binding.id),
            str(binding.datapoint_id),
            signature,
            100.0,
        )
        adapter._local_read_responses[2] = (
            object(),
            str(binding.id),
            str(binding.datapoint_id),
            signature,
            None,
        )
        adapter._invalidated_transmissions[3] = (
            object(),
            str(binding.id),
            str(binding.datapoint_id),
            100.0,
        )
        adapter._invalidated_transmissions[4] = (
            object(),
            str(binding.id),
            str(binding.datapoint_id),
            None,
        )
        adapter._pending_transmissions[5] = (
            binding,
            "1/2/3",
            None,
            bytes(raw),
            50.0,
            False,
            adapter._confirmation_binding_signature(binding),
        )

        new_xknx = self._make_mock_xknx()
        with patch("xknx.XKNX", return_value=new_xknx):
            await adapter._do_connect()

        assert id(telegram) in adapter._outgoing_confirmation_owners
        assert set(adapter._local_read_responses) == {1}
        assert set(adapter._invalidated_transmissions) == {3}
        assert adapter._pending_transmissions == {}

        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]
        await adapter._on_telegram(telegram)

        event = mock_bus.publish.call_args.args[0]
        assert event.value == 50.0
        assert event.suppress_write_propagation is True

    @pytest.mark.asyncio
    async def test_disconnect_stops_xknx(self, mock_bus):
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        mock_xknx_instance = self._make_mock_xknx()
        adapter._xknx = mock_xknx_instance

        await adapter.disconnect()

        mock_xknx_instance.stop.assert_called_once()
        assert adapter._xknx is None
        assert adapter._stopped is True

    @pytest.mark.asyncio
    async def test_disconnect_preserves_owner_until_scheduled_dispatch_finishes(
        self,
        mock_bus,
    ):
        from unittest.mock import AsyncMock

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]
        raw = dpt.encoder(5.0)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            direction=TelegramDirection.OUTGOING,
            payload=GroupValueWrite(DPTArray(list(raw))),
        )
        recent_write = adapter._remember_outbound_write(
            binding,
            "1/2/3",
            bytes(raw),
            50.0,
        )
        adapter._outgoing_confirmation_owners[id(telegram)] = (
            str(binding.id),
            recent_write[0],
            telegram,
            recent_write,
        )

        async def stop_after_dispatch():
            assert id(telegram) in adapter._outgoing_confirmation_owners
            await adapter._on_telegram(telegram)

        mock_xknx = self._make_mock_xknx()
        mock_xknx.stop = AsyncMock(side_effect=stop_after_dispatch)
        adapter._xknx = mock_xknx

        await adapter.disconnect()

        event = mock_bus.publish.call_args_list[0].args[0]
        assert event.value == 50.0
        assert event.suppress_write_propagation is True
        assert adapter._outgoing_confirmation_owners == {}

    @pytest.mark.asyncio
    async def test_disconnect_cancels_reconnect_task(self, mock_bus):
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        mock_xknx_instance = self._make_mock_xknx()
        adapter._xknx = mock_xknx_instance

        adapter._reconnect_task = asyncio.ensure_future(asyncio.sleep(1000))
        await adapter.disconnect()

        assert adapter._reconnect_task is None

    @pytest.mark.asyncio
    async def test_disconnect_cancels_echo_cleanup_task(self, mock_bus):
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        adapter._echo_cleanup_task = asyncio.ensure_future(asyncio.sleep(1000))

        await adapter.disconnect()

        assert adapter._echo_cleanup_task is None

    @pytest.mark.asyncio
    async def test_disconnect_without_xknx_is_safe(self, mock_bus):
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        # _xknx is None — should not raise
        await adapter.disconnect()
        assert adapter._stopped is True

    @pytest.mark.asyncio
    async def test_connect_starts_reconnect_loop(self, mock_bus):
        from unittest.mock import patch

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        mock_xknx_instance = self._make_mock_xknx()

        with patch("xknx.XKNX", return_value=mock_xknx_instance):
            await adapter.connect()

        assert adapter._reconnect_task is not None
        assert not adapter._reconnect_task.done()
        assert adapter._echo_cleanup_task is not None
        assert not adapter._echo_cleanup_task.done()
        await adapter.disconnect()


# ---------------------------------------------------------------------------
# _on_bindings_reloaded — GA map building
# ---------------------------------------------------------------------------


class TestOnBindingsReloaded:
    def _make_adapter(self, mock_bus, bindings=None):
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        adapter._bindings = bindings or []
        return adapter

    @pytest.mark.asyncio
    async def test_no_xknx_builds_map_only(self, mock_bus):
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="SOURCE")
        adapter = self._make_adapter(mock_bus, [binding])
        # _xknx is None → builds map but returns early
        await adapter._on_bindings_reloaded()
        assert "1/2/3" in adapter._ga_source_map

    @pytest.mark.asyncio
    async def test_reload_preserves_confirmation_state_for_unchanged_binding(self, mock_bus):
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="BOTH")
        replacement = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="BOTH")
        replacement.id = binding.id
        replacement.datapoint_id = binding.datapoint_id
        replacement.enabled = binding.enabled
        adapter = self._make_adapter(mock_bus, [replacement])
        signature = adapter._confirmation_binding_signature(binding)
        adapter._recent_writes[(str(binding.id), "1/2/3")] = deque(
            [(100.0, b"\x01", True, False, signature)],
        )
        adapter._pending_transmissions[123] = (
            binding,
            "1/2/3",
            None,
            b"\x01",
            True,
            False,
            signature,
        )

        await adapter._on_bindings_reloaded()

        assert len(adapter._recent_writes[(str(binding.id), "1/2/3")]) == 1
        assert 123 in adapter._pending_transmissions
        assert adapter._pending_transmissions[123][0] is replacement

    @pytest.mark.asyncio
    async def test_reload_drops_confirmation_state_for_changed_binding(self, mock_bus):
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="BOTH")
        adapter = self._make_adapter(mock_bus, [binding])
        adapter._remember_outbound_write(binding, "1/2/3", b"\x01", True)
        signature = adapter._confirmation_binding_signature(binding)
        adapter._pending_transmissions[123] = (
            binding,
            "1/2/3",
            None,
            b"\x01",
            True,
            False,
            signature,
        )
        binding.config = {"group_address": "1/2/4", "dpt_id": "DPT9.001"}

        await adapter._on_bindings_reloaded()

        assert adapter._recent_writes == {}
        assert adapter._pending_transmissions == {}
        assert adapter._invalidated_transmissions == {
            123: (None, str(binding.id), str(binding.datapoint_id), None),
        }

    @pytest.mark.asyncio
    async def test_reload_tombstones_changed_binding_telegram_until_dispatch(self, mock_bus):
        original = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        replacement = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.2",
        )
        replacement.id = original.id
        replacement.datapoint_id = original.datapoint_id
        replacement.enabled = original.enabled
        adapter = self._make_adapter(mock_bus, [replacement])
        dpt = DPTRegistry.get("DPT9.001")
        raw = dpt.encoder(5.0)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            direction=TelegramDirection.OUTGOING,
            payload=GroupValueWrite(DPTArray(list(raw))),
        )
        adapter._pending_transmissions[id(telegram)] = (
            original,
            "1/2/3",
            None,
            bytes(raw),
            50.0,
            False,
            adapter._confirmation_binding_signature(original),
        )
        adapter._pending_telegram_refs[id(telegram)] = telegram

        await adapter._on_bindings_reloaded()
        adapter._on_telegram_transmitted(telegram)
        await adapter._on_telegram(telegram)

        mock_bus.publish.assert_not_awaited()
        assert adapter._pending_transmissions == {}
        assert adapter._invalidated_transmissions == {}

    @pytest.mark.asyncio
    async def test_invalidated_write_still_publishes_to_other_datapoint_peer(self, mock_bus):
        original = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        replacement = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.2",
        )
        replacement.id = original.id
        replacement.datapoint_id = original.datapoint_id
        replacement.enabled = original.enabled
        peer = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="SOURCE",
        )
        adapter = self._make_adapter(mock_bus, [replacement, peer])
        dpt = DPTRegistry.get("DPT9.001")
        raw = dpt.encoder(5.0)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            direction=TelegramDirection.OUTGOING,
            payload=GroupValueWrite(DPTArray(list(raw))),
        )
        adapter._pending_transmissions[id(telegram)] = (
            original,
            "1/2/3",
            None,
            bytes(raw),
            50.0,
            False,
            adapter._confirmation_binding_signature(original),
        )
        adapter._pending_telegram_refs[id(telegram)] = telegram

        await adapter._on_bindings_reloaded()
        adapter._on_telegram_transmitted(telegram)
        await adapter._on_telegram(telegram)

        mock_bus.publish.assert_awaited_once()
        event = mock_bus.publish.call_args.args[0]
        assert event.binding_id == peer.id
        assert event.suppress_write_propagation is False
        assert adapter._invalidated_transmissions == {}

    @pytest.mark.asyncio
    async def test_invalidated_write_suppresses_reassigned_binding(self, mock_bus):
        original = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        replacement = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.2",
        )
        replacement.id = original.id
        replacement.enabled = original.enabled
        adapter = self._make_adapter(mock_bus, [replacement])
        dpt = DPTRegistry.get("DPT9.001")
        raw = dpt.encoder(5.0)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            direction=TelegramDirection.OUTGOING,
            payload=GroupValueWrite(DPTArray(list(raw))),
        )
        adapter._pending_transmissions[id(telegram)] = (
            original,
            "1/2/3",
            None,
            bytes(raw),
            50.0,
            False,
            adapter._confirmation_binding_signature(original),
        )
        adapter._pending_telegram_refs[id(telegram)] = telegram

        await adapter._on_bindings_reloaded()
        adapter._on_telegram_transmitted(telegram)
        await adapter._on_telegram(telegram)

        mock_bus.publish.assert_not_awaited()
        assert adapter._invalidated_transmissions == {}

    @pytest.mark.asyncio
    async def test_reload_tombstones_transmitted_confirmation_until_dispatch(self, mock_bus):
        original = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        replacement = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.2",
        )
        replacement.id = original.id
        replacement.datapoint_id = original.datapoint_id
        replacement.enabled = original.enabled
        adapter = self._make_adapter(mock_bus, [replacement])
        dpt = DPTRegistry.get("DPT9.001")
        raw = dpt.encoder(5.0)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            direction=TelegramDirection.OUTGOING,
            payload=GroupValueWrite(DPTArray(list(raw))),
        )
        adapter._pending_transmissions[id(telegram)] = (
            original,
            "1/2/3",
            None,
            bytes(raw),
            50.0,
            False,
            adapter._confirmation_binding_signature(original),
        )
        adapter._pending_telegram_refs[id(telegram)] = telegram
        adapter._on_telegram_transmitted(telegram)

        await adapter._on_bindings_reloaded()
        await adapter._on_telegram(telegram)

        mock_bus.publish.assert_not_awaited()
        assert adapter._recent_writes == {}
        assert adapter._outgoing_confirmation_owners == {}
        assert adapter._invalidated_transmissions == {}

    @pytest.mark.asyncio
    async def test_reload_tombstones_delayed_state_feedback_for_changed_binding(
        self,
        mock_bus,
    ):
        original = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.1",
        )
        replacement = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.2",
        )
        replacement.id = original.id
        replacement.datapoint_id = original.datapoint_id
        replacement.enabled = original.enabled
        peer = make_binding(
            {"group_address": "1/2/4", "dpt_id": "DPT9.001"},
            direction="SOURCE",
        )
        adapter = self._make_adapter(mock_bus, [replacement, peer])
        dpt = DPTRegistry.get("DPT9.001")
        raw = dpt.encoder(5.0)
        adapter._remember_outbound_write(
            original,
            "1/2/4",
            bytes(raw),
            50.0,
            written_at=adapter._monotonic(),
        )

        await adapter._on_bindings_reloaded()
        delayed_state = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=GroupValueWrite(DPTArray(list(raw))),
        )
        await adapter._on_telegram(delayed_state)

        mock_bus.publish.assert_awaited_once()
        event = mock_bus.publish.call_args.args[0]
        assert event.binding_id == peer.id
        assert event.suppress_write_propagation is False
        assert adapter._invalidated_state_confirmations == {}

    @pytest.mark.asyncio
    async def test_newer_live_state_confirmation_supersedes_reload_tombstone(
        self,
        mock_bus,
    ):
        original = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.1",
        )
        replacement = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.2",
        )
        replacement.id = original.id
        replacement.datapoint_id = original.datapoint_id
        replacement.enabled = original.enabled
        adapter = self._make_adapter(mock_bus, [replacement])
        now = [100.0]
        adapter._monotonic = lambda: now[0]
        dpt = DPTRegistry.get("DPT9.001")
        raw = bytes(dpt.encoder(5.0))
        adapter._remember_outbound_write(
            original,
            "1/2/4",
            raw,
            50.0,
            written_at=100.0,
        )

        await adapter._on_bindings_reloaded()
        now[0] = 101.0
        adapter._remember_outbound_write(
            replacement,
            "1/2/4",
            raw,
            60.0,
            written_at=101.0,
        )
        state = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=GroupValueWrite(DPTArray(list(raw))),
        )

        await adapter._on_telegram(state)

        mock_bus.publish.assert_awaited_once()
        event = mock_bus.publish.call_args.args[0]
        assert event.binding_id == replacement.id
        assert event.value == 60.0
        assert event.suppress_write_propagation is True
        assert adapter._invalidated_state_confirmations == {}

    def test_invalidated_state_feedback_tombstone_expires(self, mock_bus):
        adapter = self._make_adapter(mock_bus)
        now = [100.0]
        adapter._monotonic = lambda: now[0]
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        recent_write = adapter._remember_outbound_write(
            binding,
            "1/2/4",
            b"\x01",
            True,
        )
        adapter._remember_invalidated_state_confirmation(
            str(binding.id),
            "1/2/4",
            recent_write,
        )

        now[0] += STATE_CONFIRMATION_WINDOW_S + 0.1

        assert adapter._consume_invalidated_state_confirmation("1/2/4", b"\x01") is None
        assert adapter._invalidated_state_confirmations == {}

    @pytest.mark.asyncio
    async def test_source_binding_added_to_source_map(self, mock_bus):
        binding = make_binding({"group_address": "2/3/4", "dpt_id": "DPT1.001"}, direction="SOURCE")
        adapter = self._make_adapter(mock_bus, [binding])
        await adapter._on_bindings_reloaded()
        assert "2/3/4" in adapter._ga_source_map

    @pytest.mark.asyncio
    async def test_dest_only_binding_not_in_source_map(self, mock_bus):
        binding = make_binding({"group_address": "3/4/5", "dpt_id": "DPT1.001"}, direction="DEST")
        adapter = self._make_adapter(mock_bus, [binding])
        await adapter._on_bindings_reloaded()
        assert "3/4/5" not in adapter._ga_source_map

    @pytest.mark.asyncio
    async def test_both_direction_binding_in_source_map(self, mock_bus):
        binding = make_binding({"group_address": "4/5/6", "dpt_id": "DPT9.001"}, direction="BOTH")
        adapter = self._make_adapter(mock_bus, [binding])
        await adapter._on_bindings_reloaded()
        assert "4/5/6" in adapter._ga_source_map

    @pytest.mark.asyncio
    async def test_state_group_address_added_to_source_map(self, mock_bus):
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001", "state_group_address": "1/2/4"},
            direction="SOURCE",
        )
        adapter = self._make_adapter(mock_bus, [binding])
        await adapter._on_bindings_reloaded()
        assert "1/2/3" in adapter._ga_source_map
        assert "1/2/4" in adapter._ga_source_map

    @pytest.mark.asyncio
    async def test_identical_state_group_address_is_not_registered_twice(self, mock_bus):
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001", "state_group_address": "1/2/3"},
            direction="BOTH",
        )
        adapter = self._make_adapter(mock_bus, [binding])

        await adapter._on_bindings_reloaded()

        assert adapter._ga_source_map["1/2/3"] == [
            (binding, DPTRegistry.get("DPT9.001")),
        ]

    @pytest.mark.asyncio
    async def test_respond_to_read_adds_to_respond_map(self, mock_bus):
        binding = make_binding(
            {"group_address": "5/6/7", "dpt_id": "DPT1.001", "respond_to_read": True},
            direction="SOURCE",
        )
        adapter = self._make_adapter(mock_bus, [binding])
        await adapter._on_bindings_reloaded()
        assert "5/6/7" in adapter._ga_respond_map

    @pytest.mark.asyncio
    async def test_invalid_binding_config_is_skipped(self, mock_bus):
        binding = make_binding({"bad_field": "no_group_address"}, direction="SOURCE")
        adapter = self._make_adapter(mock_bus, [binding])
        await adapter._on_bindings_reloaded()
        # No crash, map remains empty
        assert len(adapter._ga_source_map) == 0

    @pytest.mark.asyncio
    async def test_with_xknx_and_empty_ga_map_returns_early(self, mock_bus):
        from unittest.mock import MagicMock

        adapter = self._make_adapter(mock_bus, [])
        mock_xknx = MagicMock()
        mock_xknx.devices.__iter__ = MagicMock(return_value=iter([]))
        mock_xknx.devices.async_add = MagicMock()
        mock_xknx.devices.async_remove = MagicMock()
        adapter._xknx = mock_xknx
        # _ga_source_map will be empty → should return early without building sniffer
        await adapter._on_bindings_reloaded()
        mock_xknx.devices.async_add.assert_not_called()

    @pytest.mark.asyncio
    async def test_sniffer_setup_details_are_logged_at_debug_only(self, mock_bus, caplog):
        """The GA lists hold thousands of entries for large projects (#1622)."""
        import logging
        from unittest.mock import MagicMock, patch

        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="SOURCE")
        adapter = self._make_adapter(mock_bus, [binding])
        adapter._xknx = MagicMock()
        adapter._xknx.devices.__iter__ = MagicMock(side_effect=lambda: iter([]))

        caplog.set_level(logging.DEBUG, logger="obs.adapters.knx.adapter")
        with patch("obs.adapters.knx.adapter._build_sniffer", return_value=MagicMock()):
            await adapter._on_bindings_reloaded()

        records = [r for r in caplog.records if r.name == "obs.adapters.knx.adapter"]
        messages = "\n".join(r.getMessage() for r in records)
        for part in (
            "1 source GAs from 1 bindings",
            "sniffer created",
            "auto-registration skipped",
            "after explicit async_add",
            "sniffer registered",
        ):
            assert part in messages
        assert {r.levelno for r in records} == {logging.DEBUG}

    @pytest.mark.asyncio
    async def test_with_xknx_builds_and_registers_sniffer(self, mock_bus):
        from unittest.mock import MagicMock, patch

        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="SOURCE")
        adapter = self._make_adapter(mock_bus, [binding])

        mock_xknx = MagicMock()
        mock_xknx.devices.__iter__ = MagicMock(return_value=iter([]))
        mock_xknx.devices.async_add = MagicMock()
        mock_xknx.devices.async_remove = MagicMock()
        adapter._xknx = mock_xknx

        with patch("obs.adapters.knx.adapter._build_sniffer") as mock_build:
            mock_sniffer = MagicMock()
            mock_build.return_value = mock_sniffer
            # Simulate device count unchanged → explicit async_add call
            mock_xknx.devices.__len__ = MagicMock(return_value=0)
            await adapter._on_bindings_reloaded()

        assert mock_build.called

    @pytest.mark.asyncio
    async def test_old_sniffer_removed_on_reload(self, mock_bus):
        from unittest.mock import MagicMock, patch

        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="SOURCE")
        adapter = self._make_adapter(mock_bus, [binding])

        mock_xknx = MagicMock()
        mock_xknx.devices.__iter__ = MagicMock(return_value=iter([]))
        mock_xknx.devices.async_add = MagicMock()
        mock_xknx.devices.async_remove = MagicMock()
        adapter._xknx = mock_xknx

        old_sniffer = MagicMock()
        adapter._sniffer = old_sniffer

        with patch("obs.adapters.knx.adapter._build_sniffer", return_value=MagicMock()):
            await adapter._on_bindings_reloaded()

        mock_xknx.devices.async_remove.assert_called_once_with(old_sniffer)


# ---------------------------------------------------------------------------
# read() and write() — mocked xknx.telegrams
# ---------------------------------------------------------------------------


class TestKnxReadWrite:
    def _make_adapter_with_xknx(self, mock_bus):
        from unittest.mock import AsyncMock, MagicMock

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        mock_xknx = MagicMock()
        mock_xknx.telegrams = MagicMock()
        mock_xknx.telegrams.put = AsyncMock()
        adapter._xknx = mock_xknx
        return adapter, mock_xknx

    @pytest.mark.asyncio
    async def test_read_puts_telegram_on_queue(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        result = await adapter.read(binding)
        assert mock_xknx.telegrams.put.called
        assert result is None

    @pytest.mark.asyncio
    async def test_read_uses_state_group_address_when_set(self, mock_bus):

        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001", "state_group_address": "1/2/4"})
        await adapter.read(binding)
        telegram = mock_xknx.telegrams.put.call_args[0][0]
        assert str(telegram.destination_address) == "1/2/4"

    @pytest.mark.asyncio
    async def test_read_without_xknx_returns_none(self, mock_bus):
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        result = await adapter.read(binding)
        assert result is None

    @pytest.mark.asyncio
    async def test_write_boolean_puts_dpt_binary(self, mock_bus):
        from xknx.dpt import DPTBinary

        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding({"group_address": "0/0/1", "dpt_id": "DPT1.001"})
        await adapter.write(binding, True)
        assert mock_xknx.telegrams.put.called
        telegram = mock_xknx.telegrams.put.call_args[0][0]
        assert isinstance(telegram.payload.value, DPTBinary)

    @pytest.mark.asyncio
    async def test_write_float_puts_dpt_array(self, mock_bus):
        from xknx.dpt import DPTArray

        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        await adapter.write(binding, 21.5)
        assert mock_xknx.telegrams.put.called
        telegram = mock_xknx.telegrams.put.call_args[0][0]
        assert isinstance(telegram.payload.value, DPTArray)

    @pytest.mark.asyncio
    async def test_write_dpt3_dimming_puts_dpt_binary_with_value(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT3.007"})
        await adapter.write(binding, 11)
        telegram = mock_xknx.telegrams.put.call_args[0][0]
        assert isinstance(telegram.payload.value, DPTBinary)
        assert telegram.payload.value.value == 11

    @pytest.mark.asyncio
    async def test_write_dpt2_puts_dpt_binary(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT2.001"})
        await adapter.write(binding, 1)
        telegram = mock_xknx.telegrams.put.call_args[0][0]
        assert isinstance(telegram.payload.value, DPTBinary)

    @pytest.mark.asyncio
    async def test_action_token_is_claimed_by_first_published_confirmation(self, mock_bus):
        stalled_adapter, stalled_xknx = self._make_adapter_with_xknx(mock_bus)
        healthy_adapter, healthy_xknx = self._make_adapter_with_xknx(mock_bus)
        stalled_binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
        )
        healthy_binding = make_binding(
            {"group_address": "1/2/4", "dpt_id": "DPT9.001"},
            direction="BOTH",
        )
        dpt = DPTRegistry.get("DPT9.001")
        stalled_adapter._ga_source_map["1/2/3"] = [(stalled_binding, dpt)]
        healthy_adapter._ga_source_map["1/2/4"] = [(healthy_binding, dpt)]
        action_token = ConfirmationActionToken()

        await stalled_adapter.write_with_context(
            stalled_binding,
            5.0,
            logical_value=50.0,
            confirmation_action_token=action_token,
        )
        stalled_telegram = stalled_xknx.telegrams.put.call_args[0][0]
        await healthy_adapter.write_with_context(
            healthy_binding,
            5.0,
            logical_value=50.0,
            confirmation_action_token=action_token,
        )
        healthy_telegram = healthy_xknx.telegrams.put.call_args[0][0]

        stalled_adapter._on_telegram_transmitted(stalled_telegram)
        healthy_adapter._on_telegram_transmitted(healthy_telegram)
        await healthy_adapter._on_telegram(healthy_telegram)

        healthy_event = mock_bus.publish.call_args_list[-1].args[0]
        assert healthy_event.suppress_action_triggers is False

        await stalled_adapter._on_telegram(stalled_telegram)

        stalled_event = mock_bus.publish.call_args_list[-1].args[0]
        assert stalled_event.suppress_action_triggers is True

    @pytest.mark.asyncio
    async def test_state_feedback_claims_action_when_command_is_not_dispatched(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map = {
            "1/2/3": [(binding, dpt)],
            "1/2/4": [(binding, dpt)],
        }

        await adapter.write_with_context(
            binding,
            5.0,
            logical_value=50.0,
            confirmation_action_token=ConfirmationActionToken(),
        )
        command = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(command)
        state_confirmation = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=command.payload,
        )

        await adapter._on_telegram(state_confirmation)
        await adapter._on_telegram(command)

        state_event, command_event = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert state_event.suppress_action_triggers is False
        assert command_event.suppress_action_triggers is True

    @pytest.mark.asyncio
    async def test_write_order_rejects_stale_confirmation_from_other_adapter(self, mock_bus):
        slow_adapter, slow_xknx = self._make_adapter_with_xknx(mock_bus)
        fast_adapter, fast_xknx = self._make_adapter_with_xknx(mock_bus)
        slow_binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        fast_binding = make_binding(
            {"group_address": "1/2/4", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        fast_binding.datapoint_id = slow_binding.datapoint_id
        dpt = DPTRegistry.get("DPT9.001")
        slow_adapter._ga_source_map["1/2/3"] = [(slow_binding, dpt)]
        fast_adapter._ga_source_map["1/2/4"] = [(fast_binding, dpt)]
        order_tracker = ConfirmationOrderTracker()
        older_order = order_tracker.issue(slow_binding.datapoint_id)
        newer_order = order_tracker.issue(slow_binding.datapoint_id)

        await slow_adapter.write_with_context(
            slow_binding,
            20.0,
            logical_value=200.0,
            confirmation_write_order=older_order,
        )
        slow_telegram = slow_xknx.telegrams.put.call_args[0][0]
        await fast_adapter.write_with_context(
            fast_binding,
            21.0,
            logical_value=210.0,
            confirmation_write_order=newer_order,
        )
        fast_telegram = fast_xknx.telegrams.put.call_args[0][0]

        fast_adapter._on_telegram_transmitted(fast_telegram)
        await fast_adapter._on_telegram(fast_telegram)
        slow_adapter._on_telegram_transmitted(slow_telegram)
        await slow_adapter._on_telegram(slow_telegram)

        mock_bus.publish.assert_awaited_once()
        event = mock_bus.publish.call_args.args[0]
        assert event.value == 210.0

    @pytest.mark.asyncio
    async def test_abandoned_newer_queue_does_not_reject_transmitted_confirmation(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        adapter._ga_source_map["1/2/3"] = [
            (binding, DPTRegistry.get("DPT9.001")),
        ]
        order_tracker = ConfirmationOrderTracker()
        older_order = order_tracker.issue(binding.datapoint_id)

        await adapter.write_with_context(
            binding,
            20.0,
            logical_value=200.0,
            confirmation_write_order=older_order,
        )
        older_telegram = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(older_telegram)

        newer_order = order_tracker.issue(binding.datapoint_id)
        await adapter.write_with_context(
            binding,
            21.0,
            logical_value=210.0,
            confirmation_write_order=newer_order,
        )
        adapter._pending_transmissions.clear()  # reconnect drops the unsent queue

        await adapter._on_telegram(older_telegram)

        event = mock_bus.publish.call_args.args[0]
        assert event.value == 200.0

    @pytest.mark.asyncio
    async def test_unpublishable_newer_transmission_does_not_reject_older_confirmation(
        self,
        mock_bus,
    ):
        healthy_adapter, healthy_xknx = self._make_adapter_with_xknx(mock_bus)
        stalled_adapter, stalled_xknx = self._make_adapter_with_xknx(mock_bus)
        healthy_binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
        )
        stalled_binding = make_binding(
            {"group_address": "1/2/4", "dpt_id": "DPT9.001"},
            direction="BOTH",
        )
        stalled_binding.datapoint_id = healthy_binding.datapoint_id
        healthy_adapter._ga_source_map["1/2/3"] = [
            (healthy_binding, DPTRegistry.get("DPT9.001")),
        ]
        order_tracker = ConfirmationOrderTracker()
        older_order = order_tracker.issue(healthy_binding.datapoint_id)
        newer_order = order_tracker.issue(healthy_binding.datapoint_id)

        await healthy_adapter.write_with_context(
            healthy_binding,
            5.0,
            logical_value=50.0,
            confirmation_write_order=older_order,
        )
        older_telegram = healthy_xknx.telegrams.put.call_args.args[0]
        await stalled_adapter.write_with_context(
            stalled_binding,
            6.0,
            logical_value=60.0,
            confirmation_write_order=newer_order,
        )
        newer_telegram = stalled_xknx.telegrams.put.call_args.args[0]

        healthy_adapter._on_telegram_transmitted(older_telegram)
        stalled_adapter._on_telegram_transmitted(newer_telegram)
        await healthy_adapter._on_telegram(older_telegram)

        mock_bus.publish.assert_awaited_once()
        event = mock_bus.publish.call_args.args[0]
        assert event.value == 50.0
        assert event.suppress_write_propagation is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("value_formula", "value_map"),
        [
            ("x * 0.1", None),
            (None, {"50.0": "5.0"}),
        ],
    )
    async def test_both_binding_publishes_state_only_untransformed_confirmations(
        self,
        mock_bus,
        value_formula,
        value_map,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula=value_formula,
            value_map=value_map,
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map = {
            "1/2/3": [(binding, dpt)],
            "1/2/4": [(binding, dpt)],
        }

        await adapter.write_with_context(
            binding,
            5.0,
            logical_value=50.0,
        )
        command_echo = mock_xknx.telegrams.put.call_args[0][0]
        state_echo = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=command_echo.payload,
        )

        adapter._on_telegram_transmitted(command_echo)
        await adapter._on_telegram(command_echo)
        await adapter._on_telegram(state_echo)

        assert mock_bus.publish.call_count == 2
        events = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert all(abs(event.value - 50.0) < 0.1 for event in events)
        assert all(event.suppress_write_propagation is True for event in events)
        assert events[0].suppress_action_triggers is False
        assert events[1].suppress_action_triggers is True

    @pytest.mark.asyncio
    async def test_matching_confirmation_is_consumed_only_once(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        await adapter.write_with_context(
            binding,
            5.0,
            logical_value=50.0,
        )
        telegram = mock_xknx.telegrams.put.call_args[0][0]
        incoming_confirmation = Telegram(
            destination_address=telegram.destination_address,
            direction=TelegramDirection.INCOMING,
            payload=telegram.payload,
        )
        adapter._on_telegram_transmitted(telegram)
        await adapter._on_telegram(telegram)
        await adapter._on_telegram(incoming_confirmation)

        first_event, second_event = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert first_event.value == 50.0
        assert first_event.suppress_write_propagation is True
        assert abs(second_event.value - 0.5) < 0.1
        assert second_event.suppress_write_propagation is False

    @pytest.mark.asyncio
    async def test_rapid_writes_preserve_each_pending_confirmation(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        await adapter.write_with_context(
            binding,
            20.0,
            logical_value=200.0,
        )
        older_telegram = mock_xknx.telegrams.put.call_args[0][0]
        await adapter.write_with_context(
            binding,
            21.0,
            logical_value=210.0,
        )
        latest_telegram = mock_xknx.telegrams.put.call_args[0][0]

        adapter._on_telegram_transmitted(older_telegram)
        adapter._on_telegram_transmitted(latest_telegram)
        await adapter._on_telegram(older_telegram)
        await adapter._on_telegram(latest_telegram)

        older_event, latest_event = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert older_event.value == 200.0
        assert older_event.suppress_write_propagation is True
        assert latest_event.value == 210.0
        assert latest_event.suppress_write_propagation is True
        assert adapter._recent_writes == {}

    @pytest.mark.asyncio
    async def test_same_raw_outgoing_confirmation_uses_its_write_context(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        adapter._ga_source_map["1/2/3"] = [
            (binding, DPTRegistry.get("DPT9.001")),
        ]
        order_tracker = ConfirmationOrderTracker()
        older_order = order_tracker.issue(binding.datapoint_id)
        newer_order = order_tracker.issue(binding.datapoint_id)

        await adapter.write_with_context(
            binding,
            5.0,
            logical_value=50.0,
            confirmation_write_order=older_order,
        )
        older_telegram = mock_xknx.telegrams.put.call_args.args[0]
        await adapter.write_with_context(
            binding,
            5.0,
            logical_value=60.0,
            confirmation_write_order=newer_order,
        )
        newer_telegram = mock_xknx.telegrams.put.call_args.args[0]

        adapter._on_telegram_transmitted(older_telegram)
        adapter._on_telegram_transmitted(newer_telegram)
        await adapter._on_telegram(newer_telegram)

        mock_bus.publish.assert_awaited_once()
        event = mock_bus.publish.call_args.args[0]
        assert event.value == 60.0
        assert event.suppress_write_propagation is True

    @pytest.mark.asyncio
    async def test_ordered_state_confirmations_ignore_transmission_timestamp_order(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        older_binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        newer_binding = make_binding(
            {
                "group_address": "1/2/5",
                "state_group_address": "1/2/6",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        newer_binding.datapoint_id = older_binding.datapoint_id
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map = {
            "1/2/4": [(older_binding, dpt)],
            "1/2/6": [(newer_binding, dpt)],
        }
        now = [100.0]
        adapter._monotonic = lambda: now[0]
        order_tracker = ConfirmationOrderTracker()
        older_order = order_tracker.issue(older_binding.datapoint_id)
        newer_order = order_tracker.issue(newer_binding.datapoint_id)

        await adapter.write_with_context(
            older_binding,
            5.0,
            logical_value=50.0,
            confirmation_write_order=older_order,
        )
        older_command = mock_xknx.telegrams.put.call_args.args[0]
        await adapter.write_with_context(
            newer_binding,
            6.0,
            logical_value=60.0,
            confirmation_write_order=newer_order,
        )
        newer_command = mock_xknx.telegrams.put.call_args.args[0]

        adapter._on_telegram_transmitted(newer_command)
        now[0] += 1.0
        adapter._on_telegram_transmitted(older_command)
        older_confirmation = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=older_command.payload,
        )
        newer_confirmation = Telegram(
            destination_address=GroupAddress("1/2/6"),
            direction=TelegramDirection.INCOMING,
            payload=newer_command.payload,
        )

        await adapter._on_telegram(older_confirmation)
        await adapter._on_telegram(newer_confirmation)

        older_event, newer_event = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert older_event.value == 50.0
        assert newer_event.value == 60.0
        assert newer_event.suppress_write_propagation is True

    @pytest.mark.asyncio
    async def test_rapid_write_confirmations_can_arrive_out_of_order(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        await adapter.write_with_context(
            binding,
            20.0,
            logical_value=200.0,
        )
        older_telegram = mock_xknx.telegrams.put.call_args[0][0]
        await adapter.write_with_context(
            binding,
            21.0,
            logical_value=210.0,
        )
        latest_telegram = mock_xknx.telegrams.put.call_args[0][0]

        adapter._on_telegram_transmitted(older_telegram)
        adapter._on_telegram_transmitted(latest_telegram)
        older_confirmation = Telegram(
            destination_address=older_telegram.destination_address,
            direction=TelegramDirection.INCOMING,
            payload=older_telegram.payload,
        )
        await adapter._on_telegram(latest_telegram)
        await adapter._on_telegram(older_telegram)
        await adapter._on_telegram(older_confirmation)

        latest_event, repeated_event = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert latest_event.value == 210.0
        assert latest_event.suppress_write_propagation is True
        assert abs(repeated_event.value - 2.0) < 0.1
        assert repeated_event.suppress_write_propagation is False

    @pytest.mark.asyncio
    async def test_coalesced_state_confirmation_uses_latest_same_raw_write(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map = {
            "1/2/3": [(binding, dpt)],
            "1/2/4": [(binding, dpt)],
        }

        await adapter.write_with_context(binding, 5.0, logical_value=50.0)
        older_command = mock_xknx.telegrams.put.call_args[0][0]
        await adapter.write_with_context(binding, 5.0, logical_value=60.0)
        latest_command = mock_xknx.telegrams.put.call_args[0][0]

        adapter._on_telegram_transmitted(older_command)
        adapter._on_telegram_transmitted(latest_command)
        await adapter._on_telegram(older_command)
        await adapter._on_telegram(latest_command)
        state_confirmation = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=latest_command.payload,
        )
        await adapter._on_telegram(state_confirmation)
        await adapter._on_telegram(state_confirmation)

        older_event, latest_event, state_event, repeated_state_event = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert older_event.value == 50.0
        assert latest_event.value == 60.0
        assert state_event.value == 60.0
        assert state_event.suppress_write_propagation is True
        assert repeated_state_event.value == 60.0
        assert repeated_state_event.suppress_write_propagation is True

    @pytest.mark.asyncio
    async def test_nonmatching_state_update_retains_pending_confirmation(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/4"] = [(binding, dpt)]

        await adapter.write_with_context(binding, 5.0, logical_value=50.0)
        command = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(command)
        old_state = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=GroupValueWrite(DPTArray(list(dpt.encoder(4.0)))),
        )
        matching_state = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=command.payload,
        )

        await adapter._on_telegram(old_state)
        assert adapter._recent_writes
        await adapter._on_telegram(matching_state)

        old_event, confirmation = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert abs(old_event.value - 0.4) < 0.1
        assert old_event.suppress_write_propagation is False
        assert confirmation.value == 50.0
        assert confirmation.suppress_write_propagation is True
        assert not any(ga == "1/2/4" for _, ga in adapter._recent_writes)

    @pytest.mark.asyncio
    async def test_state_confirmation_uses_logical_order_when_callbacks_reverse(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        adapter._ga_source_map = {
            "1/2/3": [(binding, DPTRegistry.get("DPT9.001"))],
            "1/2/4": [(binding, DPTRegistry.get("DPT9.001"))],
        }
        order_tracker = ConfirmationOrderTracker()
        older_order = order_tracker.issue(binding.datapoint_id)
        newer_order = order_tracker.issue(binding.datapoint_id)

        await adapter.write_with_context(
            binding,
            5.0,
            logical_value=50.0,
            confirmation_write_order=older_order,
        )
        older_command = mock_xknx.telegrams.put.call_args.args[0]
        await adapter.write_with_context(
            binding,
            5.0,
            logical_value=60.0,
            confirmation_write_order=newer_order,
        )
        newer_command = mock_xknx.telegrams.put.call_args.args[0]

        adapter._on_telegram_transmitted(newer_command)
        adapter._on_telegram_transmitted(older_command)
        state_confirmation = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=newer_command.payload,
        )
        await adapter._on_telegram(state_confirmation)

        mock_bus.publish.assert_awaited_once()
        event = mock_bus.publish.call_args.args[0]
        assert event.value == 60.0
        assert event.suppress_write_propagation is True

    def test_state_confirmation_keeps_expectations_for_other_raw_values(
        self,
        mock_bus,
    ):
        adapter, _ = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        dpt = DPTRegistry.get("DPT9.001")
        raw_five = dpt.encoder(5.0)
        raw_six = dpt.encoder(6.0)
        adapter._remember_outbound_write(binding, "1/2/4", raw_five, 50.0)
        adapter._remember_outbound_write(binding, "1/2/4", raw_six, 60.0)
        adapter._remember_outbound_write(binding, "1/2/4", raw_five, 55.0)

        matched, logical_value, suppress_actions, write_order = adapter._consume_outbound_confirmation(
            binding,
            "1/2/4",
            raw_five,
            is_outgoing=False,
        )

        assert matched is True
        assert logical_value == 55.0
        assert suppress_actions is False
        assert write_order is None
        remaining = adapter._recent_writes[(str(binding.id), "1/2/4")]
        assert [(recent_write[1], recent_write[2]) for recent_write in remaining] == [
            (raw_six, 60.0),
            (raw_five, 55.0),
        ]

    def test_command_address_mismatch_remains_pending(self, mock_bus):
        adapter, _ = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._remember_outbound_write(
            binding,
            "1/2/3",
            dpt.encoder(5.0),
            50.0,
        )

        matched, logical_value, suppress_actions, write_order = adapter._consume_outbound_confirmation(
            binding,
            "1/2/3",
            dpt.encoder(6.0),
            is_outgoing=True,
        )

        assert matched is False
        assert logical_value is None
        assert suppress_actions is False
        assert write_order is None
        assert len(adapter._recent_writes[(str(binding.id), "1/2/3")]) == 1

    def test_confirmation_matching_rejects_wrong_telegram_direction(self, mock_bus):
        adapter, _ = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        raw = DPTRegistry.get("DPT9.001").encoder(5.0)
        adapter._remember_outbound_write(binding, "1/2/3", raw, 50.0)
        adapter._remember_outbound_write(binding, "1/2/4", raw, 50.0)

        incoming_command = adapter._consume_outbound_confirmation(
            binding,
            "1/2/3",
            raw,
            is_outgoing=False,
        )
        outgoing_state = adapter._consume_outbound_confirmation(
            binding,
            "1/2/4",
            raw,
            is_outgoing=True,
        )

        assert incoming_command == (False, None, False, None)
        assert outgoing_state == (False, None, False, None)
        assert len(adapter._recent_writes) == 2

    @pytest.mark.asyncio
    async def test_queued_write_starts_confirmation_window_when_transmitted(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        now = [100.0]
        adapter._monotonic = lambda: now[0]
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        await adapter.write_with_context(binding, 5.0, logical_value=50.0)
        transmitted_telegram = mock_xknx.telegrams.put.call_args[0][0]
        now[0] += 3.0
        adapter._on_telegram_transmitted(transmitted_telegram)
        await adapter._on_telegram(transmitted_telegram)

        event = mock_bus.publish.call_args[0][0]
        assert event.value == 50.0
        assert event.suppress_write_propagation is True
        assert adapter._pending_transmissions == {}

    @pytest.mark.asyncio
    async def test_confirmation_suppresses_actions_when_origin_event_already_ran(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        await adapter.write_with_context(
            binding,
            5.0,
            logical_value=50.0,
            suppress_confirmation_actions=True,
        )
        telegram = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(telegram)
        await adapter._on_telegram(telegram)

        event = mock_bus.publish.call_args.args[0]
        assert event.value == 50.0
        assert event.suppress_action_triggers is True

    @pytest.mark.asyncio
    async def test_real_xknx_dispatch_publishes_outgoing_and_preserves_external_incoming(self, mock_bus):
        from unittest.mock import AsyncMock, patch

        from xknx import XKNX

        real_xknx = XKNX()
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        adapter._xknx = real_xknx
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]
        adapter._sniffer = _build_sniffer(real_xknx, adapter._ga_source_map, adapter)
        real_xknx.devices.async_add(adapter._sniffer)
        real_xknx.telegram_queue.register_telegram_received_cb(
            adapter._on_telegram_transmitted,
            match_for_outgoing=True,
        )

        await adapter.write_with_context(binding, 5.0, logical_value=50.0)
        outgoing_telegram = real_xknx.telegrams.get_nowait()
        with patch.object(
            type(real_xknx.cemi_handler),
            "send_telegram",
            new=AsyncMock(),
        ):
            await real_xknx.telegram_queue.process_telegram_outgoing(outgoing_telegram)
        real_xknx.telegrams.task_done()
        await asyncio.sleep(0)

        assert adapter._pending_transmissions == {}
        assert adapter._recent_writes == {}
        outgoing_event = mock_bus.publish.call_args_list[0].args[0]
        assert outgoing_event.value == 50.0
        assert outgoing_event.suppress_write_propagation is True

        external_incoming = Telegram(
            destination_address=outgoing_telegram.destination_address,
            direction=TelegramDirection.INCOMING,
            payload=outgoing_telegram.payload,
        )
        await real_xknx.telegram_queue.process_telegram_incoming(external_incoming)
        await asyncio.sleep(0)

        incoming_event = mock_bus.publish.call_args_list[1].args[0]
        assert abs(incoming_event.value - 0.5) < 0.1
        assert incoming_event.suppress_write_propagation is False

    @pytest.mark.asyncio
    async def test_retried_write_keeps_confirmation_context_across_disconnect(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        await adapter.write_with_context(binding, 5.0, logical_value=50.0)
        retried_telegram = mock_xknx.telegrams.put.call_args[0][0]
        adapter._on_xknx_connection_state(XknxConnectionState.DISCONNECTED)
        await asyncio.sleep(0)

        assert id(retried_telegram) in adapter._pending_transmissions
        adapter._on_telegram_transmitted(retried_telegram)
        await adapter._on_telegram(retried_telegram)

        event = mock_bus.publish.call_args[0][0]
        assert event.value == 50.0
        assert event.suppress_write_propagation is True
        assert adapter._pending_transmissions == {}

    @pytest.mark.asyncio
    async def test_cleanup_loop_prunes_only_sent_confirmations_without_traffic(
        self,
        mock_bus,
    ):
        from unittest.mock import AsyncMock, patch

        adapter, _ = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT1.001"},
            direction="BOTH",
        )
        signature = adapter._confirmation_binding_signature(binding)
        adapter._recent_writes[("binding", "1/2/3")] = deque(
            [(100.0, b"\x01", True, False, signature)],
        )
        adapter._pending_transmissions[123] = (
            binding,
            "1/2/3",
            None,
            b"\x01",
            True,
            False,
            signature,
        )
        adapter._monotonic = lambda: 131.0

        async def finish_sleep(_delay):
            adapter._stopped = True

        with patch(
            "obs.adapters.knx.adapter.asyncio.sleep",
            new=AsyncMock(side_effect=finish_sleep),
        ):
            await adapter._echo_cleanup_loop()

        assert adapter._recent_writes == {}
        assert 123 in adapter._pending_transmissions

    @pytest.mark.asyncio
    async def test_delayed_queued_write_retains_context_until_transmitted(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        now = [100.0]
        adapter._monotonic = lambda: now[0]
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
        )
        adapter._ga_source_map["1/2/3"] = [
            (binding, DPTRegistry.get("DPT9.001")),
        ]

        await adapter.write_with_context(binding, 5.0, logical_value=50.0)
        assert len(adapter._pending_transmissions) == 1

        telegram = mock_xknx.telegrams.put.call_args.args[0]
        now[0] += 31.0
        adapter._on_telegram_transmitted(telegram)
        assert adapter._pending_transmissions == {}
        await adapter._on_telegram(telegram)
        event = mock_bus.publish.call_args.args[0]
        assert event.value == 50.0
        assert event.suppress_write_propagation is True

    @pytest.mark.asyncio
    async def test_mutated_transmitted_telegram_does_not_activate_confirmation(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
        )
        dpt = DPTRegistry.get("DPT9.001")
        peer = make_binding(
            {"group_address": "1/2/4", "dpt_id": "DPT9.001"},
            direction="SOURCE",
        )
        adapter._ga_source_map["1/2/4"] = [(binding, dpt), (peer, dpt)]

        await adapter.write_with_context(binding, 5.0, logical_value=50.0)
        telegram = mock_xknx.telegrams.put.call_args[0][0]
        telegram.destination_address = GroupAddress("1/2/4")
        adapter._on_telegram_transmitted(telegram)
        await adapter._on_telegram(telegram)

        assert adapter._pending_transmissions == {}
        assert adapter._recent_writes == {}
        assert adapter._invalidated_transmissions == {}
        mock_bus.publish.assert_awaited_once()
        assert mock_bus.publish.call_args.args[0].binding_id == peer.id

    @pytest.mark.asyncio
    async def test_unowned_outgoing_telegram_does_not_consume_pending_confirmation(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        await adapter.write_with_context(binding, 5.0, logical_value=50.0)
        owned_telegram = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(owned_telegram)
        unowned_telegram = Telegram(
            destination_address=owned_telegram.destination_address,
            direction=TelegramDirection.OUTGOING,
            payload=owned_telegram.payload,
        )

        await adapter._on_telegram(unowned_telegram)
        await adapter._on_telegram(owned_telegram)

        unowned_event, confirmation_event = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert abs(unowned_event.value - 0.5) < 0.1
        assert unowned_event.suppress_write_propagation is False
        assert confirmation_event.value == 50.0
        assert confirmation_event.suppress_write_propagation is True

    @pytest.mark.asyncio
    async def test_both_binding_still_accepts_different_inbound_value(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map = {
            "1/2/3": [(binding, dpt)],
            "1/2/4": [(binding, dpt)],
        }

        await adapter.write(binding, 50.0)
        adapter._on_telegram_transmitted(mock_xknx.telegrams.put.call_args[0][0])
        external_telegram = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=GroupValueWrite(DPTArray(list(dpt.encoder(60.0)))),
        )
        await adapter._on_telegram(external_telegram)

        event = mock_bus.publish.call_args_list[-1].args[0]
        assert abs(event.value - 6.0) < 0.1
        assert event.suppress_write_propagation is False

    @pytest.mark.asyncio
    async def test_command_confirmation_skips_same_datapoint_peer_duplicate(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        both_binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        source_binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="SOURCE",
        )
        source_binding.datapoint_id = both_binding.datapoint_id
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [
            (both_binding, dpt),
            (source_binding, dpt),
        ]

        await adapter.write(both_binding, 50.0)
        transmitted_telegram = mock_xknx.telegrams.put.call_args[0][0]
        adapter._on_telegram_transmitted(transmitted_telegram)
        await adapter._on_telegram(transmitted_telegram)

        mock_bus.publish.assert_awaited_once()
        confirmation = mock_bus.publish.call_args.args[0]
        assert confirmation.binding_id == both_binding.id
        assert confirmation.suppress_write_propagation is True
        assert confirmation.suppress_action_triggers is False
        assert confirmation.value == 50.0

    @pytest.mark.asyncio
    async def test_command_owner_is_consumed_before_awaiting_unrelated_peer_publish(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        owner = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
            value_formula="x * 0.1",
        )
        peer = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="SOURCE",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/3"] = [(peer, dpt), (owner, dpt)]
        now = [100.0]
        adapter._monotonic = lambda: now[0]

        async def delayed_publish(_event):
            now[0] += ECHO_SUPPRESSION_WINDOW_S + 0.1

        mock_bus.publish.side_effect = delayed_publish
        await adapter.write_with_context(owner, 5.0, logical_value=50.0)
        telegram = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(telegram)

        await adapter._on_telegram(telegram)

        peer_event, owner_event = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert peer_event.binding_id == peer.id
        assert owner_event.binding_id == owner.id
        assert owner_event.value == 50.0
        assert owner_event.suppress_write_propagation is True
        assert owner_event.suppress_action_triggers is False

    @pytest.mark.asyncio
    async def test_state_confirmation_skips_same_datapoint_peer_duplicate(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        both_binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.1",
        )
        source_binding = make_binding(
            {"group_address": "1/2/4", "dpt_id": "DPT9.001"},
            direction="SOURCE",
        )
        both_binding.datapoint_id = source_binding.datapoint_id
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map = {
            "1/2/3": [(both_binding, dpt)],
            "1/2/4": [(both_binding, dpt), (source_binding, dpt)],
        }

        await adapter.write(both_binding, 50.0)
        command = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(command)
        state_confirmation = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=command.payload,
        )
        await adapter._on_telegram(state_confirmation)

        mock_bus.publish.assert_awaited_once()
        confirmation = mock_bus.publish.call_args.args[0]
        assert confirmation.suppress_write_propagation is True
        assert confirmation.suppress_action_triggers is True

    @pytest.mark.asyncio
    async def test_shared_state_telegram_consumes_only_one_binding_expectation(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        first_binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        second_binding = make_binding(
            {
                "group_address": "1/2/5",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        second_binding.datapoint_id = first_binding.datapoint_id
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/4"] = [
            (first_binding, dpt),
            (second_binding, dpt),
        ]

        await adapter.write(first_binding, 50.0)
        first_command = mock_xknx.telegrams.put.call_args.args[0]
        await adapter.write(second_binding, 50.0)
        second_command = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(first_command)
        adapter._on_telegram_transmitted(second_command)
        state_confirmation = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=first_command.payload,
        )

        await adapter._on_telegram(state_confirmation)

        remaining_state_expectations = sum(len(recent_writes) for (_, ga), recent_writes in adapter._recent_writes.items() if ga == "1/2/4")
        assert remaining_state_expectations == 1
        mock_bus.publish.assert_awaited_once()

        await adapter._on_telegram(state_confirmation)

        assert not any(ga == "1/2/4" for _, ga in adapter._recent_writes)
        assert mock_bus.publish.await_count == 2

    @pytest.mark.asyncio
    async def test_shared_state_telegram_tries_newer_owner_after_stale_candidate(
        self,
        mock_bus,
    ):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        older_binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        newer_binding = make_binding(
            {
                "group_address": "1/2/5",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
        )
        newer_binding.datapoint_id = older_binding.datapoint_id
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map["1/2/4"] = [
            (older_binding, dpt),
            (newer_binding, dpt),
        ]
        order_tracker = ConfirmationOrderTracker()
        older_order = order_tracker.issue(older_binding.datapoint_id)
        newer_order = order_tracker.issue(newer_binding.datapoint_id)

        await adapter.write_with_context(
            older_binding,
            5.0,
            logical_value=50.0,
            confirmation_write_order=older_order,
        )
        older_command = mock_xknx.telegrams.put.call_args.args[0]
        await adapter.write_with_context(
            newer_binding,
            5.0,
            logical_value=60.0,
            confirmation_write_order=newer_order,
        )
        newer_command = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(older_command)
        adapter._on_telegram_transmitted(newer_command)
        state_confirmation = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=newer_command.payload,
        )

        await adapter._on_telegram(state_confirmation)

        mock_bus.publish.assert_awaited_once()
        event = mock_bus.publish.call_args.args[0]
        assert event.binding_id == newer_binding.id
        assert event.value == 60.0
        assert event.suppress_write_propagation is True

    @pytest.mark.asyncio
    async def test_state_confirmation_does_not_suppress_different_datapoint_peer(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        both_binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.1",
        )
        other_datapoint_binding = make_binding(
            {"group_address": "1/2/4", "dpt_id": "DPT9.001"},
            direction="SOURCE",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map = {
            "1/2/3": [(both_binding, dpt)],
            "1/2/4": [(both_binding, dpt), (other_datapoint_binding, dpt)],
        }

        await adapter.write(both_binding, 50.0)
        command = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(command)
        state_confirmation = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=command.payload,
        )
        await adapter._on_telegram(state_confirmation)

        confirmation, peer = [call.args[0] for call in mock_bus.publish.call_args_list]
        assert confirmation.suppress_write_propagation is True
        assert confirmation.suppress_action_triggers is True
        assert peer.datapoint_id == other_datapoint_binding.datapoint_id
        assert peer.suppress_write_propagation is False
        assert peer.suppress_action_triggers is False

    @pytest.mark.asyncio
    async def test_distinct_state_confirmation_remains_pending_after_echo_window(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        now = [100.0]
        adapter._monotonic = lambda: now[0]
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map = {
            "1/2/3": [(binding, dpt)],
            "1/2/4": [(binding, dpt)],
        }

        await adapter.write(binding, 50.0)
        transmitted_telegram = mock_xknx.telegrams.put.call_args[0][0]
        adapter._on_telegram_transmitted(transmitted_telegram)
        now[0] += 3.0
        delayed_state_telegram = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=transmitted_telegram.payload,
        )
        await adapter._on_telegram(delayed_state_telegram)

        event = mock_bus.publish.call_args_list[-1].args[0]
        assert event.value == 50.0
        assert event.suppress_write_propagation is True
        assert adapter._recent_writes == {}

    @pytest.mark.asyncio
    async def test_distinct_state_confirmation_expires_after_state_window(self, mock_bus):
        adapter, mock_xknx = self._make_adapter_with_xknx(mock_bus)
        now = [100.0]
        adapter._monotonic = lambda: now[0]
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "state_group_address": "1/2/4",
                "dpt_id": "DPT9.001",
            },
            direction="BOTH",
            value_formula="x * 0.1",
        )
        dpt = DPTRegistry.get("DPT9.001")
        adapter._ga_source_map = {
            "1/2/3": [(binding, dpt)],
            "1/2/4": [(binding, dpt)],
        }

        await adapter.write(binding, 50.0)
        transmitted_telegram = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(transmitted_telegram)
        now[0] += STATE_CONFIRMATION_WINDOW_S + 0.1
        delayed_state_telegram = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.INCOMING,
            payload=transmitted_telegram.payload,
        )
        await adapter._on_telegram(delayed_state_telegram)

        event = mock_bus.publish.call_args.args[0]
        assert abs(event.value - 5.0) < 0.1
        assert event.suppress_write_propagation is False
        assert adapter._recent_writes == {}

    @pytest.mark.asyncio
    async def test_write_without_xknx_is_noop(self, mock_bus):
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        # Should not raise
        queued = await adapter.write_with_context(binding, 10.0, logical_value=10.0)
        assert queued is False

    @pytest.mark.asyncio
    async def test_read_exception_is_swallowed(self, mock_bus):
        from unittest.mock import AsyncMock, MagicMock

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        mock_xknx = MagicMock()
        mock_xknx.telegrams.put = AsyncMock(side_effect=RuntimeError("oops"))
        adapter._xknx = mock_xknx
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        # Should not raise
        await adapter.read(binding)

    @pytest.mark.asyncio
    async def test_write_exception_is_swallowed(self, mock_bus):
        from unittest.mock import AsyncMock, MagicMock

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        mock_xknx = MagicMock()
        mock_xknx.telegrams.put = AsyncMock(side_effect=RuntimeError("oops"))
        adapter._xknx = mock_xknx
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
        )
        queued = await adapter.write_with_context(binding, 10.0, logical_value=10.0)
        assert queued is False
        assert adapter._pending_transmissions == {}


# ---------------------------------------------------------------------------
# _handle_read_request
# ---------------------------------------------------------------------------


class TestHandleReadRequest:
    def _make_adapter(self, mock_bus):
        from unittest.mock import AsyncMock, MagicMock

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        mock_xknx = MagicMock()
        mock_xknx.telegrams = MagicMock()
        mock_xknx.telegrams.put = AsyncMock()
        adapter._xknx = mock_xknx
        return adapter, mock_xknx

    @pytest.mark.asyncio
    async def test_no_entries_in_respond_map_does_nothing(self, mock_bus):
        adapter, mock_xknx = self._make_adapter(mock_bus)
        await adapter._handle_read_request("1/2/3")
        mock_xknx.telegrams.put.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_value_getter_does_nothing(self, mock_bus):
        adapter, mock_xknx = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_respond_map["1/2/3"] = [(binding, dpt)]
        await adapter._handle_read_request("1/2/3")
        mock_xknx.telegrams.put.assert_not_called()

    @pytest.mark.asyncio
    async def test_poor_quality_value_not_responded(self, mock_bus):
        from unittest.mock import MagicMock

        adapter, mock_xknx = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_respond_map["1/2/3"] = [(binding, dpt)]

        state = MagicMock()
        state.quality = "uncertain"
        state.value = 20.0
        adapter.set_value_getter(lambda _: state)

        await adapter._handle_read_request("1/2/3")
        mock_xknx.telegrams.put.assert_not_called()

    @pytest.mark.asyncio
    async def test_none_state_not_responded(self, mock_bus):
        adapter, mock_xknx = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_respond_map["1/2/3"] = [(binding, dpt)]
        adapter.set_value_getter(lambda _: None)

        await adapter._handle_read_request("1/2/3")
        mock_xknx.telegrams.put.assert_not_called()

    @pytest.mark.asyncio
    async def test_good_float_value_sends_response_telegram(self, mock_bus):
        from unittest.mock import MagicMock

        adapter, mock_xknx = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_respond_map["1/2/3"] = [(binding, dpt)]

        state = MagicMock()
        state.quality = "good"
        state.value = 21.5
        adapter.set_value_getter(lambda _: state)

        await adapter._handle_read_request("1/2/3")
        mock_xknx.telegrams.put.assert_called_once()
        telegram = mock_xknx.telegrams.put.call_args[0][0]
        from xknx.telegram.apci import GroupValueResponse

        assert isinstance(telegram.payload, GroupValueResponse)

    @pytest.mark.asyncio
    async def test_good_dpt3_value_responds_with_dpt_binary(self, mock_bus):
        from unittest.mock import MagicMock

        adapter, mock_xknx = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT3.007")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT3.007"})
        adapter._ga_respond_map["1/2/3"] = [(binding, dpt)]

        state = MagicMock()
        state.quality = "good"
        state.value = 11
        adapter.set_value_getter(lambda _: state)

        await adapter._handle_read_request("1/2/3")
        mock_xknx.telegrams.put.assert_called_once()
        telegram = mock_xknx.telegrams.put.call_args[0][0]
        assert isinstance(telegram.payload.value, DPTBinary)
        assert telegram.payload.value.value == 11

    @pytest.mark.asyncio
    async def test_local_read_response_does_not_reenter_as_inbound_value(self, mock_bus):
        from unittest.mock import MagicMock

        adapter, mock_xknx = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "dpt_id": "DPT9.001",
                "respond_to_read": True,
            },
            direction="SOURCE",
            value_formula="x * 0.1",
        )
        adapter._ga_respond_map["1/2/3"] = [(binding, dpt)]
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]
        state = MagicMock(quality="good", value=50.0)
        adapter.set_value_getter(lambda _: state)

        await adapter._handle_read_request("1/2/3")
        response = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(response)
        await adapter._on_telegram(response)

        mock_bus.publish.assert_not_awaited()
        assert adapter._local_read_responses == {}

    @pytest.mark.asyncio
    async def test_local_read_response_still_publishes_to_other_datapoint_peer(self, mock_bus):
        from unittest.mock import MagicMock

        adapter, mock_xknx = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        owner = make_binding(
            {
                "group_address": "1/2/3",
                "dpt_id": "DPT9.001",
                "respond_to_read": True,
            },
            direction="SOURCE",
        )
        peer = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="SOURCE",
        )
        adapter._ga_respond_map["1/2/3"] = [(owner, dpt)]
        adapter._ga_source_map["1/2/3"] = [(owner, dpt), (peer, dpt)]
        adapter.set_value_getter(lambda _: MagicMock(quality="good", value=50.0))

        await adapter._handle_read_request("1/2/3")
        response = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(response)
        await adapter._on_telegram(response)

        mock_bus.publish.assert_awaited_once()
        event = mock_bus.publish.call_args.args[0]
        assert event.binding_id == peer.id
        assert event.value == 50.0
        assert event.suppress_write_propagation is False
        assert adapter._local_read_responses == {}

    @pytest.mark.asyncio
    async def test_queued_read_response_tombstones_reassigned_binding(self, mock_bus):
        from unittest.mock import MagicMock

        adapter, mock_xknx = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        original = make_binding(
            {
                "group_address": "1/2/3",
                "dpt_id": "DPT9.001",
                "respond_to_read": True,
            },
            direction="SOURCE",
        )
        replacement = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="SOURCE",
            value_formula="x * 0.2",
        )
        replacement.id = original.id
        replacement.enabled = original.enabled
        peer = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="SOURCE",
        )
        adapter._ga_respond_map["1/2/3"] = [(original, dpt)]
        adapter.set_value_getter(lambda _: MagicMock(quality="good", value=50.0))

        await adapter._handle_read_request("1/2/3")
        response = mock_xknx.telegrams.put.call_args.args[0]
        adapter._bindings = [replacement, peer]
        adapter._xknx = None
        await adapter._on_bindings_reloaded()
        adapter._on_telegram_transmitted(response)
        await adapter._on_telegram(response)

        mock_bus.publish.assert_awaited_once()
        event = mock_bus.publish.call_args.args[0]
        assert event.binding_id == peer.id
        assert event.value == 50.0
        assert adapter._local_read_responses == {}
        assert adapter._invalidated_transmissions == {}

    @pytest.mark.asyncio
    async def test_stale_read_response_marker_requires_same_telegram_identity(self, mock_bus):
        adapter, mock_xknx = self._make_adapter(mock_bus)
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            direction="BOTH",
        )

        await adapter.write_with_context(binding, 5.0, logical_value=50.0)
        command = mock_xknx.telegrams.put.call_args.args[0]
        stale_response = Telegram(
            destination_address=command.destination_address,
            direction=TelegramDirection.OUTGOING,
            payload=GroupValueResponse(command.payload.value),
        )
        adapter._local_read_responses[id(command)] = (
            stale_response,
            str(binding.id),
            str(binding.datapoint_id),
            adapter._confirmation_binding_signature(binding),
            100.0,
        )

        adapter._on_telegram_transmitted(command)

        assert adapter._pending_transmissions == {}
        assert id(command) in adapter._outgoing_confirmation_owners
        assert adapter._recent_writes

    @pytest.mark.asyncio
    async def test_outgoing_read_request_does_not_trigger_local_response(self, mock_bus):
        from unittest.mock import MagicMock

        adapter, mock_xknx = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "dpt_id": "DPT9.001",
                "respond_to_read": True,
            },
            direction="BOTH",
        )
        adapter._ga_respond_map["1/2/3"] = [(binding, dpt)]
        adapter.set_value_getter(lambda _: MagicMock(quality="good", value=21.5))

        await adapter.read(binding)
        request = mock_xknx.telegrams.put.call_args.args[0]
        mock_xknx.telegrams.put.reset_mock()
        await adapter._on_telegram(request)

        mock_xknx.telegrams.put.assert_not_awaited()
        assert adapter._local_read_responses == {}

    @pytest.mark.asyncio
    async def test_local_read_response_is_retained_while_queued_then_expires_after_transmission(self, mock_bus):
        from unittest.mock import MagicMock

        adapter, mock_xknx = self._make_adapter(mock_bus)
        now = [100.0]
        adapter._monotonic = lambda: now[0]
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding(
            {
                "group_address": "1/2/3",
                "dpt_id": "DPT9.001",
                "respond_to_read": True,
            },
            direction="SOURCE",
        )
        adapter._ga_respond_map["1/2/3"] = [(binding, dpt)]
        adapter.set_value_getter(lambda _: MagicMock(quality="good", value=21.5))

        await adapter._handle_read_request("1/2/3")
        assert len(adapter._local_read_responses) == 1

        now[0] += ECHO_SUPPRESSION_WINDOW_S + 0.1
        adapter._prune_local_read_responses()

        assert len(adapter._local_read_responses) == 1
        mock_xknx.telegrams.put.assert_awaited_once()

        response = mock_xknx.telegrams.put.call_args.args[0]
        adapter._on_telegram_transmitted(response)
        now[0] += ECHO_SUPPRESSION_WINDOW_S + 0.1
        adapter._prune_local_read_responses()

        assert adapter._local_read_responses == {}

    @pytest.mark.asyncio
    async def test_good_boolean_value_sends_dpt_binary_response(self, mock_bus):
        from unittest.mock import MagicMock

        from xknx.dpt import DPTBinary

        adapter, mock_xknx = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT1.001")
        binding = make_binding({"group_address": "0/0/1", "dpt_id": "DPT1.001"})
        adapter._ga_respond_map["0/0/1"] = [(binding, dpt)]

        state = MagicMock()
        state.quality = "good"
        state.value = True
        adapter.set_value_getter(lambda _: state)

        await adapter._handle_read_request("0/0/1")
        mock_xknx.telegrams.put.assert_called_once()
        telegram = mock_xknx.telegrams.put.call_args[0][0]
        assert isinstance(telegram.payload.value, DPTBinary)

    @pytest.mark.asyncio
    async def test_no_xknx_skips_response(self, mock_bus):
        from unittest.mock import MagicMock

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_respond_map["1/2/3"] = [(binding, dpt)]

        state = MagicMock()
        state.quality = "good"
        state.value = 20.0
        adapter.set_value_getter(lambda _: state)

        # _xknx is None → should silently skip
        await adapter._handle_read_request("1/2/3")
        assert mock_bus.publish.call_count == 0


# ---------------------------------------------------------------------------
# _on_telegram — edge cases: decode error, value_formula, value_map
# ---------------------------------------------------------------------------


class TestOnTelegramEdgeCases:
    def _make_adapter(self, mock_bus):
        return KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})

    @pytest.mark.asyncio
    async def test_decode_error_publishes_uncertain_event(self, mock_bus):
        from unittest.mock import MagicMock

        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")

        # Patch decoder to raise
        bad_dpt = MagicMock()
        bad_dpt.dpt_id = "DPT9.001"
        bad_dpt.decoder = MagicMock(side_effect=ValueError("bad bytes"))

        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_source_map["1/2/3"] = [(binding, bad_dpt)]

        raw = dpt.encoder(21.5)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            payload=GroupValueWrite(DPTArray(list(raw))),
        )
        await adapter._on_telegram(telegram)

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.quality == "uncertain"

    @pytest.mark.asyncio
    async def test_invalid_dpt10_telegram_publishes_uncertain_event(self, mock_bus):
        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT10.001")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT10.001"})
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            payload=GroupValueWrite(DPTArray([0x1F, 0x00, 0x00])),
        )
        await adapter._on_telegram(telegram)

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.value == "1f0000"
        assert event.quality == "uncertain"

    @pytest.mark.asyncio
    async def test_value_formula_is_applied(self, mock_bus):
        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        # apply_formula uses 'x' as the variable name
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            value_formula="x * 2",
        )
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        raw = dpt.encoder(10.0)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            payload=GroupValueWrite(DPTArray(list(raw))),
        )
        await adapter._on_telegram(telegram)

        event = mock_bus.publish.call_args[0][0]
        assert abs(event.value - 20.0) < 0.5

    @pytest.mark.asyncio
    async def test_value_map_is_applied(self, mock_bus):
        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT1.001")
        # apply_value_map uses string keys; booleans normalise to "true"/"false"
        binding = make_binding(
            {"group_address": "0/0/1", "dpt_id": "DPT1.001"},
            value_map={"true": "ON", "false": "OFF"},
        )
        adapter._ga_source_map["0/0/1"] = [(binding, dpt)]

        telegram = Telegram(
            destination_address=GroupAddress("0/0/1"),
            payload=GroupValueWrite(DPTBinary(1)),
        )
        await adapter._on_telegram(telegram)

        event = mock_bus.publish.call_args[0][0]
        assert event.value == "ON"

    @pytest.mark.asyncio
    async def test_value_map_is_applied_for_uncertain_quality(self, mock_bus):
        """value_map must still run for quality='uncertain' (decode-error fallback).
        Users can map raw hex strings to stable values for dashboards/logic."""
        from unittest.mock import MagicMock

        adapter = self._make_adapter(mock_bus)
        bad_dpt = MagicMock()
        bad_dpt.dpt_id = "DPT9.001"
        bad_dpt.decoder = MagicMock(side_effect=ValueError("bad bytes"))
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001"},
            value_map={"0c7a": "KNOWN_PATTERN"},
        )
        adapter._ga_source_map["1/2/3"] = [(binding, bad_dpt)]

        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            payload=GroupValueWrite(DPTArray([0x0C, 0x7A])),
        )
        await adapter._on_telegram(telegram)

        event = mock_bus.publish.call_args[0][0]
        assert event.quality == "uncertain"
        assert event.value == "KNOWN_PATTERN"

    @pytest.mark.asyncio
    async def test_group_value_read_triggers_handle_read_request(self, mock_bus):
        from unittest.mock import AsyncMock, patch

        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding(
            {"group_address": "1/2/3", "dpt_id": "DPT9.001", "respond_to_read": True},
            direction="SOURCE",
        )
        adapter._ga_respond_map["1/2/3"] = [(binding, dpt)]

        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            direction=TelegramDirection.INCOMING,
            payload=GroupValueRead(),
        )
        with patch.object(adapter, "_handle_read_request", new_callable=AsyncMock) as mock_hrr:
            await adapter._on_telegram(telegram)

        mock_hrr.assert_called_once_with("1/2/3")


# ---------------------------------------------------------------------------
# _build_sniffer — creates and registers a device
# ---------------------------------------------------------------------------


class TestBuildSniffer:
    def test_sniffer_is_xknx_device(self):
        from unittest.mock import MagicMock

        from xknx.devices import Device as XknxDevice

        from obs.adapters.knx.adapter import _build_sniffer

        mock_xknx = MagicMock()
        mock_xknx.devices = MagicMock()
        mock_xknx.devices.async_add = MagicMock()

        adapter = MagicMock()
        ga_map = {"1/2/3": []}

        sniffer = _build_sniffer(mock_xknx, ga_map, adapter)
        assert isinstance(sniffer, XknxDevice)

    @pytest.mark.asyncio
    async def test_sniffer_process_schedules_on_telegram(self):
        from unittest.mock import AsyncMock, MagicMock

        mock_xknx = MagicMock()
        mock_xknx.devices = MagicMock()
        mock_xknx.devices.async_add = MagicMock()

        adapter = MagicMock()
        adapter._on_telegram = AsyncMock()
        ga_map = {"1/2/3": []}

        sniffer = _build_sniffer(mock_xknx, ga_map, adapter)

        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            direction=TelegramDirection.INCOMING,
            payload=GroupValueWrite(DPTBinary(1)),
        )
        result = sniffer.process(telegram)
        assert result is True
        await asyncio.sleep(0)  # let ensure_future task run
        adapter._on_telegram.assert_awaited_once_with(telegram)

    @pytest.mark.asyncio
    async def test_sniffer_schedules_outgoing_telegram(self):
        from unittest.mock import AsyncMock, MagicMock

        mock_xknx = MagicMock()
        adapter = MagicMock()
        adapter._on_telegram = AsyncMock()
        sniffer = _build_sniffer(mock_xknx, {"1/2/3": []}, adapter)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/3"),
            direction=TelegramDirection.OUTGOING,
            payload=GroupValueWrite(DPTBinary(1)),
        )

        result = sniffer.process(telegram)

        assert result is True
        await asyncio.sleep(0)
        adapter._on_telegram.assert_awaited_once_with(telegram)

    def test_sniffer_iter_remote_values_returns_all_gas(self):
        from unittest.mock import MagicMock

        from obs.adapters.knx.adapter import _build_sniffer

        mock_xknx = MagicMock()
        mock_xknx.devices = MagicMock()
        mock_xknx.devices.async_add = MagicMock()

        adapter = MagicMock()
        ga_map = {"1/2/3": [], "4/5/6": []}

        sniffer = _build_sniffer(mock_xknx, ga_map, adapter)
        remote_values = list(sniffer._iter_remote_values())
        assert len(remote_values) == 2

    def test_passthrough_rv_from_knx_with_data(self):
        from unittest.mock import MagicMock

        from obs.adapters.knx.adapter import _build_sniffer

        mock_xknx = MagicMock()
        mock_xknx.devices = MagicMock()
        mock_xknx.devices.async_add = MagicMock()
        adapter = MagicMock()
        sniffer = _build_sniffer(mock_xknx, {"1/2/3": []}, adapter)
        rv = next(iter(sniffer._iter_remote_values()))
        assert rv.from_knx([0xAB, 0xCD]) == bytes([0xAB, 0xCD])

    def test_passthrough_rv_from_knx_empty(self):
        from unittest.mock import MagicMock

        from obs.adapters.knx.adapter import _build_sniffer

        mock_xknx = MagicMock()
        mock_xknx.devices = MagicMock()
        mock_xknx.devices.async_add = MagicMock()
        adapter = MagicMock()
        sniffer = _build_sniffer(mock_xknx, {"1/2/3": []}, adapter)
        rv = next(iter(sniffer._iter_remote_values()))
        assert rv.from_knx(None) == b""
        assert rv.from_knx([]) == b""

    def test_passthrough_rv_to_knx_returns_empty_list(self):
        from unittest.mock import MagicMock

        from obs.adapters.knx.adapter import _build_sniffer

        mock_xknx = MagicMock()
        mock_xknx.devices = MagicMock()
        mock_xknx.devices.async_add = MagicMock()
        adapter = MagicMock()
        sniffer = _build_sniffer(mock_xknx, {"1/2/3": []}, adapter)
        rv = next(iter(sniffer._iter_remote_values()))
        assert rv.to_knx("anything") == []

    def test_passthrough_rv_unit_of_measurement_is_none(self):
        from unittest.mock import MagicMock

        from obs.adapters.knx.adapter import _build_sniffer

        mock_xknx = MagicMock()
        mock_xknx.devices = MagicMock()
        mock_xknx.devices.async_add = MagicMock()
        adapter = MagicMock()
        sniffer = _build_sniffer(mock_xknx, {"1/2/3": []}, adapter)
        rv = next(iter(sniffer._iter_remote_values()))
        assert rv.unit_of_measurement is None


# ---------------------------------------------------------------------------
# _telegram_to_bytes — error path
# ---------------------------------------------------------------------------


class TestTelegramToBytesEdgeCases:
    def test_list_payload_value(self):
        from unittest.mock import MagicMock

        telegram = MagicMock()
        telegram.payload.value = [0xAB, 0xCD]
        result = _telegram_to_bytes(telegram)
        assert result == bytes([0xAB, 0xCD])

    def test_integer_payload_value(self):
        from unittest.mock import MagicMock

        telegram = MagicMock()
        # Remove the .value attribute on the inner value object so
        # the code falls through to the int branch
        inner = 0x3F
        payload_val = MagicMock(spec=[])  # no 'value' attr, no list/tuple
        payload_val.__class__ = int.__class__
        telegram.payload.value = inner
        result = _telegram_to_bytes(telegram)
        assert isinstance(result, bytes)

    def test_exception_returns_null_byte(self):
        from unittest.mock import MagicMock, PropertyMock

        telegram = MagicMock()
        type(telegram.payload).value = PropertyMock(side_effect=RuntimeError("boom"))
        result = _telegram_to_bytes(telegram)
        assert result == b"\x00"

    def test_none_value_returns_null_byte(self):
        from unittest.mock import MagicMock

        telegram = MagicMock()
        telegram.payload.value = None
        result = _telegram_to_bytes(telegram)
        assert result == b"\x00"


# ---------------------------------------------------------------------------
# Exception-path coverage for _do_connect and disconnect
# ---------------------------------------------------------------------------


class TestKnxAdapterExceptionPaths:
    @pytest.mark.asyncio
    async def test_do_connect_old_xknx_stop_exception_is_swallowed(self, mock_bus):
        from unittest.mock import AsyncMock, MagicMock, patch

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        old_xknx = MagicMock()
        old_xknx.stop = AsyncMock(side_effect=RuntimeError("stop failed"))
        adapter._xknx = old_xknx
        adapter._pending_transmissions[123] = (
            object(),
            "1/2/3",
            None,
            b"\x01",
            True,
            False,
            (),
        )
        adapter._pending_telegram_refs[123] = object()
        adapter._local_read_responses[456] = (
            object(),
            "binding",
            "datapoint",
            ("datapoint",),
            None,
        )

        new_xknx = MagicMock()
        new_xknx.start = AsyncMock()
        new_xknx.stop = AsyncMock()
        new_xknx.devices = MagicMock()
        new_xknx.devices.__iter__ = MagicMock(return_value=iter([]))
        new_xknx.devices.async_add = MagicMock()

        with patch("xknx.XKNX", return_value=new_xknx):
            await adapter._do_connect()  # must not raise

        old_xknx.stop.assert_called_once()
        assert adapter._pending_transmissions == {}
        assert adapter._pending_telegram_refs == {}
        assert adapter._local_read_responses == {}

    @pytest.mark.asyncio
    async def test_do_connect_secure_generic_exception_publishes_error(self, mock_bus):
        from unittest.mock import patch

        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={
                "connection_type": "tunneling_secure",
                "host": "192.168.1.50",
                "knxkeys_file_path": "/tmp/test.knxkeys",
                "knxkeys_password": "secret",
            },
        )
        with patch("xknx.io.SecureConfig", side_effect=RuntimeError("unexpected")):
            await adapter._do_connect()

        events = [c.args[0] for c in mock_bus.publish.call_args_list]
        error_events = [e for e in events if hasattr(e, "connected") and not e.connected]
        assert error_events

    @pytest.mark.asyncio
    async def test_disconnect_xknx_stop_exception_is_logged(self, mock_bus):
        from unittest.mock import AsyncMock, MagicMock

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        mock_xknx = MagicMock()
        mock_xknx.stop = AsyncMock(side_effect=RuntimeError("disconnect boom"))
        adapter._xknx = mock_xknx

        await adapter.disconnect()  # must not raise
        assert adapter._xknx is None


# ---------------------------------------------------------------------------
# _on_bindings_reloaded — sniffer remove/build exception paths
# ---------------------------------------------------------------------------


class TestOnBindingsReloadedExceptionPaths:
    @pytest.mark.asyncio
    async def test_sniffer_remove_exception_is_swallowed(self, mock_bus):
        from unittest.mock import MagicMock, patch

        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="SOURCE")
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        adapter._bindings = [binding]

        mock_xknx = MagicMock()
        mock_xknx.devices.__iter__ = MagicMock(return_value=iter([]))
        mock_xknx.devices.async_add = MagicMock()
        mock_xknx.devices.async_remove = MagicMock(side_effect=RuntimeError("remove failed"))
        adapter._xknx = mock_xknx

        old_sniffer = MagicMock()
        adapter._sniffer = old_sniffer

        with patch("obs.adapters.knx.adapter._build_sniffer", return_value=MagicMock()):
            await adapter._on_bindings_reloaded()  # must not raise

    @pytest.mark.asyncio
    async def test_sniffer_build_exception_is_logged(self, mock_bus):
        from unittest.mock import MagicMock, patch

        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"}, direction="SOURCE")
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        adapter._bindings = [binding]

        mock_xknx = MagicMock()
        mock_xknx.devices.__iter__ = MagicMock(return_value=iter([]))
        mock_xknx.devices.async_add = MagicMock()
        mock_xknx.devices.async_remove = MagicMock()
        adapter._xknx = mock_xknx

        with patch("obs.adapters.knx.adapter._build_sniffer", side_effect=RuntimeError("build failed")):
            await adapter._on_bindings_reloaded()  # must not raise


# ---------------------------------------------------------------------------
# _on_telegram — unknown payload type and outer exception
# ---------------------------------------------------------------------------


class TestOnTelegramExceptionPaths:
    @pytest.mark.asyncio
    async def test_unknown_payload_type_returns_without_event(self, mock_bus):
        from unittest.mock import MagicMock

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        # Payload is neither GroupValueRead, GroupValueWrite nor GroupValueResponse
        telegram = MagicMock()
        telegram.destination_address = GroupAddress("1/2/3")
        telegram.payload = MagicMock(spec=[])  # no isinstance match for any APCI type

        await adapter._on_telegram(telegram)
        mock_bus.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_outer_exception_in_on_telegram_is_swallowed(self, mock_bus):
        from unittest.mock import MagicMock, PropertyMock

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})

        telegram = MagicMock()
        # Make destination_address raise to trigger the outer except
        type(telegram).destination_address = PropertyMock(side_effect=RuntimeError("oops"))

        await adapter._on_telegram(telegram)  # must not raise


# ---------------------------------------------------------------------------
# _handle_read_request — exception in per-binding loop
# ---------------------------------------------------------------------------


class TestHandleReadRequestExceptionPath:
    @pytest.mark.asyncio
    async def test_exception_in_binding_loop_is_swallowed(self, mock_bus):
        from unittest.mock import AsyncMock, MagicMock

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        mock_xknx = MagicMock()
        mock_xknx.telegrams = MagicMock()
        mock_xknx.telegrams.put = AsyncMock()
        adapter._xknx = mock_xknx

        bad_dpt = MagicMock()
        bad_dpt.data_type = "FLOAT"
        bad_dpt.encoder = MagicMock(side_effect=RuntimeError("encode exploded"))

        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_respond_map["1/2/3"] = [(binding, bad_dpt)]

        state = MagicMock()
        state.quality = "good"
        state.value = 21.5
        adapter.set_value_getter(lambda _: state)

        await adapter._handle_read_request("1/2/3")  # must not raise
        mock_xknx.telegrams.put.assert_not_called()


# ---------------------------------------------------------------------------
# _reconnect_loop — runs one iteration when not connected, then stops
# ---------------------------------------------------------------------------


class TestReconnectLoop:
    @pytest.mark.asyncio
    async def test_reconnect_loop_attempts_reconnect_when_not_connected(self, mock_bus):
        from unittest.mock import patch

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        adapter._connected = False
        adapter._stopped = False

        reconnect_called = []

        async def fake_do_connect():
            reconnect_called.append(1)
            adapter._stopped = True  # stop after first reconnect attempt

        async def fake_sleep(_):
            pass  # skip the 30 s wait

        with patch.object(adapter, "_do_connect", side_effect=fake_do_connect), patch("asyncio.sleep", side_effect=fake_sleep):
            await adapter._reconnect_loop()

        assert reconnect_called

    @pytest.mark.asyncio
    async def test_reconnect_loop_skips_reconnect_when_connected(self, mock_bus):
        from unittest.mock import patch

        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        adapter._connected = True
        adapter._stopped = False

        reconnect_called = []

        async def fake_do_connect():
            reconnect_called.append(1)  # pragma: no cover

        call_count = 0

        async def fake_sleep(_):
            nonlocal call_count
            call_count += 1
            adapter._stopped = True  # exit loop after first sleep

        with patch.object(adapter, "_do_connect", side_effect=fake_do_connect), patch("asyncio.sleep", side_effect=fake_sleep):
            await adapter._reconnect_loop()

        assert not reconnect_called  # connected → no reconnect


# ---------------------------------------------------------------------------
# _knx_connect_error_detail — Docker bridge / interface resolution hint
# Issue #393
# ---------------------------------------------------------------------------


class TestKnxConnectErrorDetail:
    def test_gateway_unreachable_adds_docker_hint(self):
        """'Could not fetch gateway info' gets the Docker bridge hint appended."""
        exc = Exception("Could not fetch gateway info from 192.168.1.152:3671")
        detail = _knx_connect_error_detail(exc)
        assert "192.168.1.152" in detail
        assert "Docker" in detail or "docker" in detail
        assert "network_mode" in detail

    def test_did_not_respond_adds_docker_hint(self):
        """'did not respond in time' also triggers the Docker hint."""
        exc = Exception("KNX bus did not respond in time (2 secs) to request of type 'DescriptionQuery'")
        detail = _knx_connect_error_detail(exc)
        assert "Docker" in detail or "docker" in detail
        assert "network_mode" in detail

    def test_description_query_case_insensitive(self):
        exc = Exception("DescriptionQuery timeout for 192.168.1.100")
        detail = _knx_connect_error_detail(exc)
        assert "network_mode" in detail

    def test_no_more_connections_adds_hint(self):
        """E_NO_MORE_CONNECTIONS gets the 'all tunnel slots occupied' hint."""
        inner = Exception("ConnectRequest failed. Status code: ErrorCode.E_NO_MORE_CONNECTIONS")
        exc = Exception("Tunnel connection could not be established")
        exc.__cause__ = inner
        detail = _knx_connect_error_detail(exc)
        assert "E_NO_MORE_CONNECTIONS" in detail
        assert "Tunnel-Verbindungsplätze" in detail or "belegt" in detail

    def test_unrelated_error_unchanged(self):
        """Errors not matching any known pattern are returned unchanged."""
        exc = Exception("Connection refused by host")
        detail = _knx_connect_error_detail(exc)
        assert detail == "Connection refused by host"
        assert "Docker" not in detail

    def test_detail_starts_with_original_message(self):
        """The original xknx message must appear verbatim at the start."""
        original = "Could not fetch gateway info from 10.0.0.1:3671"
        exc = Exception(original)
        detail = _knx_connect_error_detail(exc)
        assert detail.startswith(original)

    @pytest.mark.asyncio
    async def test_do_connect_publishes_docker_hint_on_gateway_timeout(self, mock_bus, monkeypatch):
        """_do_connect() emits the Docker hint in the status detail on gateway timeout."""
        from unittest.mock import MagicMock

        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={"connection_type": "tunneling_secure", "host": "192.168.1.152"},
        )

        class _FakeXKNX:
            async def start(self):
                raise RuntimeError("Could not fetch gateway info from 192.168.1.152:3671")

            async def stop(self):
                pass

            telegram_queue = MagicMock()

        import xknx as _xknx_mod

        monkeypatch.setattr(_xknx_mod, "XKNX", lambda **kw: _FakeXKNX())

        await adapter._do_connect()

        events = [c.args[0] for c in mock_bus.publish.call_args_list]
        error_events = [e for e in events if hasattr(e, "connected") and not e.connected]
        assert error_events, "expected at least one error status event"
        assert "network_mode" in error_events[-1].detail


# ---------------------------------------------------------------------------
# _secure_config_from_keyfile — bypasses UDP DescriptionRequest (Issue #393)
# ---------------------------------------------------------------------------


class TestSecureConfigFromKeyfile:
    """_secure_config_from_keyfile() must extract credentials from a .knxkeys file
    so that xknx receives explicit user_id/user_password/device_auth and skips
    the internal UDP DescriptionRequest that fails in Docker bridge networks."""

    def _make_keyring_mock(self, *, user_id: int = 2, individual_address: str = "1.1.100") -> Any:
        from unittest.mock import MagicMock

        from xknx.secure.keyring import InterfaceType

        iface = MagicMock()
        iface.type = InterfaceType.TUNNELING
        iface.individual_address = MagicMock()
        iface.individual_address.__str__ = lambda self, ia=individual_address: ia
        iface.individual_address.__eq__ = lambda self, other: str(self) == str(other)
        iface.user_id = user_id
        iface.decrypted_password = "tunnelpass"
        iface.decrypted_authentication = "devauth"

        keyring = MagicMock()
        keyring.interfaces = [iface]
        keyring.get_tunnel_interface_by_individual_address = lambda ia: iface if str(ia) == individual_address else None
        keyring.backbone = None
        return keyring, iface

    def _make_backbone_keyring_mock(self) -> Any:
        from unittest.mock import MagicMock

        backbone = MagicMock()
        backbone.decrypted_key = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")

        keyring = MagicMock()
        keyring.interfaces = []
        keyring.backbone = backbone
        return keyring

    def test_tunneling_secure_returns_explicit_credentials(self, monkeypatch):
        """For tunneling_secure the result must carry user_id, user_password, device_auth
        AND the keyring object (for data_secure_init) but NOT a keyfile path."""
        from xknx.io import SecureConfig

        keyring, _iface = self._make_keyring_mock()
        monkeypatch.setattr(
            "obs.adapters.knx.adapter.sync_load_keyring",
            lambda path, pw: keyring,
        )

        result = _secure_config_from_keyfile(
            "/data/knxkeys/test.knxkeys",
            "secret",
            "tunneling_secure",
            "1.1.100",
        )

        assert result is not None
        sc, resolved_ia = result
        assert isinstance(sc, SecureConfig)
        assert sc.user_id == 2
        assert sc.user_password == "tunnelpass"
        assert sc.device_authentication_password == "devauth"
        # keyring must be present so xknx can do data_secure_init
        assert sc.keyring is keyring
        # but no file path — that would re-trigger UDP DescriptionRequest
        assert sc.knxkeys_file_path is None
        # resolved address must match the keyfile interface's address
        assert resolved_ia == "1.1.100"

    def test_tunneling_secure_no_keyfile_path_in_result(self, monkeypatch):
        """The returned SecureConfig must NOT contain the keyfile path — that would
        re-trigger xknx's UDP DescriptionRequest on the first connection attempt."""
        keyring, _ = self._make_keyring_mock()
        monkeypatch.setattr(
            "obs.adapters.knx.adapter.sync_load_keyring",
            lambda path, pw: keyring,
        )

        result = _secure_config_from_keyfile("/data/knxkeys/test.knxkeys", "pw", "tunneling_secure", "1.1.100")
        assert result is not None
        sc, _ = result
        assert sc.knxkeys_file_path is None

    def test_tunneling_secure_fallback_when_ia_not_found(self, monkeypatch):
        """If the individual_address isn't in the keyfile, fall back to the first tunnel."""
        keyring, iface = self._make_keyring_mock(individual_address="1.1.100")
        monkeypatch.setattr(
            "obs.adapters.knx.adapter.sync_load_keyring",
            lambda path, pw: keyring,
        )

        result = _secure_config_from_keyfile("/data/knxkeys/test.knxkeys", "pw", "tunneling_secure", "9.9.9")
        # Should still return a SecureConfig using the first available interface
        assert result is not None
        sc, resolved_ia = result
        assert sc.user_id == iface.user_id
        # resolved address must be the fallback interface's address, not the configured "9.9.9"
        assert resolved_ia == "1.1.100"

    def test_tunneling_secure_returns_none_when_no_tunnels(self, monkeypatch):
        """Returns None when keyfile has no tunneling interfaces."""
        from unittest.mock import MagicMock

        keyring = MagicMock()
        keyring.interfaces = []
        keyring.backbone = None
        keyring.get_tunnel_interface_by_individual_address.return_value = None
        monkeypatch.setattr(
            "obs.adapters.knx.adapter.sync_load_keyring",
            lambda path, pw: keyring,
        )

        result = _secure_config_from_keyfile("/data/knxkeys/test.knxkeys", "pw", "tunneling_secure", "1.1.100")
        assert result is None

    def test_routing_secure_extracts_backbone_key(self, monkeypatch):
        """For routing_secure the result carries a hex backbone_key."""
        from xknx.io import SecureConfig

        keyring = self._make_backbone_keyring_mock()
        monkeypatch.setattr(
            "obs.adapters.knx.adapter.sync_load_keyring",
            lambda path, pw: keyring,
        )

        result = _secure_config_from_keyfile("/data/knxkeys/test.knxkeys", "pw", "routing_secure", "1.1.255")
        assert result is not None
        sc, resolved_ia = result
        assert isinstance(sc, SecureConfig)
        # SecureConfig.backbone_key stores bytes internally (converts from hex)
        expected_bytes = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")
        assert sc.backbone_key == expected_bytes
        # keyring must be passed for data_secure_init
        assert sc.keyring is keyring
        # routing keeps the configured individual_address unchanged
        assert resolved_ia == "1.1.255"

    def test_routing_secure_returns_none_when_no_backbone(self, monkeypatch):
        """Returns None when keyfile has no backbone."""
        from unittest.mock import MagicMock

        keyring = MagicMock()
        keyring.interfaces = []
        keyring.backbone = None
        monkeypatch.setattr(
            "obs.adapters.knx.adapter.sync_load_keyring",
            lambda path, pw: keyring,
        )

        result = _secure_config_from_keyfile("/data/knxkeys/test.knxkeys", "pw", "routing_secure", "1.1.255")
        assert result is None

    @pytest.mark.asyncio
    async def test_do_connect_tunneling_secure_uses_explicit_credentials(self, mock_bus, monkeypatch):
        """_do_connect() with keyfile calls _secure_config_from_keyfile — no keyfile
        path reaches xknx, so no UDP DescriptionRequest is triggered."""
        from unittest.mock import MagicMock

        from xknx.io import SecureConfig

        # Return a SecureConfig with explicit credentials (no keyfile path)
        explicit_sc = SecureConfig(
            device_authentication_password="devauth",
            user_id=2,
            user_password="tunnelpass",
        )
        monkeypatch.setattr(
            "obs.adapters.knx.adapter._secure_config_from_keyfile",
            lambda *a, **kw: (explicit_sc, "1.1.100"),
        )

        captured_conn_cfg = {}

        class _FakeXKNX:
            def __init__(self, **kw):
                captured_conn_cfg.update(kw)

            async def start(self):
                pass

            async def stop(self):
                pass

            devices = MagicMock()
            devices.__iter__ = lambda self: iter([])
            devices.__len__ = lambda self: 0
            telegrams = MagicMock()
            telegram_queue = MagicMock()

        import xknx as _xknx_mod

        monkeypatch.setattr(_xknx_mod, "XKNX", lambda **kw: _FakeXKNX(**kw))

        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={
                "connection_type": "tunneling_secure",
                "host": "192.168.1.152",
                "knxkeys_file_path": "/data/knxkeys/test.knxkeys",
                "knxkeys_password": "secret",
                "individual_address": "1.1.100",
            },
        )
        await adapter._do_connect()

        # Verify the connection_config passed to xknx has NO keyfile path
        conn_cfg = captured_conn_cfg.get("connection_config")
        assert conn_cfg is not None
        sc = conn_cfg.secure_config
        assert sc is not None
        assert sc.knxkeys_file_path is None
        assert sc.user_id == 2
        # individual_address in ConnectionConfig must come from the resolved keyfile address
        assert str(conn_cfg.individual_address) == "1.1.100"

    @pytest.mark.asyncio
    async def test_do_connect_uses_fallback_individual_address(self, mock_bus, monkeypatch):
        """When _secure_config_from_keyfile falls back to the first tunnel interface,
        _do_connect() must use the fallback's individual_address in ConnectionConfig,
        not the stale configured value (e.g. '1.1.255')."""
        from unittest.mock import MagicMock

        from xknx.io import SecureConfig

        fallback_sc = SecureConfig(device_authentication_password="devauth", user_id=3, user_password="pw")
        # Simulate fallback: configured address was "1.1.255", keyfile resolved to "1.1.50"
        monkeypatch.setattr(
            "obs.adapters.knx.adapter._secure_config_from_keyfile",
            lambda *a, **kw: (fallback_sc, "1.1.50"),
        )

        captured_conn_cfg = {}

        class _FakeXKNX:
            def __init__(self, **kw):
                captured_conn_cfg.update(kw)

            async def start(self):
                pass

            async def stop(self):
                pass

            devices = MagicMock()
            devices.__iter__ = lambda self: iter([])
            devices.__len__ = lambda self: 0
            telegrams = MagicMock()
            telegram_queue = MagicMock()

        import xknx as _xknx_mod

        monkeypatch.setattr(_xknx_mod, "XKNX", lambda **kw: _FakeXKNX(**kw))

        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={
                "connection_type": "tunneling_secure",
                "host": "192.168.1.152",
                "knxkeys_file_path": "/data/knxkeys/test.knxkeys",
                "knxkeys_password": "secret",
                "individual_address": "1.1.255",  # stale/default — keyfile overrides to 1.1.50
            },
        )
        await adapter._do_connect()

        conn_cfg = captured_conn_cfg.get("connection_config")
        assert conn_cfg is not None
        # Must use fallback address from keyfile, not the configured "1.1.255"
        assert str(conn_cfg.individual_address) == "1.1.50"

    @pytest.mark.asyncio
    async def test_do_connect_routing_secure_no_backbone_shows_backbone_error(self, mock_bus, monkeypatch):
        """When routing_secure keyfile has no backbone, error message must mention backbone,
        not individual_address (which is irrelevant for routing)."""
        monkeypatch.setattr(
            "obs.adapters.knx.adapter._secure_config_from_keyfile",
            lambda *a, **kw: None,
        )

        adapter = KnxAdapter(
            event_bus=mock_bus,
            config={
                "connection_type": "routing_secure",
                "knxkeys_file_path": "/data/knxkeys/test.knxkeys",
                "knxkeys_password": "secret",
            },
        )
        await adapter._do_connect()

        events = [c.args[0] for c in mock_bus.publish.call_args_list]
        error_events = [e for e in events if hasattr(e, "connected") and not e.connected]
        assert error_events
        assert "Backbone" in error_events[-1].detail or "backbone" in error_events[-1].detail.lower()
        assert "Individual Address" not in error_events[-1].detail


# ---------------------------------------------------------------------------
# _on_telegram — non-finite float guard (issue #827)
# ---------------------------------------------------------------------------


class TestOnTelegramNonFiniteFloat:
    """Issue #827: DPT decoders that return inf / -inf / nan must not propagate
    non-finite floats downstream to InfluxDB.  The adapter must set
    quality='bad' and value=None instead of publishing the raw IEEE754 special."""

    def _make_adapter(self, mock_bus) -> KnxAdapter:
        return KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})

    def _make_bad_dpt(self, return_value: float):
        from unittest.mock import MagicMock

        bad_dpt = MagicMock()
        bad_dpt.dpt_id = "DPT13.012"
        bad_dpt.decoder = MagicMock(return_value=return_value)
        return bad_dpt

    def _make_telegram(self, ga: str, raw_bytes: bytes) -> Telegram:
        return Telegram(
            destination_address=GroupAddress(ga),
            payload=GroupValueWrite(DPTArray(list(raw_bytes))),
        )

    @pytest.mark.asyncio
    async def test_positive_infinity_sets_quality_bad_and_value_none(self, mock_bus):
        """float('inf') from DPT decoder → quality='bad', value=None."""
        adapter = self._make_adapter(mock_bus)
        bad_dpt = self._make_bad_dpt(float("inf"))
        binding = make_binding({"group_address": "9/6/29", "dpt_id": "DPT13.012"})
        adapter._ga_source_map["9/6/29"] = [(binding, bad_dpt)]

        await adapter._on_telegram(self._make_telegram("9/6/29", b"\x7f\xff\xff\xff"))

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.quality == "bad", f"expected quality='bad', got {event.quality!r}"
        assert event.value is None, f"expected value=None, got {event.value!r}"

    @pytest.mark.asyncio
    async def test_negative_infinity_sets_quality_bad_and_value_none(self, mock_bus):
        """float('-inf') from DPT decoder → quality='bad', value=None."""
        adapter = self._make_adapter(mock_bus)
        bad_dpt = self._make_bad_dpt(float("-inf"))
        binding = make_binding({"group_address": "9/6/29", "dpt_id": "DPT13.012"})
        adapter._ga_source_map["9/6/29"] = [(binding, bad_dpt)]

        await adapter._on_telegram(self._make_telegram("9/6/29", b"\x80\x00\x00\x00"))

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.quality == "bad", f"expected quality='bad', got {event.quality!r}"
        assert event.value is None, f"expected value=None, got {event.value!r}"

    @pytest.mark.asyncio
    async def test_nan_sets_quality_bad_and_value_none(self, mock_bus):
        """float('nan') from DPT decoder → quality='bad', value=None."""
        adapter = self._make_adapter(mock_bus)
        bad_dpt = self._make_bad_dpt(float("nan"))
        binding = make_binding({"group_address": "9/6/29", "dpt_id": "DPT13.012"})
        adapter._ga_source_map["9/6/29"] = [(binding, bad_dpt)]

        await adapter._on_telegram(self._make_telegram("9/6/29", b"\x00\x00\x00\x00"))

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.quality == "bad", f"expected quality='bad', got {event.quality!r}"
        assert event.value is None, f"expected value=None, got {event.value!r}"

    @pytest.mark.asyncio
    async def test_non_finite_skips_value_formula(self, mock_bus):
        """The non-finite guard must fire BEFORE value_formula is applied.
        Applying a formula to inf/nan would still yield inf/nan and reach InfluxDB."""
        adapter = self._make_adapter(mock_bus)
        bad_dpt = self._make_bad_dpt(float("inf"))
        binding = make_binding(
            {"group_address": "9/6/29", "dpt_id": "DPT13.012"},
            value_formula="x * 2",
        )
        adapter._ga_source_map["9/6/29"] = [(binding, bad_dpt)]

        await adapter._on_telegram(self._make_telegram("9/6/29", b"\x7f\xff\xff\xff"))

        event = mock_bus.publish.call_args[0][0]
        assert event.quality == "bad"
        assert event.value is None

    @pytest.mark.asyncio
    async def test_non_finite_skips_value_map(self, mock_bus):
        """value_map must not run after the non-finite guard sets value=None.
        A value_map with a 'none' key would otherwise override the null sentinel."""
        adapter = self._make_adapter(mock_bus)
        bad_dpt = self._make_bad_dpt(float("nan"))
        binding = make_binding(
            {"group_address": "9/6/29", "dpt_id": "DPT13.012"},
            value_map={"none": "MAPPED"},
        )
        adapter._ga_source_map["9/6/29"] = [(binding, bad_dpt)]

        await adapter._on_telegram(self._make_telegram("9/6/29", b"\x00\x00\x00\x00"))

        event = mock_bus.publish.call_args[0][0]
        assert event.quality == "bad"
        assert event.value is None

    @pytest.mark.asyncio
    async def test_finite_float_still_published_with_good_quality(self, mock_bus):
        """Regression guard: a normal finite float is unaffected by the new check."""
        adapter = self._make_adapter(mock_bus)
        dpt = DPTRegistry.get("DPT9.001")
        binding = make_binding({"group_address": "1/2/3", "dpt_id": "DPT9.001"})
        adapter._ga_source_map["1/2/3"] = [(binding, dpt)]

        raw = dpt.encoder(42.0)
        await adapter._on_telegram(self._make_telegram("1/2/3", raw))

        event = mock_bus.publish.call_args[0][0]
        assert event.quality == "good"
        assert event.value is not None
        assert abs(event.value - 42.0) < 0.5


# ---------------------------------------------------------------------------
# Periodic GroupValueRead — issue #1402
# ---------------------------------------------------------------------------


async def _settle(rounds: int = 5) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


class TestPeriodicRead:
    def _make_adapter(self, mock_bus, monkeypatch, bindings=None, connected=True):
        from unittest.mock import AsyncMock, MagicMock

        monkeypatch.setattr(KnxAdapter, "_read_poll_start_delay", staticmethod(lambda interval_s: 0.0))
        adapter = KnxAdapter(event_bus=mock_bus, config={"host": "127.0.0.1"})
        adapter._bindings = bindings or []
        adapter._connected = connected
        mock_xknx = MagicMock()
        mock_xknx.stop = AsyncMock()
        mock_xknx.telegrams.put = AsyncMock()
        mock_xknx.devices.__iter__ = MagicMock(return_value=iter([]))
        mock_xknx.connection_manager.connected = asyncio.Event()
        mock_xknx.connection_manager.connected.set()
        adapter._xknx = mock_xknx
        return adapter, mock_xknx

    @staticmethod
    def _read_targets(mock_xknx):
        targets = []
        for call in mock_xknx.telegrams.put.call_args_list:
            telegram = call.args[0]
            assert isinstance(telegram.payload, GroupValueRead)
            targets.append(str(telegram.destination_address))
        return targets

    def test_transmitted_read_is_ignored_without_error_log(self, mock_bus, monkeypatch, caplog):
        """An outgoing poll read reaches _on_telegram_transmitted; it has no value to confirm (#1406 F1)."""
        import logging

        adapter, _ = self._make_adapter(mock_bus, monkeypatch)
        telegram = Telegram(
            destination_address=GroupAddress("1/2/4"),
            direction=TelegramDirection.OUTGOING,
            payload=GroupValueRead(),
        )

        with caplog.at_level(logging.DEBUG, logger="obs.adapters.knx"):
            adapter._on_telegram_transmitted(telegram)

        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
        assert adapter._pending_transmissions == {}
        assert adapter._outgoing_confirmation_owners == {}
        assert adapter._recent_writes == {}

    def test_start_delay_is_bounded_by_interval_and_spread(self):
        for _ in range(50):
            assert 0.0 <= KnxAdapter._read_poll_start_delay(READ_INTERVAL_MIN_S) <= READ_INTERVAL_MIN_S
            assert 0.0 <= KnxAdapter._read_poll_start_delay(3600) <= READ_POLL_START_SPREAD_S

    @pytest.mark.asyncio
    async def test_source_and_both_bindings_poll_dest_and_unconfigured_do_not(self, mock_bus, monkeypatch):
        source = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "read_interval_s": 60}, direction="SOURCE")
        both = make_binding(
            {"group_address": "1/1/2", "dpt_id": "DPT9.001", "state_group_address": "1/1/3", "read_interval_s": 60},
            direction="BOTH",
        )
        dest = make_binding({"group_address": "1/1/4", "dpt_id": "DPT9.001", "read_interval_s": 60}, direction="DEST")
        unconfigured = make_binding({"group_address": "1/1/5", "dpt_id": "DPT9.001"}, direction="SOURCE")
        disabled = make_binding({"group_address": "1/1/6", "dpt_id": "DPT9.001", "read_interval_s": 0}, direction="SOURCE")
        adapter, mock_xknx = self._make_adapter(mock_bus, monkeypatch, [source, both, dest, unconfigured, disabled])

        await adapter._on_bindings_reloaded()
        await _settle()

        # state_group_address wins over group_address, as in read()
        assert set(adapter._read_poll_tasks) == {"1/1/1", "1/1/3"}
        assert sorted(self._read_targets(mock_xknx)) == ["1/1/1", "1/1/3"]
        await adapter.disconnect()

    @pytest.mark.asyncio
    async def test_bindings_sharing_a_ga_share_one_poller_at_the_shortest_interval(self, mock_bus, monkeypatch):
        slow = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "state_group_address": "1/1/9", "read_interval_s": 120})
        fast = make_binding({"group_address": "1/1/2", "dpt_id": "DPT9.001", "state_group_address": "1/1/9", "read_interval_s": 30})
        slower = make_binding({"group_address": "1/1/9", "dpt_id": "DPT9.001", "read_interval_s": 60})
        adapter, mock_xknx = self._make_adapter(mock_bus, monkeypatch, [slow, fast, slower])

        await adapter._on_bindings_reloaded()
        await _settle()

        assert list(adapter._read_poll_tasks) == ["1/1/9"]
        assert adapter._read_poll_tasks["1/1/9"][0] == 30
        assert self._read_targets(mock_xknx) == ["1/1/9"]
        await adapter.disconnect()

    @pytest.mark.asyncio
    async def test_no_pollers_while_not_connected(self, mock_bus, monkeypatch):
        binding = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "read_interval_s": 60})
        adapter, mock_xknx = self._make_adapter(mock_bus, monkeypatch, [binding], connected=False)

        await adapter._on_bindings_reloaded()
        await _settle()

        assert adapter._read_poll_tasks == {}
        mock_xknx.telegrams.put.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_pollers_once_stopped(self, mock_bus, monkeypatch):
        binding = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "read_interval_s": 60})
        adapter, _ = self._make_adapter(mock_bus, monkeypatch, [binding])
        adapter._stopped = True

        await adapter._on_bindings_reloaded()

        assert adapter._read_poll_tasks == {}

    @pytest.mark.asyncio
    async def test_reload_keeps_unchanged_and_replans_changed_or_removed(self, mock_bus, monkeypatch):
        kept = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "read_interval_s": 60})
        changed = make_binding({"group_address": "1/1/2", "dpt_id": "DPT9.001", "read_interval_s": 60})
        removed = make_binding({"group_address": "1/1/3", "dpt_id": "DPT9.001", "read_interval_s": 60})
        to_dest = make_binding({"group_address": "1/1/4", "dpt_id": "DPT9.001", "read_interval_s": 60}, direction="BOTH")
        adapter, mock_xknx = self._make_adapter(mock_bus, monkeypatch, [kept, changed, removed, to_dest])
        await adapter._on_bindings_reloaded()
        await _settle()
        before = {ga: task for ga, (_, task) in adapter._read_poll_tasks.items()}
        assert len(before) == 4

        changed_new = make_binding({"group_address": "1/1/2", "dpt_id": "DPT9.001", "read_interval_s": 30})
        changed_new.id = changed.id
        to_dest_new = make_binding({"group_address": "1/1/4", "dpt_id": "DPT9.001", "read_interval_s": 60}, direction="DEST")
        to_dest_new.id = to_dest.id
        adapter._bindings = [kept, changed_new, to_dest_new]
        mock_xknx.telegrams.put.reset_mock()
        await adapter._on_bindings_reloaded()
        await _settle()

        assert set(adapter._read_poll_tasks) == {"1/1/1", "1/1/2"}
        assert adapter._read_poll_tasks["1/1/1"][1] is before["1/1/1"]
        assert adapter._read_poll_tasks["1/1/2"][1] is not before["1/1/2"]
        assert adapter._read_poll_tasks["1/1/2"][0] == 30
        assert before["1/1/2"].cancelled()
        assert before["1/1/3"].cancelled()
        assert before["1/1/4"].cancelled()
        # Only the re-planned poller reads again; the unchanged one keeps its rhythm
        assert self._read_targets(mock_xknx) == ["1/1/2"]
        await adapter.disconnect()

    def test_reconcile_never_yields_so_overlapping_reloads_cannot_interleave(self):
        """Review finding: an awaiting reconcile let an older reload re-add a poller a newer one removed."""
        assert not inspect.iscoroutinefunction(KnxAdapter._sync_read_pollers)

    @pytest.mark.asyncio
    async def test_disconnect_cancels_all_pollers(self, mock_bus, monkeypatch):
        bindings = [make_binding({"group_address": f"1/1/{i}", "dpt_id": "DPT9.001", "read_interval_s": 60}) for i in range(3)]
        adapter, _ = self._make_adapter(mock_bus, monkeypatch, bindings)
        await adapter._on_bindings_reloaded()
        tasks = [task for _, task in adapter._read_poll_tasks.values()]

        await adapter.disconnect()

        assert adapter._read_poll_tasks == {}
        assert all(task.cancelled() for task in tasks)

    @pytest.mark.asyncio
    async def test_reconnect_restarts_the_poller_without_duplicates(self, mock_bus, monkeypatch):
        from unittest.mock import patch

        binding = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "read_interval_s": 60})
        adapter, _ = self._make_adapter(mock_bus, monkeypatch, [binding])
        await adapter._on_bindings_reloaded()
        await _settle()
        task = adapter._read_poll_tasks["1/1/1"][1]
        new_xknx = TestKnxAdapterConnectDisconnect()._make_mock_xknx()
        new_xknx.connection_manager.connected = asyncio.Event()
        new_xknx.connection_manager.connected.set()

        with patch("xknx.XKNX", return_value=new_xknx):
            await adapter._do_connect()
        await _settle()

        # One poller on the new instance, which reads right away instead of a full interval later
        assert list(adapter._read_poll_tasks) == ["1/1/1"]
        interval_s, new_task = adapter._read_poll_tasks["1/1/1"]
        assert interval_s == 60
        assert task.cancelled()
        assert not new_task.done()
        assert self._read_targets(new_xknx) == ["1/1/1"]
        await adapter.disconnect()

    @pytest.mark.asyncio
    async def test_failed_reconnect_stops_polling(self, mock_bus, monkeypatch):
        from unittest.mock import AsyncMock, patch

        binding = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "read_interval_s": 60})
        adapter, _ = self._make_adapter(mock_bus, monkeypatch, [binding])
        await adapter._on_bindings_reloaded()
        task = adapter._read_poll_tasks["1/1/1"][1]
        failing_xknx = TestKnxAdapterConnectDisconnect()._make_mock_xknx()
        failing_xknx.start = AsyncMock(side_effect=OSError("unreachable"))

        with patch("xknx.XKNX", return_value=failing_xknx):
            await adapter._do_connect()
        await _settle()

        # Stopped without waiting for a binding reload, and none comes back on one
        assert adapter.connected is False
        assert task.cancelled()
        assert adapter._read_poll_tasks == {}
        await adapter._on_bindings_reloaded()
        assert adapter._read_poll_tasks == {}

    @pytest.mark.asyncio
    async def test_failed_connect_after_start_stops_polling(self, mock_bus, monkeypatch):
        """The pollers _on_bindings_reloaded started must not outlive a connect that then fails."""
        from unittest.mock import patch

        binding = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "read_interval_s": 60})
        adapter, _ = self._make_adapter(mock_bus, monkeypatch, [binding], connected=False)
        new_xknx = TestKnxAdapterConnectDisconnect()._make_mock_xknx()
        reload = adapter._on_bindings_reloaded
        started = []

        async def reload_then_fail():
            await reload()
            started.extend(adapter._read_poll_tasks)
            raise RuntimeError("sniffer setup failed")

        adapter._on_bindings_reloaded = reload_then_fail
        with patch("xknx.XKNX", return_value=new_xknx):
            await adapter._do_connect()

        assert started == ["1/1/1"]
        assert adapter.connected is False
        assert adapter._read_poll_tasks == {}

    @pytest.mark.asyncio
    async def test_tunnel_reconnect_catches_up_only_skipped_reads(self, mock_bus, monkeypatch):
        """A read skipped while xknx re-established its tunnel is repeated right away; the others keep their rhythm."""
        from xknx.core.connection_state import XknxConnectionState

        missed = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "read_interval_s": 3600})
        on_time = make_binding({"group_address": "1/1/2", "dpt_id": "DPT9.001", "read_interval_s": 60})
        adapter, mock_xknx = self._make_adapter(mock_bus, monkeypatch, [missed])
        mock_xknx.connection_manager.connected.clear()
        await adapter._on_bindings_reloaded()
        await _settle()
        assert adapter._read_poll_skipped == {"1/1/1"}
        mock_xknx.connection_manager.connected.set()
        adapter._bindings = [missed, on_time]
        await adapter._on_bindings_reloaded()
        await _settle()
        before = {ga: task for ga, (_, task) in adapter._read_poll_tasks.items()}
        mock_xknx.telegrams.put.reset_mock()

        adapter._on_xknx_connection_state(XknxConnectionState.CONNECTED)
        await _settle()

        assert {ga: interval_s for ga, (interval_s, _) in adapter._read_poll_tasks.items()} == {"1/1/1": 3600, "1/1/2": 60}
        assert before["1/1/1"].cancelled()
        assert adapter._read_poll_tasks["1/1/2"][1] is before["1/1/2"]
        assert self._read_targets(mock_xknx) == ["1/1/1"]
        assert adapter._read_poll_skipped == set()
        await adapter.disconnect()

    @pytest.mark.asyncio
    async def test_flapping_tunnel_without_skipped_reads_restarts_nothing(self, mock_bus, monkeypatch):
        from xknx.core.connection_state import XknxConnectionState

        binding = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "read_interval_s": 60})
        adapter, mock_xknx = self._make_adapter(mock_bus, monkeypatch, [binding])
        await adapter._on_bindings_reloaded()
        await _settle()
        task = adapter._read_poll_tasks["1/1/1"][1]
        mock_xknx.telegrams.put.reset_mock()

        for _ in range(3):
            adapter._on_xknx_connection_state(XknxConnectionState.CONNECTED)
        await _settle()

        assert adapter._read_poll_tasks == {"1/1/1": (60, task)}
        mock_xknx.telegrams.put.assert_not_called()
        await adapter.disconnect()

    @pytest.mark.asyncio
    async def test_removed_poller_forgets_its_skipped_read(self, mock_bus, monkeypatch):
        binding = make_binding({"group_address": "1/1/1", "dpt_id": "DPT9.001", "read_interval_s": 60})
        adapter, mock_xknx = self._make_adapter(mock_bus, monkeypatch, [binding])
        mock_xknx.connection_manager.connected.clear()
        await adapter._on_bindings_reloaded()
        await _settle()
        assert adapter._read_poll_skipped == {"1/1/1"}

        adapter._bindings = []
        await adapter._on_bindings_reloaded()

        assert adapter._read_poll_skipped == set()

    @pytest.mark.asyncio
    async def test_tunnel_reconnect_without_pollers_starts_none(self, mock_bus, monkeypatch):
        from xknx.core.connection_state import XknxConnectionState

        adapter, mock_xknx = self._make_adapter(mock_bus, monkeypatch)

        adapter._on_xknx_connection_state(XknxConnectionState.CONNECTED)
        await _settle()

        assert adapter._read_poll_tasks == {}
        mock_xknx.telegrams.put.assert_not_called()

    @pytest.mark.asyncio
    async def test_bus_connected_requires_obs_state_xknx_and_tunnel(self, mock_bus, monkeypatch):
        adapter, mock_xknx = self._make_adapter(mock_bus, monkeypatch)
        assert adapter._bus_connected() is True

        mock_xknx.connection_manager.connected.clear()
        assert adapter._bus_connected() is False

        mock_xknx.connection_manager.connected.set()
        adapter._xknx = None
        assert adapter._bus_connected() is False

        adapter._xknx = mock_xknx
        adapter._connected = False
        assert adapter._bus_connected() is False

    @pytest.mark.asyncio
    async def test_loop_survives_read_errors_and_skips_while_tunnel_is_down(self, mock_bus, monkeypatch, caplog):
        from unittest.mock import AsyncMock

        adapter, mock_xknx = self._make_adapter(mock_bus, monkeypatch)
        reads = []

        async def flaky_read(ga):
            reads.append(ga)
            if len(reads) == 1:
                raise RuntimeError("bus error")
            if len(reads) == 3:
                # xknx drops the tunnel on its own; OBS' _connected stays True
                mock_xknx.connection_manager.connected.clear()

        adapter._send_group_value_read = AsyncMock(side_effect=flaky_read)
        task = asyncio.ensure_future(adapter._read_poll_loop("1/1/1", 0))
        await _settle(20)

        # 1st read raised, loop went on; after the 3rd the tunnel dropped → no further reads
        assert len(reads) == 3
        assert "KNX periodic read failed" in caplog.text

        mock_xknx.connection_manager.connected.set()
        await _settle(5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert len(reads) > 3

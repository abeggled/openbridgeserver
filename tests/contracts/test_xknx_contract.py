"""Contract tests for xknx — verifies the import paths and API surface used by obs.adapters.knx."""

from __future__ import annotations

import pytest

xknx = pytest.importorskip("xknx", reason="xknx not installed")

from xknx.dpt import DPTArray, DPTBinary
from xknx.io import ConnectionConfig, ConnectionType, SecureConfig
from xknx.secure.keyring import InterfaceType, sync_load_keyring
from xknx.telegram import Telegram
from xknx.telegram.address import GroupAddress, IndividualAddress
from xknx.telegram.apci import GroupValueRead, GroupValueResponse, GroupValueWrite


class TestGroupAddress:
    def test_construction_from_string(self):
        ga = GroupAddress("1/2/3")
        assert str(ga) == "1/2/3"

    def test_equality(self):
        assert GroupAddress("1/2/3") == GroupAddress("1/2/3")
        assert GroupAddress("1/2/3") != GroupAddress("1/2/4")


class TestIndividualAddress:
    def test_construction_from_string(self):
        ia = IndividualAddress("1.1.255")
        assert str(ia) == "1.1.255"

    def test_custom_address(self):
        ia = IndividualAddress("2.3.10")
        assert str(ia) == "2.3.10"


class TestConnectionConfig:
    def test_tunneling_with_individual_address(self):
        cfg = ConnectionConfig(
            connection_type=ConnectionType.TUNNELING,
            gateway_ip="192.168.1.100",
            gateway_port=3671,
            individual_address=IndividualAddress("1.1.255"),
        )
        assert cfg.connection_type == ConnectionType.TUNNELING

    def test_routing_with_local_ip(self):
        cfg = ConnectionConfig(
            connection_type=ConnectionType.ROUTING,
            gateway_ip="224.0.23.12",
            local_ip="192.168.1.5",
        )
        assert cfg.connection_type == ConnectionType.ROUTING

    def test_tunneling_with_local_ip(self):
        """local_ip ist auch bei Tunneling gültig (Schnittstellen-Binding)."""
        cfg = ConnectionConfig(
            connection_type=ConnectionType.TUNNELING,
            gateway_ip="192.168.1.100",
            gateway_port=3671,
            local_ip="192.168.1.5",
        )
        assert cfg.connection_type == ConnectionType.TUNNELING

    def test_tunneling_tcp_secure_connection_type_exists(self):
        assert hasattr(ConnectionType, "TUNNELING_TCP_SECURE")

    def test_routing_secure_connection_type_exists(self):
        assert hasattr(ConnectionType, "ROUTING_SECURE")


class TestSecureConfig:
    def test_tunneling_secure_config(self):
        sc = SecureConfig(
            device_authentication_password="devauth",
            user_id=2,
            user_password="userpass",
        )
        assert sc is not None

    def test_routing_secure_config_with_backbone_key(self):
        # xknx erwartet backbone_key als Hex-String, nicht als bytes
        sc = SecureConfig(backbone_key="0102030405060708090a0b0c0d0e0f10")
        assert sc is not None

    def test_backbone_key_hex_parse_and_validate(self):
        """Normalisierung von Hex-String (Trennzeichen entfernen) + Längenprüfung."""
        hex_str = "0102030405060708090a0b0c0d0e0f10"
        normalized = hex_str.replace(":", "").replace(" ", "")
        assert len(bytes.fromhex(normalized)) == 16

    def test_backbone_key_with_colons(self):
        hex_str = "01:02:03:04:05:06:07:08:09:0a:0b:0c:0d:0e:0f:10"
        normalized = hex_str.replace(":", "").replace(" ", "")
        assert len(bytes.fromhex(normalized)) == 16
        sc = SecureConfig(backbone_key=normalized)
        assert sc is not None

    def test_connection_config_with_secure_config(self):
        sc = SecureConfig(
            device_authentication_password="devauth",
            user_id=2,
            user_password="userpass",
        )
        cfg = ConnectionConfig(
            connection_type=ConnectionType.TUNNELING_TCP_SECURE,
            gateway_ip="192.168.1.100",
            gateway_port=3671,
            individual_address=IndividualAddress("1.1.255"),
            secure_config=sc,
        )
        assert cfg.connection_type == ConnectionType.TUNNELING_TCP_SECURE


class TestDPTTypes:
    def test_dpt_array_from_list(self):
        arr = DPTArray([0x0C, 0x7A])
        assert arr.value == (0x0C, 0x7A)

    def test_dpt_array_single_byte(self):
        arr = DPTArray([0xFF])
        assert arr.value == (0xFF,)

    def test_dpt_binary_one(self):
        b = DPTBinary(1)
        assert b.value == 1

    def test_dpt_binary_zero(self):
        b = DPTBinary(0)
        assert b.value == 0


class TestTelegramConstruction:
    def test_with_group_value_write_dpt_binary(self):
        t = Telegram(
            destination_address=GroupAddress("0/0/1"),
            payload=GroupValueWrite(DPTBinary(1)),
        )
        assert t.destination_address == GroupAddress("0/0/1")
        assert isinstance(t.payload, GroupValueWrite)

    def test_with_group_value_write_dpt_array(self):
        t = Telegram(
            destination_address=GroupAddress("1/2/3"),
            payload=GroupValueWrite(DPTArray([0x0C, 0x7A])),
        )
        assert isinstance(t.payload, GroupValueWrite)
        assert isinstance(t.payload.value, DPTArray)

    def test_with_group_value_read(self):
        t = Telegram(
            destination_address=GroupAddress("0/0/1"),
            payload=GroupValueRead(),
        )
        assert isinstance(t.payload, GroupValueRead)

    def test_with_group_value_response(self):
        t = Telegram(
            destination_address=GroupAddress("2/3/4"),
            payload=GroupValueResponse(DPTArray([0xFF])),
        )
        assert isinstance(t.payload, GroupValueResponse)

    def test_source_address_is_individual_address(self):
        """The KNX adapter reads the sender PA from ``source_address`` (#1472)."""
        t = Telegram(
            destination_address=GroupAddress("1/2/3"),
            source_address=IndividualAddress("1.1.42"),
            payload=GroupValueWrite(DPTArray([0x0C, 0x7A])),
        )
        assert isinstance(t.source_address, IndividualAddress)
        assert str(t.source_address) == "1.1.42"

    def test_own_address_is_exposed_as_current_address(self):
        """The adapter compares a sender PA with ``XKNX.current_address`` (#1472)."""
        from xknx import XKNX

        assert isinstance(XKNX().current_address, IndividualAddress)

    def test_payload_value_access_dpt_binary(self):
        w = GroupValueWrite(DPTBinary(1))
        assert isinstance(w.value, DPTBinary)

    def test_payload_value_access_dpt_array(self):
        w = GroupValueWrite(DPTArray([0x0C, 0x7A]))
        assert isinstance(w.value, DPTArray)


class TestKeyringSurface:
    """Verify xknx keyring API used by _secure_config_from_keyfile (Issue #393)."""

    def test_sync_load_keyring_is_callable(self):
        assert callable(sync_load_keyring)

    def test_interface_type_tunneling_exists(self):
        assert hasattr(InterfaceType, "TUNNELING")

    def test_individual_address_usable_as_lookup_key(self):
        ia = IndividualAddress("1.1.100")
        assert str(ia) == "1.1.100"

    def test_secure_config_with_explicit_credentials(self):
        """SecureConfig accepts explicit user_id + passwords (no keyfile path needed)."""
        sc = SecureConfig(
            device_authentication_password="devauth",
            user_id=2,
            user_password="userpass",
        )
        assert sc is not None
        assert sc.knxkeys_file_path is None

    def test_secure_config_accepts_keyring_object(self):
        """SecureConfig accepts a pre-loaded keyring for data_secure_init."""
        from unittest.mock import MagicMock

        fake_keyring = MagicMock()
        sc = SecureConfig(
            device_authentication_password="devauth",
            user_id=2,
            user_password="userpass",
            keyring=fake_keyring,
        )
        assert sc.keyring is fake_keyring
        assert sc.knxkeys_file_path is None

    def test_secure_config_with_backbone_key_hex(self):
        """SecureConfig accepts a hex backbone_key (extracted from keyfile bytes)."""
        backbone_bytes = bytes(range(16))
        sc = SecureConfig(backbone_key=backbone_bytes.hex())
        assert sc is not None


class TestHealthDiagnosticsSurface:
    """API surface of the KNX health diagnostics (#1474): cEMI observer and management checks."""

    def test_cemi_handler_methods_the_observer_overrides(self):
        import inspect

        from xknx.cemi.cemi_handler import CEMIHandler

        assert list(inspect.signature(CEMIHandler.handle_raw_cemi).parameters) == ["self", "raw_cemi"]
        assert list(inspect.signature(CEMIHandler.handle_data_secure_key_issue).parameters) == ["self", "cemi_data", "received_data_secure"]
        assert inspect.iscoroutinefunction(CEMIHandler.send_telegram)
        assert list(inspect.signature(CEMIHandler.__init__).parameters) == ["self", "xknx"]

    def test_the_handler_of_an_instance_is_replaceable(self):
        from xknx import XKNX

        instance = XKNX()
        assert "cemi_handler" in XKNX.__slots__
        handler = instance.cemi_handler
        instance.cemi_handler = handler
        assert instance.cemi_handler is handler

    def test_cemi_frame_fields(self):
        from xknx.cemi.cemi_frame import CEMIFrame, CEMILData
        from xknx.cemi.const import CEMIMessageCode
        from xknx.cemi.flags import CEMIFlags, CEMIPriority
        from xknx.secure.data_secure import is_data_secure
        from xknx.telegram.tpci import TDataBroadcast, TDataGroup

        data = CEMILData(
            flags=CEMIFlags(repeat_on_error=True, hop_count=4, priority=CEMIPriority.URGENT),
            src_addr=IndividualAddress("1.1.5"),
            dst_addr=GroupAddress("1/2/3"),
            tpci=TDataGroup(),
            payload=GroupValueWrite(DPTBinary(1)),
        )
        parsed = CEMIFrame.from_knx(CEMIFrame(code=CEMIMessageCode.L_DATA_IND, data=data).to_knx())
        assert parsed.code is CEMIMessageCode.L_DATA_IND
        assert parsed.data.flags.repeat_on_error is True
        assert parsed.data.flags.hop_count == 4
        assert parsed.data.flags.priority.name == "URGENT"
        assert parsed.data.flags.confirm_error is False
        assert parsed.data.src_addr == IndividualAddress("1.1.5") and parsed.data.dst_addr.raw == 2563
        assert is_data_secure(parsed.data) is False
        assert CEMIMessageCode.L_DATA_CON and TDataBroadcast

    def test_exceptions_used(self):
        from xknx.exceptions import (
            CommunicationError,
            ConfirmationError,
            ConversionError,
            CouldNotParseAddress,
            ManagementConnectionError,
            UnsupportedCEMIMessage,
        )

        assert issubclass(ConfirmationError, CommunicationError)
        assert ConversionError and CouldNotParseAddress and ManagementConnectionError and UnsupportedCEMIMessage

    async def test_connectionless_device_descriptor_read_end_to_end(self, monkeypatch):
        """The PA check against the real ``Management``: send, then the descriptor response comes back."""
        from xknx import XKNX
        from xknx.cemi.cemi_handler import CEMIHandler
        from xknx.telegram.apci import DeviceDescriptorRead, DeviceDescriptorResponse
        from xknx.telegram.telegram import TelegramDirection
        from xknx.telegram.tpci import TDataIndividual

        from obs.knx_health.checks import pa_check

        instance = XKNX()
        sent: list[Telegram] = []

        async def fake_send(self, telegram):
            sent.append(telegram)
            response = Telegram(
                destination_address=instance.current_address,
                source_address=telegram.destination_address,
                payload=DeviceDescriptorResponse(descriptor=0, value=0x07B0),
                tpci=TDataIndividual(),
                direction=TelegramDirection.INCOMING,
            )
            instance.management.process(response)

        monkeypatch.setattr(CEMIHandler, "send_telegram", fake_send)
        outcome = await pa_check(instance, "1.1.5", 1.0)
        assert outcome.code == "ok" and [r.individual_address for r in outcome.responders] == ["1.1.5"]
        assert isinstance(sent[0].payload, DeviceDescriptorRead)
        assert isinstance(sent[0].tpci, TDataIndividual)

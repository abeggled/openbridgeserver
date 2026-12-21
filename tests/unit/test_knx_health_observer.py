"""cEMI observer on a real xknx instance (#1474, KNX-BUS-01)."""

from __future__ import annotations

import pytest
from xknx import XKNX
from xknx.cemi.cemi_frame import CEMIFrame, CEMILData
from xknx.cemi.cemi_handler import CEMIHandler
from xknx.cemi.const import CEMIMessageCode
from xknx.cemi.flags import CEMIFlags, CEMIPriority
from xknx.dpt import DPTBinary
from xknx.exceptions import CommunicationError, ConfirmationError
from xknx.telegram import GroupAddress, IndividualAddress, Telegram
from xknx.telegram.apci import DeviceDescriptorRead, GroupValueResponse, GroupValueWrite
from xknx.telegram.tpci import TDataBroadcast, TDataGroup, TDataIndividual

from obs.knx_health import observer
from obs.knx_health.observer import FrameInfo, frame_info_from_cemi, group_address_text, install_observer


class RecordingSink:
    def __init__(self, *, fail: bool = False, diagnostic: bool = False) -> None:
        self.calls: list[tuple] = []
        self.fail = fail
        self.diagnostic = diagnostic

    def _record(self, *call) -> None:
        self.calls.append(call)
        if self.fail:
            raise RuntimeError("sink broken")

    def on_frame_in(self, frame):
        self._record("in", frame)

    def on_confirmation(self, error):
        self._record("con", error)

    def on_parse_error(self, unsupported):
        self._record("parse", unsupported)

    def on_secure_undecodable(self, source):
        self._record("secure", source)

    def on_frame_out(self, diagnostic):
        self._record("out", diagnostic)

    def on_send_failure(self, timeout):
        self._record("send_failure", timeout)

    def is_diagnostic_outgoing(self, telegram):
        if self.fail:
            raise RuntimeError("sink broken")
        return self.diagnostic

    def on_send_done(self, telegram, error):
        self._record("done", error)

    def on_telegram_received(self, telegram):
        self._record("received", type(telegram.payload).__name__)


def _raw(code=CEMIMessageCode.L_DATA_IND, *, repeated=False, confirm_error=False, dst=None, tpci=None, payload=None, src="1.1.5") -> bytes:
    data = CEMILData(
        flags=CEMIFlags(repeat_on_error=repeated, confirm_error=confirm_error, hop_count=5, priority=CEMIPriority.NORMAL),
        src_addr=IndividualAddress(src),
        dst_addr=dst or GroupAddress("1/2/3"),
        tpci=tpci or TDataGroup(),
        payload=payload if payload is not None else GroupValueWrite(DPTBinary(1)),
    )
    return CEMIFrame(code=code, data=data).to_knx()


@pytest.fixture
def xknx_with_sink():
    xknx = XKNX()
    sink = RecordingSink()
    assert install_observer(xknx, sink) is True
    return xknx, sink


def test_group_address_text_ignores_the_xknx_display_format():
    assert group_address_text(GroupAddress("1/2/3")) == "1/2/3"
    assert group_address_text(GroupAddress(2563)) == "1/2/3"


@pytest.mark.parametrize("repeated", [False, True])
def test_received_frames_reach_the_sink_and_xknx(xknx_with_sink, repeated):
    xknx, sink = xknx_with_sink
    assert isinstance(xknx.cemi_handler, CEMIHandler)
    xknx.cemi_handler.handle_raw_cemi(_raw(repeated=repeated))
    assert sink.calls == [
        (
            "in",
            FrameInfo(
                source="1.1.5",
                destination_group="1/2/3",
                destination_individual=None,
                broadcast=False,
                apci="GroupValueWrite",
                repeated=repeated,
                hop_count=5,
                priority="normal",
                data_secure=False,
            ),
        ),
        ("received", "GroupValueWrite"),
    ]
    # xknx handles the frame unchanged afterwards.
    assert xknx.telegrams.qsize() == 1


def test_individual_and_broadcast_frames():
    individual = CEMIFrame.from_knx(_raw(dst=IndividualAddress("1.1.255"), tpci=TDataIndividual(), payload=DeviceDescriptorRead())).data
    info = frame_info_from_cemi(individual)
    assert info.destination_group is None and info.destination_individual == "1.1.255" and info.apci == "DeviceDescriptorRead"
    broadcast = CEMIFrame.from_knx(_raw(dst=GroupAddress(0), tpci=TDataBroadcast(), payload=GroupValueResponse(DPTBinary(0)))).data
    assert frame_info_from_cemi(broadcast).broadcast is True


def test_control_frame_without_payload_reports_its_tpci():
    data = CEMILData(src_addr=IndividualAddress("1.1.5"), dst_addr=IndividualAddress("1.1.255"), tpci=TDataIndividual(), payload=None)
    data.payload = None
    assert frame_info_from_cemi(data).apci == "TDataIndividual"


@pytest.mark.parametrize("error", [False, True])
def test_confirmations(xknx_with_sink, error):
    xknx, sink = xknx_with_sink
    xknx.cemi_handler.handle_raw_cemi(_raw(CEMIMessageCode.L_DATA_CON, confirm_error=error))
    assert sink.calls == [("con", error)]


def test_parse_errors_and_unsupported_frames(xknx_with_sink):
    xknx, sink = xknx_with_sink
    xknx.cemi_handler.handle_raw_cemi(b"\x29")
    xknx.cemi_handler.handle_raw_cemi(b"\x00")
    assert sink.calls == [("parse", False), ("parse", True)]


def test_non_link_layer_frames_are_ignored(xknx_with_sink):
    xknx, sink = xknx_with_sink
    xknx.cemi_handler.handle_raw_cemi(bytes([0xFC, 0, 0, 0, 0, 0, 0]))
    assert sink.calls == []


def test_request_frames_are_not_counted_as_received(xknx_with_sink):
    xknx, sink = xknx_with_sink
    xknx.cemi_handler.handle_raw_cemi(_raw(CEMIMessageCode.L_DATA_REQ))
    assert sink.calls == []


def test_a_broken_sink_never_breaks_xknx():
    xknx = XKNX()
    sink = RecordingSink(fail=True)
    install_observer(xknx, sink)
    xknx.cemi_handler.handle_raw_cemi(_raw())
    assert xknx.telegrams.qsize() == 1


def test_data_secure_key_issue(xknx_with_sink):
    xknx, sink = xknx_with_sink
    cemi = CEMIFrame.from_knx(_raw()).data
    xknx.cemi_handler.handle_data_secure_key_issue(cemi, True)
    assert sink.calls == [("secure", "1.1.5")]
    assert xknx.connection_manager.undecoded_data_secure == 1


def test_data_secure_key_issue_with_broken_sink():
    xknx = XKNX()
    install_observer(xknx, RecordingSink(fail=True))
    xknx.cemi_handler.handle_data_secure_key_issue(CEMIFrame.from_knx(_raw()).data, True)
    assert xknx.connection_manager.undecoded_data_secure == 1


def _patch_send(monkeypatch, behaviour):
    async def fake_send(self, telegram):
        if behaviour is not None:
            raise behaviour

    monkeypatch.setattr(CEMIHandler, "send_telegram", fake_send)


@pytest.mark.parametrize("diagnostic", [False, True])
async def test_sent_frames(monkeypatch, diagnostic):
    _patch_send(monkeypatch, None)
    xknx = XKNX()
    sink = RecordingSink(diagnostic=diagnostic)
    install_observer(xknx, sink)
    await xknx.cemi_handler.send_telegram(Telegram(destination_address=GroupAddress("1/2/3")))
    assert sink.calls == [("done", None), ("out", diagnostic)]


@pytest.mark.parametrize("error,timeout", [(ConfirmationError("late"), True), (CommunicationError("down"), False)])
async def test_send_failures_are_reported_and_raised(monkeypatch, error, timeout):
    _patch_send(monkeypatch, error)
    xknx = XKNX()
    sink = RecordingSink()
    install_observer(xknx, sink)
    with pytest.raises(type(error)):
        await xknx.cemi_handler.send_telegram(Telegram(destination_address=GroupAddress("1/2/3")))
    assert sink.calls == [("send_failure", timeout), ("done", str(error))]


async def test_send_with_broken_sink_still_sends(monkeypatch):
    _patch_send(monkeypatch, None)
    xknx = XKNX()
    install_observer(xknx, RecordingSink(fail=True))
    await xknx.cemi_handler.send_telegram(Telegram(destination_address=GroupAddress("1/2/3")))


async def test_send_failure_with_broken_sink_still_raises(monkeypatch):
    _patch_send(monkeypatch, ConfirmationError("late"))
    xknx = XKNX()
    install_observer(xknx, RecordingSink(fail=True))
    with pytest.raises(ConfirmationError):
        await xknx.cemi_handler.send_telegram(Telegram(destination_address=GroupAddress("1/2/3")))


async def test_an_interrupted_send_is_reported_as_done(monkeypatch):
    import asyncio

    _patch_send(monkeypatch, asyncio.CancelledError())
    xknx = XKNX()
    sink = RecordingSink()
    install_observer(xknx, sink)
    with pytest.raises(asyncio.CancelledError):
        await xknx.cemi_handler.send_telegram(Telegram(destination_address=GroupAddress("1/2/3")))
    assert sink.calls == [("done", "CancelledError")]


async def test_a_failure_without_message_names_its_type(monkeypatch):
    _patch_send(monkeypatch, CommunicationError(""))
    xknx = XKNX()
    sink = RecordingSink()
    install_observer(xknx, sink)
    with pytest.raises(CommunicationError):
        await xknx.cemi_handler.send_telegram(Telegram(destination_address=GroupAddress("1/2/3")))
    assert sink.calls == [("send_failure", False), ("done", "CommunicationError")]


def test_install_failure_keeps_the_original_handler(monkeypatch):
    monkeypatch.setattr(observer, "_HANDLER_CLASS", None)

    def broken():
        raise ImportError("no such handler")

    monkeypatch.setattr(observer, "_observing_handler_class", broken)
    xknx = XKNX()
    original = xknx.cemi_handler
    assert install_observer(xknx, RecordingSink()) is False
    assert xknx.cemi_handler is original

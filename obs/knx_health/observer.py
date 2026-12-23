"""Non-invasive cEMI observer for xknx (#1474, KNX-BUS-01).

xknx hands every received cEMI frame of every connection type to
``XKNX.cemi_handler.handle_raw_cemi`` and sends every telegram through
``XKNX.cemi_handler.send_telegram``. :func:`install_observer` swaps the handler
of one xknx instance for a subclass that reports what it sees to a
:class:`FrameSink` and then hands the frame on unchanged. No xknx fork, no
change to what xknx does with a frame; the observer parses the raw bytes a
second time so it sees the control field exactly as received.

Every observer call is guarded: an error in the diagnostics must never break
the receive or send path of the adapter.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from obs.adapters.knx.group_address import normalize_ga

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FrameInfo:
    """What the link layer tells about one received ``L_Data.ind`` frame."""

    source: str
    destination_group: str | None
    destination_individual: str | None
    broadcast: bool
    apci: str
    repeated: bool
    hop_count: int
    priority: str
    data_secure: bool


if TYPE_CHECKING:

    class FrameSink(Protocol):
        def on_frame_in(self, frame: FrameInfo) -> None: ...

        def on_confirmation(self, error: bool) -> None: ...

        def on_parse_error(self, unsupported: bool) -> None: ...

        def on_secure_undecodable(self, source: str | None) -> None: ...

        def on_frame_out(self, diagnostic: bool) -> None: ...

        def on_send_failure(self, timeout: bool) -> None: ...

        def on_send_done(self, telegram: Any, error: str | None) -> None: ...

        def on_telegram_received(self, telegram: Any) -> None: ...

        def is_diagnostic_outgoing(self, telegram: Any) -> bool: ...


def group_address_text(address: Any) -> str:
    """Internal notation of an xknx ``GroupAddress``, independent of xknx's display format (#1296)."""
    return normalize_ga(str(address.raw))


def frame_info_from_cemi(cemi_data: Any) -> FrameInfo:
    """Build a :class:`FrameInfo` from a parsed ``CEMILData``."""
    from xknx.secure.data_secure import is_data_secure
    from xknx.telegram import GroupAddress
    from xknx.telegram.tpci import TDataBroadcast

    destination = cemi_data.dst_addr
    is_group = isinstance(destination, GroupAddress)
    flags = cemi_data.flags
    payload = cemi_data.payload
    return FrameInfo(
        source=str(cemi_data.src_addr),
        destination_group=group_address_text(destination) if is_group else None,
        destination_individual=None if is_group else str(destination),
        broadcast=isinstance(cemi_data.tpci, TDataBroadcast),
        apci=type(payload).__name__ if payload is not None else type(cemi_data.tpci).__name__,
        # cEMI L_Data.ind (3/6/3 §4.1.4.3.2): repeat bit clear = repeated frame.
        # xknx exposes the cleared bit as ``repeat_on_error``.
        repeated=bool(flags.repeat_on_error),
        hop_count=int(flags.hop_count),
        priority=flags.priority.name.lower(),
        data_secure=bool(is_data_secure(cemi_data)),
    )


def _observing_handler_class() -> type:
    from xknx.cemi.cemi_frame import CEMIFrame, CEMILData
    from xknx.cemi.cemi_handler import CEMIHandler
    from xknx.cemi.const import CEMIMessageCode
    from xknx.exceptions import CommunicationError, ConfirmationError, ConversionError, UnsupportedCEMIMessage

    class ObservingCEMIHandler(CEMIHandler):
        """``CEMIHandler`` that reports each frame to a sink before handling it as usual."""

        def __init__(self, xknx: Any, sink: FrameSink) -> None:
            super().__init__(xknx)
            self.obs_sink = sink

        def handle_raw_cemi(self, raw_cemi: bytes) -> None:
            self._observe(raw_cemi)
            super().handle_raw_cemi(raw_cemi)

        def _observe(self, raw_cemi: bytes) -> None:
            try:
                try:
                    cemi = CEMIFrame.from_knx(raw_cemi)
                except UnsupportedCEMIMessage:
                    self.obs_sink.on_parse_error(True)
                    return
                except Exception:  # noqa: BLE001 -- any frame xknx cannot parse counts as a parse error
                    self.obs_sink.on_parse_error(False)
                    return
                if not isinstance(cemi.data, CEMILData):
                    return
                if cemi.code is CEMIMessageCode.L_DATA_CON:
                    self.obs_sink.on_confirmation(bool(cemi.data.flags.confirm_error))
                elif cemi.code is CEMIMessageCode.L_DATA_IND:
                    self.obs_sink.on_frame_in(frame_info_from_cemi(cemi.data))
            except Exception:
                logger.exception("KNX diagnostics: observing a cEMI frame failed")

        def handle_data_secure_key_issue(self, cemi_data: Any, received_data_secure: bool) -> None:
            try:
                self.obs_sink.on_secure_undecodable(str(cemi_data.src_addr))
            except Exception:
                logger.exception("KNX diagnostics: observing a Data Secure key issue failed")
            super().handle_data_secure_key_issue(cemi_data, received_data_secure)

        def telegram_received(self, telegram: Any) -> None:
            try:
                self.obs_sink.on_telegram_received(telegram)
            except Exception:
                logger.exception("KNX diagnostics: classifying a received telegram failed")
            super().telegram_received(telegram)

        async def send_telegram(self, telegram: Any) -> None:
            try:
                diagnostic = self.obs_sink.is_diagnostic_outgoing(telegram)
            except Exception:
                logger.exception("KNX diagnostics: classifying an outgoing telegram failed")
                diagnostic = False
            error: str | None = None
            try:
                await super().send_telegram(telegram)
            except ConfirmationError as exc:
                error = str(exc) or type(exc).__name__
                self._report_send_failure(timeout=True)
                raise
            except (CommunicationError, ConversionError) as exc:
                error = str(exc) or type(exc).__name__
                self._report_send_failure(timeout=False)
                raise
            except BaseException as exc:
                error = type(exc).__name__
                raise
            finally:
                try:
                    self.obs_sink.on_send_done(telegram, error)
                except Exception:
                    logger.exception("KNX diagnostics: observing the end of a send failed")
            try:
                self.obs_sink.on_frame_out(diagnostic)
            except Exception:
                logger.exception("KNX diagnostics: observing an outgoing frame failed")

        def _report_send_failure(self, *, timeout: bool) -> None:
            try:
                self.obs_sink.on_send_failure(timeout)
            except Exception:
                logger.exception("KNX diagnostics: observing a send failure failed")

    return ObservingCEMIHandler


_HANDLER_CLASS: type | None = None


def install_observer(xknx: Any, sink: FrameSink) -> bool:
    """Swap the cEMI handler of ``xknx`` for an observing one. Call before ``xknx.start()``.

    Returns ``False`` (diagnosis depth stays at telegram level) when the xknx
    version does not offer the expected handler API.
    """
    global _HANDLER_CLASS
    try:
        if _HANDLER_CLASS is None:
            _HANDLER_CLASS = _observing_handler_class()
        xknx.cemi_handler = _HANDLER_CLASS(xknx, sink)
        return True
    except Exception:
        logger.exception("KNX diagnostics: cEMI observer could not be installed — diagnosis limited to telegram level")
        return False

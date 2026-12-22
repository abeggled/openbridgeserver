"""Modbus TCP Adapter — Phase 3

Verbindet sich mit einem Modbus TCP Server (z.B. SPS, Wechselrichter).
Pollt SOURCE-Bindings zyklisch, schreibt DEST-Bindings auf Anfrage.

Adapter-Konfiguration (adapter_configs.config):
  host:             str    (default: "192.168.1.1")
  port:             int    (default: 502)
  timeout:          float  (default: 3.0)
  serialize_reads:  bool   (default: True)  — one in-flight I/O at a time
  startup_jitter_s: float  (default: 30.0) — max random delay before first poll
  tls:              bool   (default: False) — Modbus/TCP Security (MBAP framing inside TLS)
  tls_verify:       bool   (default: True)  — verify server certificate chain, validity and hostname
  tls_ca_file:      str?   — PEM file with the CA(s) to trust instead of the system store
  tls_client_cert_file / tls_client_key_file / tls_client_key_password: str? — optional mTLS

Binding-Konfiguration (AdapterBinding.config):
  unit_id:        int     (Modbus Slave ID, default: 1)
  register_type:  str     (holding | input | coil | discrete_input)
  address:        int     (Registeradresse, 0-basiert)
  count:          int     (Anzahl Register)
  data_format:    str     (uint16 | int16 | uint32 | int32 | float32)
  scale_factor:   float   (Rohwert × scale_factor = Ingenieurwert)
  poll_interval:  float   (Sekunden, nur für SOURCE/BOTH)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import random
import socket
import ssl
import time
from collections.abc import Iterable
from typing import Any, NamedTuple

from pydantic import BaseModel, Field, ValidationError

from obs.adapters.base import AdapterBase
from obs.adapters.modbus_base import (
    ModbusBindingConfig,
    decode_registers,
    encode_value,
    register_count,
    validate_binding_data_type,
    validate_binding_direction,
)
from obs.adapters.registry import register
from obs.core.event_bus import ORIGIN_MODBUS_UNIT, DataValueEvent, EventOrigin, endpoint_address

logger = logging.getLogger(__name__)

# Bounded poll-task drain (see ModbusTcpAdapter._drain_poll_tasks): how long to wait
# for cancelled pollers before force-closing the client, and how long after that.
_DRAIN_TIMEOUT_S = 5.0
_FORCE_CLOSE_GRACE_S = 3.0

# Kernel dead-peer detection on the gateway socket (see _apply_socket_keepalive).
# Options missing on the platform (e.g. TCP_USER_TIMEOUT outside Linux) are skipped.
_TCP_KEEPALIVE_OPTS = (
    ("TCP_KEEPIDLE", 10),
    ("TCP_KEEPINTVL", 5),
    ("TCP_KEEPCNT", 3),
    ("TCP_USER_TIMEOUT", 15000),
)


# ---------------------------------------------------------------------------
# Adapter Config
# ---------------------------------------------------------------------------


# Shared I/O semaphores keyed by (host, port). Instances polling the same
# Modbus endpoint (several devices behind one RS485/Modbus-TCP gateway) share a
# lock so their requests never overlap on the single serial bus.
_SHARED_BUS_SEMS: dict[tuple[str, int], asyncio.Semaphore] = {}
# Endpoint-wide inter-read delay (ms): the largest delay any instance sharing a
# host:port configured, so the promised turnaround also holds when a zero-delay
# sibling completes a transaction on the shared bus.
_SHARED_BUS_DELAYS: dict[tuple[str, int], float] = {}
# Active per-instance delay contributions for each endpoint, so disconnect() can
# recompute (or drop) the endpoint policy instead of letting the max grow
# monotonically and leave a stale throttle after a sibling lowers it or leaves.
_SHARED_BUS_MEMBERS: dict[tuple[str, int], dict[int, float]] = {}
# time.monotonic() of the last transaction released on each shared endpoint. The
# bounded acquire only gives up when the bus has made no progress for
# shared_bus_acquire_timeout_s, so a long but moving queue is not mistaken for a wedge.
_SHARED_BUS_PROGRESS: dict[tuple[str, int], float] = {}


def _recompute_shared_delay(key: tuple[str, int]) -> None:
    """Recompute the endpoint delay from the still-active members, or drop the
    endpoint once the last instance has unregistered."""
    members = _SHARED_BUS_MEMBERS.get(key)
    if members:
        _SHARED_BUS_DELAYS[key] = max(members.values())
    else:
        _SHARED_BUS_DELAYS.pop(key, None)
        _SHARED_BUS_MEMBERS.pop(key, None)
        _SHARED_BUS_PROGRESS.pop(key, None)


def _cancel_requested() -> bool:
    """True when the running task has a pending cancel() that something swallowed."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _shared_bus_sem(host: str, port: int) -> asyncio.Semaphore:
    key = (host, port)
    sem = _SHARED_BUS_SEMS.get(key)
    if sem is None:
        sem = asyncio.Semaphore(1)
        _SHARED_BUS_SEMS[key] = sem
    return sem


class ModbusTcpAdapterConfig(BaseModel):
    host: str = "192.168.1.1"
    port: int = 502
    timeout: float = 3.0
    tls: bool = Field(
        default=False,
        title="TLS verwenden",
        description=(
            "Verbindet sich verschluesselt nach Modbus/TCP Security (MBAP-Framing innerhalb von TLS, Standard-Port 802). "
            "Kein Rueckfall auf unverschluesseltes Modbus TCP."
        ),
    )
    tls_verify: bool = Field(
        default=True,
        title="Serverzertifikat pruefen",
        description="Prueft Zertifikatskette, Gueltigkeit und Hostname des Servers.",
    )
    tls_ca_file: str | None = Field(
        default=None,
        title="CA-Datei (PEM)",
        description="Pfad zu einer eigenen CA. Leer = Zertifikatsspeicher des Systems.",
    )
    tls_client_cert_file: str | None = Field(
        default=None,
        title="Clientzertifikat (PEM)",
        description="Pfad zum Clientzertifikat fuer gegenseitige Authentifizierung (mTLS).",
    )
    tls_client_key_file: str | None = Field(
        default=None,
        title="Privater Schluessel (PEM)",
        description="Pfad zum privaten Schluessel des Clientzertifikats. Leer = im Zertifikat enthalten.",
    )
    tls_client_key_password: str | None = Field(
        default=None,
        title="Passwort des privaten Schluessels",
        description="Nur fuer verschluesselte Schluesseldateien.",
        json_schema_extra={"format": "password"},
    )
    serialize_reads: bool = Field(
        default=True,
        title="Reads serialisieren",
        description="Sendet Modbus-Requests nacheinander statt gleichzeitig. Empfohlen fuer einfache Geraete (Heizungsregler, Wechselrichter, Zaehler), die nur einen Request gleichzeitig verarbeiten koennen. Deaktivieren bei leistungsstarken PLCs mit Multi-Request-Unterstuetzung.",
    )
    shared_bus: bool = Field(
        default=False,
        title="Bus mit Instanzen gleicher IP:Port teilen",
        description=(
            "Serialisiert I/O ueber ALLE Instanzen, die denselben Host:Port pollen "
            "(z.B. mehrere Geraete hinter einem RS485/Modbus-TCP-Gateway). "
            "Verhindert gleichzeitige Requests konkurrierender Instanzen am selben Bus."
        ),
    )
    inter_read_delay_ms: float = Field(
        default=0.0,
        ge=0.0,
        le=5000.0,
        title="Wartefrist pro Read (ms)",
        description="Pause nach jeder Modbus-Transaktion auf dem (geteilten) Bus, bevor die naechste startet. Gibt langsamen RS485/Modbus-TCP-Gateways Umschaltzeit und entzerrt mehrere Geraete an einem Bus. 0 = deaktiviert.",
    )
    shared_bus_acquire_timeout_s: float = Field(
        default=30.0,
        ge=0.0,
        le=300.0,
        title="Shared-Bus Acquire-Timeout (s)",
        description="Nur bei shared_bus: Wird auf dem geteilten Bus so lange keine Transaktion mehr fertig (verklemmte Semaphore ueber Instanzen), wird ein wartender Read mit WARNING uebersprungen statt unbegrenzt zu blockieren; der naechste Poll holt ihn nach. Writes warten immer, bis der Bus frei ist. 0 = kein Timeout.",
    )
    startup_jitter_s: float = Field(
        default=30.0,
        ge=0.0,
        le=300.0,
        title="Startup-Jitter (s)",
        description="Maximale zufaellige Verzoegerung (Sekunden) vor dem ersten Poll jedes Bindings. Verhindert einen Request-Burst wenn alle Tasks gleichzeitig starten. 0 = deaktiviert.",
    )


def _no_key_password() -> bytes:
    """Password callback for keys without a configured password.

    OpenSSL calls it only for an encrypted key; raising names the cause instead of an
    opaque "PEM lib" error (and, unlike password=None, never prompts on the TTY).
    """
    raise ValueError("tls_client_key_file is encrypted: set tls_client_key_password")


def build_tls_context(cfg: ModbusTcpAdapterConfig) -> ssl.SSLContext:
    """SSLContext for one adapter instance.

    Verification on: chain, validity and hostname are checked against ``tls_ca_file``
    (only that CA) or the system store. Verification off: the connection stays
    encrypted, but neither certificate nor hostname is validated. A client
    certificate is loaded in both cases (mTLS). Raises OSError/ssl.SSLError/ValueError
    for unreadable or mismatched files; the messages never contain file contents.
    """
    if cfg.tls_client_key_file and not cfg.tls_client_cert_file:
        raise ValueError("tls_client_key_file requires tls_client_cert_file")
    # ssl's own errors omit the path ("[Errno 2] No such file or directory"); name it.
    files = {
        "tls_ca_file": cfg.tls_ca_file if cfg.tls_verify else None,
        "tls_client_cert_file": cfg.tls_client_cert_file,
        "tls_client_key_file": cfg.tls_client_key_file,
    }
    for field, path in files.items():
        if path and not (os.path.isfile(path) and os.access(path, os.R_OK)):
            raise FileNotFoundError(f"{field}: file not found or not readable: {path}")
    if cfg.tls_verify:
        ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=cfg.tls_ca_file or None)
        # Python 3.13+ adds VERIFY_X509_STRICT, which rejects many device and self-made
        # CA certificates (e.g. without Authority Key Identifier). Chain, validity and
        # hostname stay verified without it.
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    else:
        # No trust store needed: nothing is verified.
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        # check_hostname must be cleared before verify_mode may drop to CERT_NONE.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    if cfg.tls_client_cert_file:
        ctx.load_cert_chain(
            cfg.tls_client_cert_file,
            cfg.tls_client_key_file or None,
            # Never None: OpenSSL would then prompt for the pass phrase on the
            # controlling terminal and block the event loop.
            password=cfg.tls_client_key_password or _no_key_password,
        )
    return ctx


_MBAP_TLS_CLIENT: Any = None


def _mbap_tls_client_class() -> Any:
    """pymodbus TCP client over TLS with the regular MBAP socket framer.

    pymodbus' own AsyncModbusTlsClient is limited to FramerType.TLS, which ignores the
    MBAP length field and treats every received chunk as exactly one frame: a response
    split across TLS records (common behind stunnel or on slow links) is dropped. The
    socket framer reassembles by length. AsyncModbusTcpClient keeps preset comm_params,
    so only the transport switches to TLS.
    """
    global _MBAP_TLS_CLIENT
    if _MBAP_TLS_CLIENT is None:
        from pymodbus.client import AsyncModbusTcpClient
        from pymodbus.transport import CommParams, CommType

        class AsyncModbusMbapTlsClient(AsyncModbusTcpClient):
            def __init__(self, host: str, *, sslctx: ssl.SSLContext, port: int = 802, timeout: float = 3.0) -> None:
                self.comm_params = CommParams(
                    comm_type=CommType.TLS,
                    comm_name="comm",
                    host=host,
                    port=port,
                    sslctx=sslctx,
                    reconnect_delay=0.1,
                    reconnect_delay_max=300,
                    timeout_connect=timeout,
                )
                super().__init__(host, port=port, timeout=timeout)

        _MBAP_TLS_CLIENT = AsyncModbusMbapTlsClient
    return _MBAP_TLS_CLIENT


# Status codes precise enough to replace the generic result of a connection test.
_TLS_FAILURE_CODES = frozenset({"modbusTlsConfigError", "modbusTlsCertificateRejected", "modbusTlsHandshakeFailed"})

# Connection test: time per unit of a unit-ID scan, and the total time one test may take.
_SCAN_TIMEOUT_S = 0.5
_TEST_BUDGET_S = 30.0
# Modbus exceptions a gateway answers itself: path unavailable / target did not respond.
_GATEWAY_EXCEPTION_CODES = (0x0A, 0x0B)


class UnitProbe(NamedTuple):
    """One read-only request that shows whether a unit ID answers."""

    unit_id: int
    register_type: str = "holding"
    address: int = 0
    count: int = 1


class ConnectionCheck(NamedTuple):
    """Result of ``verify_test_connection``; ``units`` lists the unit IDs by outcome."""

    success: bool
    detail: str
    code: str
    params: dict
    units: dict[str, list[int]] | None = None


def unit_probes(bindings: Iterable[tuple[str, dict]]) -> list[UnitProbe]:
    """One probe per unit ID of the ``(direction, config)`` bindings, sorted by unit ID.

    A reading binding lends its register, which the device is known to serve. A unit that
    is only written gets the default register: the test never writes.
    """
    probes: dict[int, UnitProbe] = {}
    borrowed: set[int] = set()
    for direction, config in bindings:
        try:
            bc = ModbusBindingConfig(**config)
        except ValidationError:
            continue
        if direction in ("SOURCE", "BOTH") and bc.unit_id not in borrowed:
            borrowed.add(bc.unit_id)
            probes[bc.unit_id] = UnitProbe(bc.unit_id, bc.register_type, bc.address, register_count(bc.data_format, bc.count))
        else:
            probes.setdefault(bc.unit_id, UnitProbe(bc.unit_id))
    return [probes[unit] for unit in sorted(probes)]


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


@register
class ModbusTcpAdapter(AdapterBase):
    adapter_type = "MODBUS_TCP"
    config_schema = ModbusTcpAdapterConfig
    binding_config_schema = ModbusBindingConfig
    # Read by the connection-test endpoints (obs/api/v1/adapters.py).
    test_failure_status_codes = _TLS_FAILURE_CODES
    # Text registers (#1548): read-only, and only into a STRING object.
    validate_binding_direction = staticmethod(validate_binding_direction)
    validate_binding_data_type = staticmethod(validate_binding_data_type)

    def __init__(self, event_bus: Any, config: dict | None = None, **kwargs) -> None:
        super().__init__(event_bus, config, **kwargs)
        self._client: Any = None
        self._client_factory: Any = None
        self._poll_tasks: list[asyncio.Task] = []
        # I/O semaphore — serializes reads AND writes on the shared TCP socket.
        # None when serialize_reads=False (no-op via nullcontext).
        # Reconfigured in connect() based on serialize_reads option.
        self._io_sem: asyncio.Semaphore | None = asyncio.Semaphore(1)
        # Serializes bus transactions purely to make inter_read_delay_ms
        # meaningful when serialize_reads=False and shared_bus=False (_io_sem
        # is None). Without this, concurrent poll tasks each sleep after their
        # own transaction, but the sleeps overlap and never produce a minimum
        # interval between transactions on the bus. Only ever acquired when a
        # positive delay is configured, so the no-delay fast path is unaffected.
        self._space_lock: asyncio.Lock = asyncio.Lock()
        # host:port of the shared bus this instance joins (set in connect()),
        # or None when shared_bus is off.
        self._shared_bus_key: tuple[str, int] | None = None
        # Prevents concurrent _on_bindings_reloaded() calls from interleaving.
        # Without this, two simultaneous REST binding changes can create orphan
        # poll tasks that use the same TCP client alongside the tracked tasks.
        self._reload_lock: asyncio.Lock = asyncio.Lock()
        # Serializes reconnect attempts from concurrent poll tasks (double-checked locking).
        self._reconnect_lock: asyncio.Lock = asyncio.Lock()
        # Monotonic timestamp after which reconnect attempts are permitted again.
        # Prevents N bindings from each firing a separate connect() timeout when
        # the device is offline (e.g. 130 bindings × 3s timeout = 6+ min blocked).
        self._reconnect_ok_after: float = 0.0
        # Lifecycle guard: request serialization can be disabled, but close/connect
        # must still wait for in-flight Modbus calls before touching the socket.
        self._lifecycle_cond: asyncio.Condition = asyncio.Condition()
        self._lifecycle_busy: bool = False
        self._inflight_io: int = 0
        self._stopping: bool = False
        # Parsed adapter config — populated in connect(), used in _poll_loop.
        self._adp_cfg: ModbusTcpAdapterConfig = ModbusTcpAdapterConfig()
        # True after the first _on_bindings_reloaded() call; jitter is only applied
        # on initial start, not on subsequent binding changes (delete/recreate).
        self._initial_load_done: bool = False
        # Socket that _apply_socket_keepalive() last configured; a new one (own
        # reconnect or pymodbus' automatic one) gets the options again.
        self._keepalive_sock: Any = None
        # TLS mode: the per-instance SSLContext (reused by every reconnect) and the
        # SSL error of the most recent failed handshake, for a readable status.
        self._sslctx: ssl.SSLContext | None = None
        self._last_tls_error: ssl.SSLError | None = None
        # Reason last logged as WARNING; repeats of a persistent TLS failure log at DEBUG.
        self._logged_tls_reason: str | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        self._stopping = False
        try:
            from pymodbus.client import AsyncModbusTcpClient
        except ImportError:
            logger.error("pymodbus not installed — Modbus TCP disabled. Run: pip install pymodbus")
            await self._publish_status(False, "pymodbus not installed", code="libNotInstalled", params={"lib": "pymodbus"})
            return

        cfg = ModbusTcpAdapterConfig(**self._config)
        self._adp_cfg = cfg
        self._client_factory = _mbap_tls_client_class() if cfg.tls else AsyncModbusTcpClient
        self._sslctx = None
        if cfg.tls:
            try:
                # File reads and CA-store parsing stay off the event loop.
                self._sslctx = await asyncio.to_thread(build_tls_context, cfg)
            except (OSError, ValueError) as exc:  # ssl.SSLError is an OSError
                # Never fall back to plain Modbus TCP: stay without a client.
                self._client = None
                logger.error("Modbus TCP: TLS configuration for %s:%d is invalid: %s", cfg.host, cfg.port, exc)
                await self._publish_status(
                    False,
                    f"Invalid TLS configuration: {exc}",
                    code="modbusTlsConfigError",
                    params={"error": str(exc)},
                )
                return

        # Configure I/O serialization: Semaphore(1) = one operation at a time (safe
        # for embedded devices); None = no-op via nullcontext (for capable PLCs).
        if cfg.shared_bus:
            self._io_sem = _shared_bus_sem(cfg.host, cfg.port)
            self._shared_bus_key = (cfg.host, cfg.port)
            # Enforce one delay policy per shared endpoint: the interval must hold
            # bus-wide, so the endpoint adopts the largest delay any *active* sibling
            # configured. Register this instance's contribution and recompute, so a
            # later disconnect() drops it instead of leaving a stale throttle.
            _SHARED_BUS_MEMBERS.setdefault(self._shared_bus_key, {})[id(self)] = cfg.inter_read_delay_ms
            _recompute_shared_delay(self._shared_bus_key)
        else:
            self._io_sem = asyncio.Semaphore(1) if cfg.serialize_reads else None
            self._shared_bus_key = None
        logger.debug(
            "Modbus TCP: serialize_reads=%s startup_jitter_s=%.1f",
            cfg.serialize_reads,
            cfg.startup_jitter_s,
        )

        self._client = self._new_client()
        try:
            await self._client.connect()
            self._apply_socket_keepalive()
            if self._client.connected:
                await self._publish_status(
                    True,
                    f"{cfg.host}:{cfg.port}",
                    code="connectedTo",
                    params={"host": cfg.host, "port": cfg.port},
                )
                logger.info("Modbus TCP connected: %s:%d%s", cfg.host, cfg.port, " (TLS)" if cfg.tls else "")
            else:
                detail, code, params = self._connect_failure("connect", "Could not connect to", "couldNotConnectTo")
                await self._publish_status(False, detail, code=code, params=params)
        except Exception as exc:
            await self._publish_status(False, str(exc))
            logger.exception("Modbus TCP connect failed")

    async def _drain_poll_tasks(self) -> None:
        """Cancel poll tasks and wait for them — but bounded.

        A task may be stuck in a read that ignores cancellation (only closing the
        socket frees it). A plain ``await gather()`` then deadlocks disconnect()/reload,
        which holds ``_reload_lock`` forever and pins the adapter at enabled=False. So:
        bound the drain with ``asyncio.wait`` (NOT ``wait_for`` — that would try to
        cancel the un-cancellable gather and hang itself), and if the tasks do not
        finish, force-close the client to break the stuck read. Force-close happens
        only in that stuck case, so normal teardown (tasks cancel promptly) is unchanged.

        ``asyncio.wait`` on the tasks themselves never raises their outcome, so a
        cancelled poll task cannot leak its ``CancelledError`` into the caller. If the
        caller itself is cancelled, the poll tasks are cancelled again before the
        cancellation propagates, so no poller outlives its lifecycle call.
        """
        tasks = list(self._poll_tasks)
        if not tasks:
            return
        for t in tasks:
            t.cancel()
        try:
            _, pending = await asyncio.wait(tasks, timeout=_DRAIN_TIMEOUT_S)
            if pending:
                logger.warning(
                    "Modbus TCP: %d poll task(s) did not cancel within %.0fs — force-closing client to break a stuck read (%s:%s)",
                    len(pending),
                    _DRAIN_TIMEOUT_S,
                    self._adp_cfg.host,
                    self._adp_cfg.port,
                )
                try:
                    if self._client:
                        self._client.close()
                except Exception:
                    logger.debug("Modbus TCP: force-close during drain failed", exc_info=True)
                _, pending = await asyncio.wait(pending, timeout=_FORCE_CLOSE_GRACE_S)
                if pending:
                    logger.error(
                        "Modbus TCP: %d poll task(s) still running after force-close (%s:%s)",
                        len(pending),
                        self._adp_cfg.host,
                        self._adp_cfg.port,
                    )
        except asyncio.CancelledError:
            for t in tasks:
                t.cancel()
            raise
        finally:
            for t in tasks:
                if t.done() and not t.cancelled():
                    t.exception()  # mark retrieved, as gather(return_exceptions=True) did
            self._poll_tasks.clear()

    async def disconnect(self) -> None:
        async with self._reload_lock:
            self._stopping = True
            await self._drain_poll_tasks()
            # Reset initial-load flag so jitter applies again on next connect().
            self._initial_load_done = False
            if self._client:
                async with self._client_lifecycle():
                    self._client.close()
            # Drop this instance's shared-bus delay contribution so a lowered delay
            # or a removed sibling no longer throttles the endpoint permanently.
            if self._shared_bus_key is not None:
                members = _SHARED_BUS_MEMBERS.get(self._shared_bus_key)
                if members is not None:
                    members.pop(id(self), None)
                _recompute_shared_delay(self._shared_bus_key)
            await self._publish_status(False, "Disconnected", code="disconnected")

    # ------------------------------------------------------------------
    # Bindings
    # ------------------------------------------------------------------

    async def _on_bindings_reloaded(self) -> None:
        # Serialize concurrent reload calls so two simultaneous REST binding changes
        # cannot interleave their cancel/create sequences and produce orphan tasks.
        async with self._reload_lock:
            if self._stopping:
                return

            needs_clean_session = self._initial_load_done or bool(self._poll_tasks) or self._inflight_io > 0

            # Cancel existing pollers and wait for them to actually finish (bounded —
            # force-closes a wedged client so a stuck read cannot deadlock the reload).
            await self._drain_poll_tasks()

            # Close and reconnect only for real reloads; the initial binding load
            # follows connect() and should not create a second TCP session.
            if needs_clean_session and self._client:
                async with self._client_lifecycle():
                    try:
                        self._client.close()
                    except Exception:
                        logger.exception("Modbus TCP: closing previous client failed")
                    try:
                        self._client = self._new_client()
                        await self._client.connect()
                        self._apply_socket_keepalive()
                        if self._client.connected:
                            self._reconnect_ok_after = 0.0
                            await self._publish_status(
                                True,
                                f"{self._adp_cfg.host}:{self._adp_cfg.port}",
                                code="connectedTo",
                                params={"host": self._adp_cfg.host, "port": self._adp_cfg.port},
                            )
                            logger.info("Modbus TCP: reconnected after binding reload")
                        else:
                            detail, code, params = self._connect_failure("reconnect", "Could not reconnect to", "couldNotReconnectTo")
                            await self._publish_status(False, detail, code=code, params=params)
                            logger.warning("Modbus TCP: reconnect after reload left client disconnected")
                    except Exception as exc:
                        await self._publish_status(False, str(exc))
                        logger.exception("Modbus TCP: reconnect after reload failed")

            # Jitter is only useful on the very first load (spreading out the initial
            # burst after an adapter restart). Subsequent reloads triggered by binding
            # changes affect only a few tasks and should not add unnecessary delay.
            apply_jitter = not self._initial_load_done
            self._initial_load_done = True

            # Start a poller task per SOURCE/BOTH binding
            source_bindings = [b for b in self._bindings if b.direction in ("SOURCE", "BOTH")]
            for binding in source_bindings:
                if self._stopping:
                    break
                t = asyncio.create_task(
                    self._poll_loop(binding, apply_jitter=apply_jitter),
                    name=f"modbus-tcp-poll-{binding.id}",
                )
                self._poll_tasks.append(t)

            logger.debug("Modbus TCP: %d poll tasks started", len(self._poll_tasks))

    # ------------------------------------------------------------------
    # Polling
    # ------------------------------------------------------------------

    async def _poll_loop(self, binding: Any, *, apply_jitter: bool = True) -> None:
        try:
            bc = ModbusBindingConfig(**binding.config)
        except (ValidationError, TypeError):
            logger.warning("Invalid Modbus TCP binding config %s — skipped", binding.id)
            return
        # The polled endpoint is the concrete source of every value of this loop (#1472).
        origin = EventOrigin(kind=ORIGIN_MODBUS_UNIT, address=endpoint_address(f"{self._adp_cfg.host}:{self._adp_cfg.port}", bc.unit_id))

        # Stagger the initial poll with a random delay (startup_jitter_s adapter option).
        # Only applied on the first load after connect(), not on binding changes.
        if apply_jitter:
            _jitter_max = self._adp_cfg.startup_jitter_s
            if _jitter_max > 0:
                await asyncio.sleep(random.uniform(0, _jitter_max))

        while True:
            # Auto-reconnect if the client became disconnected.
            # _reconnect_lock serializes attempts; _reconnect_ok_after provides a
            # shared backoff so N bindings do not each fire a separate connect()
            # timeout when the device is offline (avoids N × timeout seconds blocked).
            if self._client and not self._client.connected:
                reconnect_failed = False
                async with self._reconnect_lock:
                    if self._client and not self._client.connected:
                        if time.monotonic() < self._reconnect_ok_after:
                            # Backoff active — skip this attempt, publish bad quality.
                            await self._publish_disconnected_if_needed("Modbus TCP reconnect backoff active", code="modbusReconnectBackoff")
                            reconnect_failed = True
                        else:
                            try:
                                async with self._client_lifecycle():
                                    await self._client.connect()
                                    self._apply_socket_keepalive()
                                if self._client.connected:
                                    self._reconnect_ok_after = 0.0  # clear backoff on success
                                    host = self._adp_cfg.host
                                    port = self._adp_cfg.port
                                    await self._publish_status(True, f"{host}:{port}", code="connectedTo", params={"host": host, "port": port})
                                    logger.info(
                                        "Modbus TCP: reconnected in poll loop (binding %s)",
                                        binding.id,
                                    )
                                else:
                                    # connect() returned without error but socket still down.
                                    self._reconnect_ok_after = time.monotonic() + self._reconnect_backoff_delay(
                                        bc.poll_interval,
                                    )
                                    detail, code, params = self._connect_failure("reconnect", "Could not reconnect to", "couldNotReconnectTo")
                                    await self._publish_reconnect_failure(detail, code, params)
                                    logger.warning(
                                        "Modbus TCP: connect() succeeded but client still disconnected (binding %s)",
                                        binding.id,
                                    )
                                    reconnect_failed = True
                            except Exception as exc:
                                self._reconnect_ok_after = time.monotonic() + self._reconnect_backoff_delay(
                                    bc.poll_interval,
                                )
                                await self._publish_disconnected_if_needed(str(exc))
                                logger.exception("Modbus TCP: reconnect failed (binding %s)", binding.id)
                                reconnect_failed = True

                if reconnect_failed:
                    await self._bus.publish(
                        DataValueEvent(
                            datapoint_id=binding.datapoint_id,
                            value=None,
                            quality="bad",
                            source_adapter=self.adapter_type,
                            binding_id=binding.id,
                            origin=origin,
                        ),
                    )
                    await asyncio.sleep(bc.poll_interval)
                    continue

            # Read → transform → publish
            try:
                value = await self._read_register(bc)
                quality = "good" if value is not None else "bad"
                if quality == "good":
                    if binding.value_formula:
                        from obs.core.formula import apply_formula

                        value = apply_formula(binding.value_formula, value)
                    if binding.value_map:
                        from obs.core.transformation import apply_value_map

                        value = apply_value_map(value, binding.value_map)
                await self._bus.publish(
                    DataValueEvent(
                        datapoint_id=binding.datapoint_id,
                        value=value,
                        quality=quality,
                        source_adapter=self.adapter_type,
                        binding_id=binding.id,
                        origin=origin,
                    ),
                )
            except asyncio.CancelledError:
                return
            except Exception:
                # Defence in depth: with pymodbus < 3.16 a CancelledError raised
                # while awaiting a response surfaced here as
                # ModbusIOException("Request cancelled outside library"). main now
                # pins pymodbus >= 3.16.1, which propagates CancelledError cleanly,
                # so this no longer fires for that case. The task may still be
                # marked as cancelling, so honour the cancel instead of polling on.
                if _cancel_requested():
                    return
                logger.exception("Modbus TCP poll error (binding %s)", binding.id)
                await self._bus.publish(
                    DataValueEvent(
                        datapoint_id=binding.datapoint_id,
                        value=None,
                        quality="bad",
                        source_adapter=self.adapter_type,
                        binding_id=binding.id,
                        origin=origin,
                    ),
                )
            await asyncio.sleep(bc.poll_interval)

    # ------------------------------------------------------------------
    # Read / Write
    # ------------------------------------------------------------------

    async def read(self, binding: Any) -> Any:
        try:
            bc = ModbusBindingConfig(**binding.config)
            return await self._read_register(bc)
        except Exception:
            logger.exception("Modbus TCP read failed for binding %s", binding.id)
            return None

    async def write(self, binding: Any, value: Any) -> None:
        if not self._client or not self._client.connected:
            logger.warning("Modbus TCP write skipped — not connected")
            return
        try:
            bc = ModbusBindingConfig(**binding.config)
            await self._write_register(bc, value)
        except Exception:
            logger.exception("Modbus TCP write failed for binding %s", binding.id)

    async def verify_test_connection(
        self,
        *,
        bindings: Iterable[tuple[str, dict]] = (),
        unit_id: int | None = None,
        unit_scan: tuple[int, int] | None = None,
    ) -> ConnectionCheck | None:
        """Connection test only: confirm with reads that the server really answers Modbus.

        With TLS 1.3 the client completes its handshake before the server checks the
        client certificate, so a missing or rejected certificate only shows as a
        closed session afterwards — ``connected`` alone would report success.

        Asks the units of ``unit_scan`` (first, last), else ``unit_id``, else those of
        ``bindings``, else unit 1. Any answer confirms the communication, a Modbus
        exception included; a gateway reporting an unreachable device does not count as
        that unit. Returns ``None`` when nothing needs checking: plain Modbus TCP keeps
        the plain connect check unless a unit is asked for explicitly.
        """
        timeout = self._adp_cfg.timeout
        known = unit_probes(bindings)
        if unit_scan is not None:
            probes = [UnitProbe(unit) for unit in range(unit_scan[0], unit_scan[1] + 1)]
            timeout = min(timeout, _SCAN_TIMEOUT_S)
        elif unit_id is not None:
            probes = [probe for probe in known if probe.unit_id == unit_id] or [UnitProbe(unit_id)]
        elif self._sslctx is None:
            return None
        else:
            probes = known or [UnitProbe(1)]

        host, port = self._adp_cfg.host, self._adp_cfg.port
        units: dict[str, list[int]] = {"answered": [], "gateway": [], "silent": [], "untested": []}
        deadline = time.monotonic() + _TEST_BUDGET_S
        for index, probe in enumerate(probes):
            if time.monotonic() >= deadline:
                units["untested"] = [p.unit_id for p in probes[index:]]
                break
            try:
                outcome = await self._probe_unit(probe, timeout)
            except ConnectionError as exc:
                if units["answered"] or units["gateway"]:
                    units["untested"] = [p.unit_id for p in probes[index:]]
                    break
                logger.warning("Modbus TCP: %s:%s closed the connection during the connection test: %s", host, port, exc)
                return ConnectionCheck(
                    False,
                    f"Connected to {host}:{port}, but no Modbus response: {exc}",
                    "modbusConnectionClosed" if self._sslctx is None else "modbusTlsNoResponse",
                    {"host": host, "port": port, "reason": str(exc)},
                )
            units[outcome].append(probe.unit_id)

        params = {"host": host, "port": port}
        if unit_scan is not None:
            return ConnectionCheck(True, "Unit ID scan finished", "modbusUnitScanDone", params, units)
        if units["answered"]:
            return ConnectionCheck(True, f"{host}:{port} answers Modbus requests", "connectOk", {"type": self.adapter_type}, units)
        if units["gateway"]:
            return ConnectionCheck(True, f"Gateway {host}:{port} answers, but no device behind it", "modbusGatewayOnly", params, units)
        return ConnectionCheck(False, f"Connected to {host}:{port}, but no unit ID answered", "modbusUnitsSilent", params, units)

    async def _probe_unit(self, probe: UnitProbe, timeout: float) -> str:
        """Send one read; "answered", "gateway" (device behind it unreachable) or "silent".

        Raises ConnectionError as soon as the server closes the session: pymodbus
        reconnects on its own and would retry until every timeout ran out. Waiting here
        for ``timeout`` also ends the request before pymodbus repeats it.
        """
        async with self._modbus_io_context() as client:
            if client is None:
                raise ConnectionError("connection closed or shared bus blocked")
            read = {
                "holding": client.read_holding_registers,
                "input": client.read_input_registers,
                "coil": client.read_coils,
                "discrete_input": client.read_discrete_inputs,
            }[probe.register_type]
            ctx = client.ctx
            original = ctx.callback_disconnected
            lost = asyncio.Event()

            def _disconnected(exc: Exception | None) -> None:
                lost.set()
                original(exc)

            ctx.callback_disconnected = _disconnected
            request = asyncio.ensure_future(self._modbus_call(read, probe.address, probe.count, unit_id=probe.unit_id))
            watcher = asyncio.ensure_future(lost.wait())
            try:
                done, _ = await asyncio.wait({request, watcher}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            finally:
                ctx.callback_disconnected = original
                request.cancel()
                watcher.cancel()
                response, _ = await asyncio.gather(request, watcher, return_exceptions=True)
            if request in done and not isinstance(response, Exception):
                return "gateway" if response.isError() and response.exception_code in _GATEWAY_EXCEPTION_CODES else "answered"
            if lost.is_set():
                raise ConnectionError("server closed the connection")
            return "silent"

    # ------------------------------------------------------------------
    # Low-level Modbus operations
    # ------------------------------------------------------------------

    def _apply_socket_keepalive(self) -> None:
        """Force fast dead-peer detection on the freshly connected TCP socket.

        Modbus gateways behind an RS485 bridge can go half-open: a request stays
        stuck unacknowledged in the socket Send-Q while TCP still reports
        ESTABLISHED, so the read await hangs for minutes (default TCP retransmit)
        and pymodbus' own timeout never fires (it waits for a response that never
        comes). SO_KEEPALIVE + TCP_USER_TIMEOUT make the kernel drop such a socket
        within ~15 s, turning the silent hang into a normal socket error that the
        existing reconnect handling recovers from. Best-effort: never raises.

        Idempotent per socket: pymodbus reconnects on its own after the peer closes
        the connection, so this also runs before every Modbus call and configures a
        socket the first time it shows up there.
        """
        # pymodbus 3.x keeps the asyncio transport on the client's TransactionManager.
        transport = getattr(getattr(self._client, "ctx", None), "transport", None)
        try:
            sock = transport.get_extra_info("socket") if transport is not None else None
        except Exception:
            logger.debug("Modbus TCP: socket lookup for keepalive failed", exc_info=True)
            sock = None
        if sock is None:
            logger.debug("Modbus TCP: no socket to set keepalive on (%s:%s)", self._adp_cfg.host, self._adp_cfg.port)
            return
        if sock is self._keepalive_sock:
            return
        self._keepalive_sock = sock
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            applied = ["SO_KEEPALIVE"]
            for name, val in _TCP_KEEPALIVE_OPTS:
                opt = getattr(socket, name, None)
                if opt is not None:
                    sock.setsockopt(socket.IPPROTO_TCP, opt, val)
                    applied.append(f"{name}={val}")
            logger.info("Modbus TCP keepalive set on %s:%s (%s)", self._adp_cfg.host, self._adp_cfg.port, ",".join(applied))
        except Exception:
            logger.debug("Modbus TCP: keepalive setsockopt failed (%s:%s)", self._adp_cfg.host, self._adp_cfg.port, exc_info=True)

    def _new_client(self) -> Any:
        if self._client_factory is None:
            from pymodbus.client import AsyncModbusTcpClient

            self._client_factory = AsyncModbusTcpClient
        kwargs: dict[str, Any] = {
            "host": self._adp_cfg.host,
            "port": self._adp_cfg.port,
            "timeout": self._adp_cfg.timeout,
        }
        if self._sslctx is None:
            return self._client_factory(**kwargs)
        # MBAP framing inside TLS (Modbus/TCP Security), see _mbap_tls_client_class().
        client = self._client_factory(**kwargs, sslctx=self._sslctx)
        self._record_tls_errors(client)
        return client

    def _record_tls_errors(self, client: Any) -> None:
        """Remember why a TLS handshake failed.

        pymodbus swallows every OSError of a connect attempt (ssl.SSLError included)
        and only returns False. Wrapping the transport's connection factory — which
        also serves pymodbus' own automatic reconnects — keeps the SSL error so the
        adapter status can say *why* (unknown CA, expired, wrong hostname, ...).
        """
        ctx = getattr(client, "ctx", None)
        create = getattr(ctx, "call_create", None)
        if create is None:
            return

        async def _create_recording_tls_errors():
            self._last_tls_error = None
            try:
                result = await create()
            except ssl.SSLError as exc:
                self._last_tls_error = exc
                raise
            self._logged_tls_reason = None  # a later failure is news again
            return result

        ctx.call_create = _create_recording_tls_errors

    def _connect_failure(self, action: str, fallback_detail: str, fallback_code: str) -> tuple[str, str, dict]:
        """(detail, code, params) for a failed connect; TLS errors get their own reason."""
        host, port = self._adp_cfg.host, self._adp_cfg.port
        exc = self._last_tls_error
        if exc is None:
            self._logged_tls_reason = None  # a TLS failure after this outage is news again
            return f"{fallback_detail} {host}:{port}", fallback_code, {"host": host, "port": port}
        if isinstance(exc, ssl.SSLCertVerificationError):
            reason = getattr(exc, "verify_message", None) or str(exc)
            detail, code = f"TLS certificate of {host}:{port} rejected: {reason}", "modbusTlsCertificateRejected"
        else:
            reason = getattr(exc, "reason", None) or str(exc)
            detail, code = f"TLS handshake with {host}:{port} failed: {reason}", "modbusTlsHandshakeFailed"
        # Poll loops retry every backoff cycle; a persistent failure warns once per reason.
        level = logging.DEBUG if reason == self._logged_tls_reason else logging.WARNING
        self._logged_tls_reason = reason
        logger.log(level, "Modbus TCP: TLS %s to %s:%s failed: %s", action, host, port, reason)
        return detail, code, {"host": host, "port": port, "reason": reason}

    @contextlib.asynccontextmanager
    async def _client_lifecycle(self):
        """Exclusive client lifecycle section; waits for in-flight I/O to drain."""
        async with self._lifecycle_cond:
            while self._lifecycle_busy:
                await self._lifecycle_cond.wait()
            self._lifecycle_busy = True

        try:
            async with self._lifecycle_cond:
                while self._inflight_io:
                    await self._lifecycle_cond.wait()
            yield
        finally:
            async with self._lifecycle_cond:
                self._lifecycle_busy = False
                self._lifecycle_cond.notify_all()

    @contextlib.asynccontextmanager
    async def _inflight_modbus_call(self):
        """Register one Modbus call so lifecycle close/connect can wait for it."""
        async with self._lifecycle_cond:
            while self._lifecycle_busy:
                await self._lifecycle_cond.wait()
            self._inflight_io += 1
        try:
            yield
        finally:
            async with self._lifecycle_cond:
                self._inflight_io -= 1
                if self._inflight_io == 0:
                    self._lifecycle_cond.notify_all()

    @contextlib.asynccontextmanager
    async def _modbus_io_context(self, *, bounded: bool = True):
        """Serialize one Modbus transaction and track it for the client lifecycle.

        ``bounded`` only affects a shared bus: reads (the default) give up once no
        transaction has completed on the endpoint for ``shared_bus_acquire_timeout_s``
        and yield ``None`` because the next poll cycle retries them anyway. A queue
        that keeps moving (e.g. many readers each spacing the bus with
        ``inter_read_delay_ms``) never trips it. Writes pass ``bounded=False`` and
        keep waiting for the bus, so a value is never dropped just because a
        sibling is busy.
        """
        if self._io_sem is None:
            # Only serialize via _space_lock when a delay is actually configured —
            # otherwise concurrent poll tasks keep their full existing concurrency.
            spacer = self._space_lock if self._adp_cfg.inter_read_delay_ms > 0 else contextlib.nullcontext()
            async with spacer, self._inflight_modbus_call():
                client = self._client if self._client_ready() else None
                try:
                    yield client
                finally:
                    await self._space_out_bus(client)
            return

        # Shared bus: bound the acquire for reads so a wedged cross-instance semaphore
        # surfaces as a logged, skipped poll instead of an unbounded silent hang. The
        # per-instance serialize lock (not shared) keeps its plain blocking acquire.
        _sbt = self._adp_cfg.shared_bus_acquire_timeout_s
        if bounded and self._shared_bus_key is not None and _sbt > 0:
            if not await self._acquire_shared_bus(_sbt):
                logger.warning(
                    "Modbus shared bus %s: no transaction completed for %gs (possible cross-instance wedge) — skipping this read",
                    self._shared_bus_key,
                    _sbt,
                )
                yield None
                return
            try:
                async with self._inflight_modbus_call():
                    client = self._client if self._client_ready() else None
                    try:
                        yield client
                    finally:
                        await self._space_out_bus(client)
            finally:
                self._io_sem.release()
                _SHARED_BUS_PROGRESS[self._shared_bus_key] = time.monotonic()
            return

        try:
            async with self._io_sem, self._inflight_modbus_call():
                client = self._client if self._client_ready() else None
                try:
                    yield client
                finally:
                    await self._space_out_bus(client)
        finally:
            if self._shared_bus_key is not None:
                _SHARED_BUS_PROGRESS[self._shared_bus_key] = time.monotonic()

    async def _acquire_shared_bus(self, timeout_s: float) -> bool:
        """Acquire the shared-bus semaphore unless the bus is wedged.

        Waits as long as transactions keep completing on the endpoint; returns
        False only once nothing has completed for ``timeout_s`` since this read
        started waiting (or since the last completion, whichever is later).

        A single ``acquire()`` stays queued for the whole wait, so the read keeps
        its place in the semaphore's FIFO. Re-issuing the acquire after each
        check would put the read back at the tail every time, and behind pollers
        that keep rejoining it would starve without ever reporting anything.
        """
        started = time.monotonic()
        acquire = asyncio.ensure_future(self._io_sem.acquire())
        try:
            while True:
                last = max(_SHARED_BUS_PROGRESS.get(self._shared_bus_key, started), started)
                remaining = timeout_s - (time.monotonic() - last)
                if remaining <= 0:
                    break
                done, _ = await asyncio.wait({acquire}, timeout=remaining)
                if done:
                    return True
        except BaseException:
            # Caller cancelled: give the permit back if it was granted meanwhile.
            await self._abandon_acquire(acquire)
            raise
        # Wedged: leave the queue. If the permit arrived in the same instant,
        # use it rather than skipping a read the bus could serve.
        return not await self._abandon_acquire(acquire, keep_if_granted=True)

    async def _abandon_acquire(self, acquire: asyncio.Future, *, keep_if_granted: bool = False) -> bool:
        """Cancel a pending shared-bus ``acquire()``. Returns True when the waiter
        left the queue without a permit. A permit granted in the meantime is kept
        (``keep_if_granted``) or released, so it can never leak.

        The ``CancelledError`` from awaiting the cancelled ``acquire`` cannot be
        told apart from a cancellation of the calling poll task (disconnect /
        reload). So it is only swallowed when this task has no pending cancel;
        otherwise any granted permit is released and the cancellation propagates.
        """
        acquire.cancel()
        try:
            await acquire
        except asyncio.CancelledError:
            pass
        granted = acquire.done() and not acquire.cancelled()
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            if granted:
                self._io_sem.release()
            raise asyncio.CancelledError
        if not granted:
            return True
        if not keep_if_granted:
            self._io_sem.release()
        return False

    async def _space_out_bus(self, client) -> None:
        """Pause after a Modbus transaction so a slow shared RS485 gateway can
        settle before the next one.

        Runs whether the transaction succeeded or raised (timeout/socket error),
        is skipped when no transaction was performed (no ready client), and
        applies regardless of whether an I/O semaphore is in use. Skipped while
        the poller task is being cancelled (disconnect / binding reload) so
        lifecycle operations are not stalled by the turnaround sleep.
        """
        if client is None:
            return
        # A cancellation (disconnect / reload) must not wait out the delay.
        task = asyncio.current_task()
        if task is not None and getattr(task, "cancelling", lambda: 0)():
            return
        _delay = self._effective_delay()
        if _delay > 0:
            await asyncio.sleep(_delay / 1000.0)

    def _effective_delay(self) -> float:
        """Inter-read delay to enforce (ms). For a shared endpoint this is the
        largest delay configured by any sibling instance, so the minimum interval
        holds bus-wide even right after a zero-delay sibling released the shared
        semaphore."""
        if self._shared_bus_key is not None:
            return _SHARED_BUS_DELAYS.get(self._shared_bus_key, self._adp_cfg.inter_read_delay_ms)
        return self._adp_cfg.inter_read_delay_ms

    def _client_ready(self) -> bool:
        if self._stopping or not self._client or not self._client.connected:
            return False
        # Covers sockets pymodbus opened by its own auto-reconnect, which bypass
        # every connect() call site; a no-op once the current socket is configured.
        self._apply_socket_keepalive()
        return True

    def _reconnect_backoff_delay(self, current_poll_interval: float) -> float:
        intervals = [current_poll_interval]
        for binding in self._bindings:
            if binding.direction not in ("SOURCE", "BOTH"):
                continue
            try:
                intervals.append(ModbusBindingConfig(**binding.config).poll_interval)
            except (ValidationError, TypeError):
                continue
        return max(0.0, min(intervals))

    async def _publish_disconnected_if_needed(self, detail: str, *, code: str | None = None, params: dict | None = None) -> None:
        if self.connected:
            await self._publish_status(False, detail, code=code, params=params)

    async def _publish_reconnect_failure(self, detail: str, code: str, params: dict) -> None:
        """Like _publish_disconnected_if_needed, but a changed TLS cause is always shown.

        The adapter is usually already disconnected when a reconnect fails, so the
        generic path would keep an older message: "device offline" although the device
        is now back with an expired certificate, or a stale certificate error although
        the device is now simply unreachable.
        """
        tls_involved = code in _TLS_FAILURE_CODES or self.last_detail_code in _TLS_FAILURE_CODES
        if tls_involved and (code, params) != (self.last_detail_code, self.last_detail_params):
            await self._publish_status(False, detail, code=code, params=params)
            return
        await self._publish_disconnected_if_needed(detail, code=code, params=params)

    async def _modbus_call(self, fn, *pos_args, unit_id: int, **extra_kwargs) -> Any:
        """Version-safe pymodbus call across 2.x / 3.x / 3.12+.

        Tries every combination of slave kwarg name and whether positional args
        need to become keyword args (pymodbus 3.12+ made count keyword-only).
        """
        slave_variants = [
            {"device_id": unit_id},
            {"slave": unit_id},
            {"unit": unit_id},
            {},
        ]

        # First: try all args positional (works for 2.x and 3.0-3.11)
        for sk in slave_variants:
            try:
                return await fn(*pos_args, **sk, **extra_kwargs)
            except TypeError:
                continue

        # Second: try last positional arg as keyword (pymodbus 3.12+ keyword-only params)
        if len(pos_args) >= 2:
            param_names = ["address", "count"]
            kw_fallback = dict(zip(param_names, pos_args))
            for sk in slave_variants:
                try:
                    return await fn(**kw_fallback, **sk, **extra_kwargs)
                except TypeError:
                    continue

        raise RuntimeError(f"pymodbus: cannot call {fn.__name__} with any known API variant")

    async def _read_register(self, bc: ModbusBindingConfig) -> Any:
        if not self._client or not self._client.connected:
            return None

        count = register_count(bc.data_format, bc.count)

        # Use _io_sem to serialize I/O when requested; lifecycle tracking remains
        # active even when serialize_reads=False.
        async with self._modbus_io_context() as client:
            if client is None:
                return None

            if bc.register_type == "holding":
                r = await self._modbus_call(
                    client.read_holding_registers,
                    bc.address,
                    count,
                    unit_id=bc.unit_id,
                )
            elif bc.register_type == "input":
                r = await self._modbus_call(client.read_input_registers, bc.address, count, unit_id=bc.unit_id)
            elif bc.register_type == "coil":
                r = await self._modbus_call(client.read_coils, bc.address, count, unit_id=bc.unit_id)
            elif bc.register_type == "discrete_input":
                r = await self._modbus_call(client.read_discrete_inputs, bc.address, count, unit_id=bc.unit_id)
            else:
                return None

            if r.isError():
                return None

            if bc.register_type in ("coil", "discrete_input"):
                return bool(r.bits[0])

            return decode_registers(r.registers, bc.data_format, bc.byte_order, bc.word_order, bc.scale_factor, count=bc.count)

    async def _write_register(self, bc: ModbusBindingConfig, value: Any) -> None:
        # Use the same _io_sem as reads — a concurrent write and read on the same
        # TCP socket reproduce exactly the stream-corruption race the PR fixes.
        # Unbounded: a write must wait for a busy shared bus, never be dropped.
        async with self._modbus_io_context(bounded=False) as client:
            if client is None:
                return

            if bc.register_type == "coil":
                await self._modbus_call(client.write_coil, bc.address, bool(value), unit_id=bc.unit_id)
            elif bc.register_type == "holding":
                registers = encode_value(value, bc.data_format, bc.byte_order, bc.word_order, bc.scale_factor)
                if len(registers) == 1:
                    await self._modbus_call(
                        client.write_register,
                        bc.address,
                        registers[0],
                        unit_id=bc.unit_id,
                    )
                else:
                    await self._modbus_call(
                        client.write_registers,
                        bc.address,
                        registers,
                        unit_id=bc.unit_id,
                    )

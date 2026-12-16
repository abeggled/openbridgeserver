"""Write Router — Phase 4 / Phase 5 (Multi-Instance)

Two write paths:

1. MQTT dp/{uuid}/set  →  handle(dp_id, raw_payload)
   External write command: deserialize payload, write to all DEST/BOTH bindings.
   A bindingless DataPoint is rejected unless it opted in via
   DataPoint.external_write_enabled (see handle()'s docstring) — unrelated to the
   control_class/central_plant gate on the authenticated REST value-write path in
   obs/api/v1/datapoints.py, which governs a different write entry point.

2. DataValueEvent  →  handle_value_event(event)
   Internal propagation: a SOURCE/BOTH binding received a value → write it to all
   DEST/BOTH bindings of the same DataPoint (excluding the originating binding to
   prevent loopback). This implements cross-protocol bridging, e.g.:
     KNX GA 27/6/6 (SOURCE) → DataPoint → KNX GA 6/7/15 (DEST)

Phase 5: Adapter-Lookup erfolgt per adapter_instance_id (UUID), nicht mehr per Typ-String.
Fallback auf Typ-String für Bindings ohne instance_id (Rückwärtskompatibilität).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from typing import Any

from obs.core.system_datapoints import SYSTEM_DATAPOINTS, SYSTEM_SOURCE_ADAPTER, is_system_datapoint

_MAX_CACHED_VALUE_CHARS = 8192
_CACHE_TAG_STR_DIGEST = "__str_digest__"
_CACHE_TAG_REPR_DIGEST = "__repr_digest__"

logger = logging.getLogger(__name__)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _to_cached_value(value: Any) -> Any:
    if isinstance(value, str):
        if len(value) <= _MAX_CACHED_VALUE_CHARS:
            return value
        return (_CACHE_TAG_STR_DIGEST, len(value), _sha256(value))

    rendered = repr(value)
    if len(rendered) > _MAX_CACHED_VALUE_CHARS:
        # Keep only a compact fingerprint for large objects to bound cache memory.
        return (_CACHE_TAG_REPR_DIGEST, len(rendered), _sha256(rendered))
    return value


def _cached_value_equals(current_value: Any, cached_value: Any) -> bool:
    if isinstance(cached_value, tuple) and len(cached_value) == 3 and cached_value[0] in {_CACHE_TAG_STR_DIGEST, _CACHE_TAG_REPR_DIGEST}:
        tag, expected_len, expected_hash = cached_value
        if tag == _CACHE_TAG_STR_DIGEST:
            if not isinstance(current_value, str):
                return False
            return len(current_value) == expected_len and _sha256(current_value) == expected_hash

        current_repr = repr(current_value)
        return len(current_repr) == expected_len and _sha256(current_repr) == expected_hash

    return current_value == cached_value


def _unwrap_mqtt_set_payload(raw_payload: str) -> tuple[Any, bool]:
    try:
        payload = json.loads(raw_payload)
    except (json.JSONDecodeError, TypeError):
        return raw_payload, False

    if isinstance(payload, dict) and "v" in payload:
        return payload["v"], True
    return payload, True


def _coerce_mqtt_boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        if value in {0, 1}:
            return bool(value)
        raise ValueError(f"Invalid boolean numeric value: {value!r}")
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    raise ValueError(f"Invalid boolean value: {value!r}")


def _coerce_mqtt_integer(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float) and not isinstance(value, bool) and value == int(value):
        return int(value)
    raise ValueError(f"Invalid integer value: {value!r}")


def _coerce_mqtt_float(value: Any) -> float:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    raise ValueError(f"Invalid float value: {value!r}")


def _deserialize_typed_mqtt_set_value(dt: Any, raw_payload: str, payload_value: Any, payload_was_json: bool) -> Any:
    if dt.name == "BOOLEAN":
        value = payload_value if payload_was_json else raw_payload
        return _coerce_mqtt_boolean(value)
    if dt.name == "INTEGER":
        value = payload_value if payload_was_json else json.loads(raw_payload)
        return _coerce_mqtt_integer(value)
    if dt.name == "FLOAT":
        value = payload_value if payload_was_json else json.loads(raw_payload)
        return _coerce_mqtt_float(value)
    if dt.name == "STRING" and not payload_was_json:
        return raw_payload
    if dt.name in {"DATE", "TIME", "DATETIME"} and not payload_was_json:
        return dt.mqtt_deserializer(json.dumps(raw_payload))
    return dt.mqtt_deserializer(json.dumps(payload_value) if payload_was_json else raw_payload)


def _row_is_enabled(row: Any) -> bool:
    return _row_value(row, "enabled") in {1, "1"}


class WriteRouter:
    def __init__(self, db: Any, registry: Any, event_bus: Any | None = None) -> None:
        from obs.core.registry import DataPointRegistry
        from obs.db.database import Database

        self._db: Database = db
        self._registry: DataPointRegistry = registry
        self._bus = event_bus
        # binding_id → timestamp of last successful send (monotonic seconds)
        self._last_sent: dict[uuid.UUID, float] = {}
        # binding_id → last successfully sent value (for on-change / delta checks)
        self._last_value: dict[uuid.UUID, Any] = {}
        from obs.adapters.base import ConfirmationOrderTracker

        self._confirmation_order_tracker = ConfirmationOrderTracker()
        # Registered adapter instances last seen connected (#1370): only a
        # transition to connected re-sends the system values, since an adapter
        # may re-announce a connection it never lost (e.g. a KNX tunnel warning).
        self._connected_instances: set[str] = set()

    # ------------------------------------------------------------------
    # Path 1 — inbound MQTT dp/{uuid}/set
    # ------------------------------------------------------------------

    async def handle(self, dp_id: uuid.UUID, raw_payload: str) -> None:
        """Deserialize an inbound MQTT set payload.

        External MQTT commands may only target explicit writable adapter
        bindings. A bindingless datapoint is OBS-internal state and its set
        payload is only converted into a trusted DataValueEvent from this path
        when the DataPoint has explicitly opted in via `external_write_enabled`
        (see issue #1169) — otherwise it is ignored, same as before that opt-in
        existed.
        """
        from obs.models.types import DataTypeRegistry

        logger.debug("WriteRouter.handle: dp_id=%s payload=%r", dp_id, raw_payload)
        dp = self._registry.get(dp_id)
        if dp is None:
            logger.warning("Write request for unknown DataPoint %s — ignored", dp_id)
            return
        if is_system_datapoint(dp_id):
            # Not even forwarded to a DEST binding: the value would not come from OBS (#1370).
            logger.warning("Write request for read-only system DataPoint %s — ignored", dp_id)
            return

        rows = await self._db.fetchall(
            """SELECT direction, enabled, adapter_type FROM adapter_bindings
               WHERE datapoint_id=?""",
            (str(dp_id),),
        )
        active_rows = [row for row in rows if _row_is_enabled(row)]
        write_semantic_rows = [row for row in active_rows if _row_value(row, "adapter_type") != "MESSAGE"]
        has_write_semantic_bindings = bool(write_semantic_rows)
        has_writable_bindings = any(_row_value(row, "direction") in {"DEST", "BOTH"} for row in write_semantic_rows)
        if has_write_semantic_bindings and not has_writable_bindings:
            logger.warning("Write request for non-writable DataPoint %s — ignored", dp_id)
            return

        dt = DataTypeRegistry.get(dp.data_type)
        payload_value, payload_was_json = _unwrap_mqtt_set_payload(raw_payload)
        if dt.name == "UNKNOWN":
            value = payload_value if payload_was_json else raw_payload
        else:
            try:
                value = _deserialize_typed_mqtt_set_value(dt, raw_payload, payload_value, payload_was_json)
            except (json.JSONDecodeError, ValueError, TypeError):
                logger.warning(
                    "WriteRouter: invalid MQTT set payload for dp=%s data_type=%s payload=%r",
                    dp_id,
                    dp.data_type,
                    raw_payload,
                )
                return
        logger.debug("WriteRouter: dp=%s value=%r (type=%s)", dp.name, value, dp.data_type)

        if has_writable_bindings:
            await self._write_to_dest_bindings(
                dp_id,
                value,
                skip_binding_id=None,
                suppress_confirmation_actions=False,
            )
            return

        if getattr(dp, "external_write_enabled", False):
            from obs.core.event_bus import DataValueEvent

            await self._bus.publish(DataValueEvent(datapoint_id=dp_id, value=value, quality="good", source_adapter="mqtt_set"))
            return

        logger.warning("Write request for bindingless internal DataPoint %s — ignored", dp_id)

    # ------------------------------------------------------------------
    # Path 2 — internal DataValueEvent propagation
    # ------------------------------------------------------------------

    async def handle_value_event(self, event: Any) -> None:
        """Propagate a DataValueEvent to all DEST/BOTH bindings of the same DataPoint.

        Called by the EventBus whenever a SOURCE/BOTH binding delivers a new value.
        The originating binding (event.binding_id) is skipped to avoid loopback.
        """
        logger.debug(
            "WriteRouter.handle_value_event: dp=%s value=%r source_binding=%s",
            event.datapoint_id,
            event.value,
            event.binding_id,
        )

        if event.quality != "good" or event.value is None:
            # A system DataPoint without a result yet (#1370) is expected, not a fault.
            logger.log(
                logging.DEBUG if getattr(event, "source_adapter", None) == SYSTEM_SOURCE_ADAPTER else logging.WARNING,
                "WriteRouter: skip DataValueEvent propagation for dp=%s due to quality=%s value=%r",
                event.datapoint_id,
                event.quality,
                event.value,
            )
            return

        dp = self._registry.get(event.datapoint_id)
        if dp is None:
            logger.warning("DataValueEvent for unknown DataPoint %s — ignored", event.datapoint_id)
            return

        from obs.models.types import DataTypeRegistry

        dt = DataTypeRegistry.get(dp.data_type)
        value = event.value
        if dt.name != "UNKNOWN" and not isinstance(value, dt.python_type):
            allow_float_numeric = dt.name == "FLOAT" and isinstance(value, int | float) and not isinstance(value, bool)
            if not allow_float_numeric:
                logger.warning(
                    "WriteRouter: skip DataValueEvent for dp=%s due to type mismatch (expected=%s got=%s)",
                    event.datapoint_id,
                    dt.python_type.__name__,
                    type(value).__name__,
                )
                await self._report_type_mismatch(event, dt.python_type.__name__, type(value).__name__)
                return

        await self._clear_type_mismatch(event.datapoint_id)
        if getattr(event, "suppress_write_propagation", False):
            logger.debug(
                "WriteRouter: state-only confirmation for dp=%s binding=%s — propagation skipped",
                event.datapoint_id,
                event.binding_id,
            )
            return

        await self._write_to_dest_bindings(
            event.datapoint_id,
            value,
            skip_binding_id=event.binding_id,
            suppress_confirmation_actions=True,
        )

    async def write_binding(self, dp_id: uuid.UUID, binding_id: uuid.UUID, value: Any) -> None:
        """Write *value* to one DEST/BOTH binding of *dp_id* only (#1370).

        Feeds a newly attached binding the DataPoint's current value without a
        value event, which would reach every other consumer of the DataPoint too.
        The binding counts as new: a value cached from its previous target or
        state must not let send-on-change or the throttle swallow the write.
        """
        self._last_value.pop(binding_id, None)
        self._last_sent.pop(binding_id, None)
        await self._write_to_dest_bindings(
            dp_id,
            value,
            skip_binding_id=None,
            suppress_confirmation_actions=True,
            only_binding_id=binding_id,
        )

    async def resend_system_value(self, dp_id: uuid.UUID, binding_id: uuid.UUID) -> bool:
        """Feed one binding the current value of a read-only system DataPoint (#1370).

        Returns whether a value was written: there is none to send before the
        first check, and nothing is sent for a user DataPoint, whose value the
        adapter receives through the ordinary value events.
        """
        if not is_system_datapoint(dp_id):
            return False
        state = self._registry.get_value(dp_id)
        if state is None or state.quality != "good" or state.value is None:
            return False
        await self.write_binding(dp_id, binding_id, state.value)
        return True

    async def handle_adapter_status(self, event: Any) -> None:
        """Re-send the system values to an adapter instance that just connected (#1370).

        The update service sends a system value only when it changes, and the
        channel and the installed version never change at runtime. An adapter
        that was down when they were sent — a KNX/IP router powered up after OBS,
        a device behind a link that came back — silently dropped that single
        write and would never be offered the value again.

        Only system DataPoints get this: a user DataPoint's DEST binding may drive
        an actuator, a scene or a door opener, and replaying its last value on
        every reconnect would trigger it again.
        """
        instance_id = getattr(event, "instance_id", None)
        if instance_id is None:
            return
        key = str(instance_id)
        if not getattr(event, "connected", False):
            self._connected_instances.discard(key)
            return
        from obs.adapters import registry as adapter_registry

        # An instance being (re)started reports its connection from inside
        # connect(), before the registry holds it: a write now would find no
        # instance by ID. handle_instance_started takes over once it is there.
        if key in self._connected_instances or adapter_registry.get_instance_by_id(key) is None:
            return
        self._connected_instances.add(key)
        await self._resend_system_bindings_logged(key)

    async def handle_instance_started(self, event: Any) -> None:
        """Re-send the system values to an instance the adapter registry just (re)started (#1370)."""
        from obs.adapters import registry as adapter_registry

        key = str(event.instance_id)
        # Stopped or deleted instances leave no event behind; drop them here.
        self._connected_instances = {i for i in self._connected_instances if i != key and adapter_registry.get_instance_by_id(i) is not None}
        if event.connected:
            self._connected_instances.add(key)
            await self._resend_system_bindings_logged(key)

    async def _resend_system_bindings_logged(self, instance_id: str) -> None:
        try:
            await self.resend_system_bindings(instance_id)
        except Exception:
            logger.exception("WriteRouter: could not re-send system values to instance %s", instance_id)

    async def resend_system_bindings(self, instance_id: uuid.UUID | str) -> int:
        """Re-send the system DataPoint values this instance writes to (#1370).

        The values of a system DataPoint are constants between checks — the
        channel and the installed version never change at runtime — and the
        update service sends each value only when it changes. A write that was
        dropped because the adapter was down would therefore never be retried,
        so every instance that (re)connects gets them again. Returns the number
        of bindings written.

        A binding without an instance ID (e.g. from a config import that left it
        out) is written through the first instance of its type, so it belongs to
        this instance exactly when that fallback resolves to it.
        """
        from obs.adapters import registry as adapter_registry

        instance = adapter_registry.get_instance_by_id(str(instance_id))
        adapter_type = getattr(instance, "adapter_type", None)
        fallback_type = adapter_type if adapter_type and adapter_registry.get_instance(adapter_type) is instance else None
        ids = [str(definition.id) for definition in SYSTEM_DATAPOINTS]
        rows = await self._db.fetchall(
            f"""SELECT id, datapoint_id FROM adapter_bindings
                WHERE (adapter_instance_id=? OR (adapter_instance_id IS NULL AND adapter_type=?))
                  AND direction IN ('DEST','BOTH') AND enabled=1
                  AND adapter_type <> 'MESSAGE' AND datapoint_id IN ({",".join("?" * len(ids))})""",
            (str(instance_id), fallback_type, *ids),
        )
        written = 0
        for row in rows:
            try:
                if await self.resend_system_value(uuid.UUID(str(row["datapoint_id"])), uuid.UUID(str(row["id"]))):
                    written += 1
            except Exception:
                logger.exception("WriteRouter: could not re-send system value for binding %s", row["id"])
        if written:
            logger.info("WriteRouter: re-sent %d system DataPoint value(s) to instance %s", written, instance_id)
        return written

    # ------------------------------------------------------------------
    # Shared helper
    # ------------------------------------------------------------------

    async def _write_to_dest_bindings(
        self,
        dp_id: uuid.UUID,
        value: Any,
        skip_binding_id: uuid.UUID | None,
        suppress_confirmation_actions: bool = False,
        only_binding_id: uuid.UUID | None = None,
    ) -> None:
        from obs.adapters import registry as adapter_registry
        from obs.adapters.base import ConfirmationActionToken, ConfirmationOrderTracker
        from obs.adapters.registry import _row_to_binding

        rows = await self._db.fetchall(
            """SELECT * FROM adapter_bindings
               WHERE datapoint_id=? AND direction IN ('DEST','BOTH') AND enabled=1 AND adapter_type <> 'MESSAGE'
                 AND (? IS NULL OR id=?)""",
            (str(dp_id), *([str(only_binding_id)] * 2 if only_binding_id else [None, None])),
        )
        if not rows:
            logger.debug("No writable bindings for DataPoint %s", dp_id)
            return

        logger.debug("WriteRouter: %d writable binding(s) for dp %s", len(rows), dp_id)
        confirmation_action_token = None if suppress_confirmation_actions else ConfirmationActionToken()
        confirmation_order_tracker = getattr(self, "_confirmation_order_tracker", None)
        if confirmation_order_tracker is None:
            confirmation_order_tracker = ConfirmationOrderTracker()
            self._confirmation_order_tracker = confirmation_order_tracker
        confirmation_write_order = confirmation_order_tracker.issue(dp_id)
        if suppress_confirmation_actions:
            confirmation_write_order.activate()
        for row in rows:
            try:
                binding = _row_to_binding(row)
            except Exception:
                logger.exception(
                    "WriteRouter: invalid writable binding skipped for dp=%s binding=%s",
                    dp_id,
                    _row_value(row, "id") or "<unknown>",
                )
                continue
            if skip_binding_id and binding.id == skip_binding_id:
                logger.debug("WriteRouter: skipping originating binding %s", binding.id)
                continue
            if binding.adapter_type == "MESSAGE":
                logger.debug("WriteRouter: skipping MESSAGE observer binding %s", binding.id)
                continue

            # Phase 5: Lookup per Instance-ID (bevorzugt), Fallback auf Typ
            instance = None
            if binding.adapter_instance_id:
                instance = adapter_registry.get_instance_by_id(binding.adapter_instance_id)
            # A targeted write (#1370) is meant for exactly this instance: another
            # one of the same type would put the value on a different line.
            if instance is None and not (only_binding_id and binding.adapter_instance_id):
                instance = adapter_registry.get_instance(binding.adapter_type)

            if instance is None:
                logger.warning(
                    "Adapter-Instanz nicht gefunden — write für binding %s übersprungen (type=%s, instance_id=%s)",
                    binding.id,
                    binding.adapter_type,
                    binding.adapter_instance_id,
                )
                continue
            # --- Filter 1: Send-Throttle ---
            if binding.send_throttle_ms:
                min_interval = binding.send_throttle_ms / 1000.0
                last_ts = self._last_sent.get(binding.id)
                if last_ts is not None and (time.monotonic() - last_ts) < min_interval:
                    logger.debug(
                        "WriteRouter: throttle — skipping binding %s (min=%.3fs elapsed=%.3fs)",
                        binding.id,
                        min_interval,
                        time.monotonic() - last_ts,
                    )
                    continue

            # --- Filter 2 & 3: Wert-basierte Filter (nur wenn Vorgänger bekannt) ---
            last_val = self._last_value.get(binding.id)
            if last_val is not None:
                # Filter 2: Nur bei Änderung
                if binding.send_on_change and _cached_value_equals(value, last_val):
                    logger.debug(
                        "WriteRouter: on-change — skipping binding %s (value unchanged: %r)",
                        binding.id,
                        value,
                    )
                    continue

                # Filter 3: Mindest-Abweichung (abs./rel.) — nur für numerische Werte
                if binding.send_min_delta is not None or binding.send_min_delta_pct is not None:
                    try:
                        v_new = float(value)
                        v_last = float(last_val)
                        diff = abs(v_new - v_last)

                        if binding.send_min_delta is not None and diff < binding.send_min_delta:
                            logger.debug(
                                "WriteRouter: min_delta — skipping binding %s (diff=%.4f < min=%.4f)",
                                binding.id,
                                diff,
                                binding.send_min_delta,
                            )
                            continue

                        if binding.send_min_delta_pct is not None:
                            base = abs(v_last) if v_last != 0 else abs(v_new)
                            pct = (diff / base * 100) if base != 0 else 0.0
                            if pct < binding.send_min_delta_pct:
                                logger.debug(
                                    "WriteRouter: min_delta_pct — skipping binding %s (%.2f%% < %.2f%%)",
                                    binding.id,
                                    pct,
                                    binding.send_min_delta_pct,
                                )
                                continue
                    except (TypeError, ValueError):
                        pass  # Nicht-numerische Werte: Delta-Filter ignorieren

            # --- DEST-Transformation: Formel dann value_map ---
            write_value = value
            if binding.value_formula:
                from obs.core.formula import apply_formula

                write_value = apply_formula(binding.value_formula, write_value)
                logger.debug(
                    "WriteRouter: DEST formula '%s' applied: %r → %r",
                    binding.value_formula,
                    value,
                    write_value,
                )
            if binding.value_map:
                from obs.core.transformation import apply_value_map

                write_value = apply_value_map(write_value, binding.value_map)
                logger.debug(
                    "WriteRouter: DEST value_map applied: %r → %r",
                    value,
                    write_value,
                )

            try:
                context_writer = getattr(type(instance), "write_with_context", None)
                if callable(context_writer):
                    await context_writer(
                        instance,
                        binding,
                        write_value,
                        logical_value=value,
                        suppress_confirmation_actions=suppress_confirmation_actions,
                        confirmation_action_token=confirmation_action_token,
                        confirmation_write_order=confirmation_write_order,
                    )
                else:
                    await instance.write(binding, write_value)
                self._last_sent[binding.id] = time.monotonic()

                needs_value_cache = binding.send_on_change or binding.send_min_delta is not None or binding.send_min_delta_pct is not None
                if needs_value_cache:
                    cache_value = _to_cached_value(value)
                    self._last_value[binding.id] = cache_value  # Original für Delta/OnChange
                else:
                    self._last_value.pop(binding.id, None)
                logger.debug(
                    "WriteRouter: wrote to adapter=%s instance=%s binding=%s value=%r",
                    binding.adapter_type,
                    binding.adapter_instance_id,
                    binding.id,
                    value,
                )
            except Exception:
                logger.exception(
                    "Write failed: adapter=%s, binding=%s",
                    binding.adapter_type,
                    binding.id,
                )

    async def _report_type_mismatch(self, event: Any, expected: str, got: str) -> None:
        reporter = getattr(self._registry, "report_type_mismatch", None)
        if reporter is None:
            return
        await reporter(
            event.datapoint_id,
            expected=expected,
            got=got,
            source_adapter=getattr(event, "source_adapter", ""),
            value=event.value,
        )

    async def _clear_type_mismatch(self, dp_id: uuid.UUID) -> None:
        clear = getattr(self._registry, "clear_diagnostic", None)
        if clear is None:
            return
        await clear(dp_id, "type_mismatch")


def _row_value(row: Any, key: str) -> str | None:
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return None
    return str(value) if value is not None else None


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_write_router: WriteRouter | None = None


def get_write_router() -> WriteRouter:
    if _write_router is None:
        raise RuntimeError("WriteRouter not initialized")
    return _write_router


def reset_write_router() -> None:
    """Reset the WriteRouter singleton. For testing only."""
    global _write_router
    _write_router = None


def init_write_router(db: Any, registry: Any, event_bus: Any | None = None) -> WriteRouter:
    global _write_router
    _write_router = WriteRouter(db, registry, event_bus=event_bus)
    return _write_router

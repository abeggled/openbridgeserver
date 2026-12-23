"""MQTT Adapter

Verbindet sich mit einem externen MQTT-Broker als Datenquelle oder -senke.

Adapter-Konfiguration (adapter_configs.config in DB):
  host:     str   — MQTT Broker IP/Hostname (default: localhost)
  port:     int   — (default: 1883)
  username: str?  — optional
  password: str?  — optional

Binding-Konfiguration (pro AdapterBinding.config):
  topic:            str        — Topic zum Subscriben (SOURCE/BOTH) bzw. Publishen (DEST/BOTH)
  publish_topic:    str?       — Für DEST/BOTH: separates Publish-Topic (falls abweichend von topic)
  retain:           bool       — Retain-Flag beim Publishen (default: False)
  payload_template: str?       — Für DEST/BOTH: Payload-Template mit ###DP### als Platzhalter
  value_map:        dict[str,str]? — Wertzuordnung: z.B. {"0": "off", "1": "on"}
  source_data_type: str?       — SOURCE/BOTH: "string"|"int"|"float"|"bool"|"json"|"xml"|None(=auto)
  json_key:         str?       — Schlüssel zum Extrahieren aus JSON-Payload (source_data_type=="json")
  xml_path:         str?       — Element-Pfad (ET-XPath) zum Extrahieren aus XML-Payload (source_data_type=="xml")

Verbindung:
  Eine Adapterinstanz hält genau eine Broker-Verbindung mit einer Client-ID für Publish
  und Subscribe (#1265). Brokers mit ``use_username_as_clientid true`` ersetzen jede
  Client-ID durch den Benutzernamen; zwei Verbindungen derselben Instanz würden sich dort
  gegenseitig verdrängen.

Richtungs-Semantik:
  SOURCE  → Adapter subscribet auf topic, liefert Werte ins System
  DEST    → Adapter publisht auf publish_topic (oder topic) wenn write() aufgerufen wird
  BOTH    → Beides: subscriben auf topic, publishen auf publish_topic (oder topic)

source_data_type:
  Steuert, wie der eingehende Payload interpretiert wird (SOURCE/BOTH):
    None/"auto": json.loads-Erkennung (Standardverhalten)
    "string":    Wert direkt als String
    "int":       Konvertierung nach int (via float für Strings wie "22.0")
    "float":     Konvertierung nach float
    "bool":      true/false, on/off, 1/0 → Python bool
    "json":      Payload als JSON-Objekt parsen, dann json_key extrahieren

json_key:
  Wenn source_data_type=="json": Schlüssel im geparsten JSON-Objekt, dessen Wert als
  DataPoint-Wert übernommen wird. Leer = gesamtes Objekt.

xml_path:
  Wenn source_data_type=="xml": ElementTree-kompatibler XPath-Ausdruck relativ zum
  Root-Element (z.B. "temperature", "data/sensors/temperature").
  Leer = text-Inhalt des Root-Elements.
  Zahlenwerte werden automatisch nach int/float konvertiert, sonst String.

value_map:
  Wird auf eingehende (SOURCE, nach source_data_type-Parsing) und ausgehende (DEST) Werte
  angewendet. Schlüssel und Werte sind Strings; der Istwert wird via str() für den Lookup.

payload_template:
  Enthält den Platzhalter ###DP###, der durch den (ggf. per value_map transformierten) Wert
  ersetzt wird. Nicht-String-Werte werden als JSON serialisiert (z.B. true statt True).
  Leer = Wert wird direkt als Payload gesendet.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from obs.adapters.base import AdapterBase, AdapterDelegationCapability
from obs.adapters.registry import register
from obs.core.event_bus import ORIGIN_MQTT_TOPIC, DataValueEvent, EventOrigin
from obs.core.json import json_dumps, jsonable
from obs.core.mqtt_client import is_system_broker
from obs.core.transformation import SourceExtractionError, apply_source_type, apply_value_map

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Config schemas
# ---------------------------------------------------------------------------


def _reads_own_alias(binding: Any, topic: str) -> bool:
    """Whether *topic* is the MQTT alias of the binding's own DataPoint (#1556).

    OBS publishes every value change there as an OBS payload; read back, it
    would come in as a new value and go out again, nested deeper, without end.
    Only meaningful for an adapter on the broker OBS publishes to (see
    ``_on_message``): another broker never receives those publications.
    """
    from obs.core.registry import get_registry

    try:
        datapoint = get_registry().get(binding.datapoint_id)
    except RuntimeError:  # no registry (adapter used on its own)
        return False
    return datapoint is not None and getattr(datapoint, "mqtt_alias", None) == topic


class MqttAdapterConfig(BaseModel):
    host: str = "localhost"
    port: int = 1883
    username: str | None = None
    password: str | None = Field(default=None, json_schema_extra={"format": "password"})
    client_id: str | None = None  # explicit client ID; auto-generated from instance UUID when None
    tls: bool = False  # enable TLS/SSL (required for e.g. HiveMQ Cloud on port 8883)
    tls_insecure: bool = False  # skip certificate verification (self-signed certs)


class MqttBindingConfig(BaseModel):
    topic: str  # subscribe (SOURCE/BOTH) or publish (DEST)
    publish_topic: str | None = None  # DEST/BOTH: publish here if set, else use topic
    retain: bool = False  # retain flag when publishing
    payload_template: str | None = None  # DEST/BOTH: template with ###DP### placeholder
    source_data_type: str | None = None  # SOURCE/BOTH: "string"|"int"|"float"|"bool"|"json"|"xml"|None
    json_key: str | None = None  # key to extract when source_data_type=="json"
    xml_path: str | None = None  # ET-XPath path when source_data_type=="xml"


def _binding_signature(binding: Any) -> tuple[Any, ...]:
    """What makes a binding new for its topic: another binding, or a changed one."""
    return (
        binding.id,
        binding.datapoint_id,
        json.dumps(binding.config, sort_keys=True, default=str),
        binding.value_formula,
        json.dumps(binding.value_map, sort_keys=True, default=str),
    )


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


@register
class MqttAdapter(AdapterBase):
    adapter_type = "MQTT"
    delegation_capabilities = frozenset(
        {
            AdapterDelegationCapability.CREATE_DEVICE,
            AdapterDelegationCapability.CREATE_DATAPOINT,
            AdapterDelegationCapability.LINK_BINDING,
            AdapterDelegationCapability.CONFIGURE_INSTANCE,
        }
    )
    config_schema = MqttAdapterConfig
    binding_config_schema = MqttBindingConfig

    def __init__(self, event_bus: Any, config: dict | None = None, **kwargs) -> None:
        super().__init__(event_bus, config, **kwargs)
        self._cfg: MqttAdapterConfig | None = None
        self._conn_task: asyncio.Task | None = None
        self._publish_queue: asyncio.Queue = asyncio.Queue()
        # a dequeued message whose publish has not completed yet; retried after a reconnect
        self._pending_publish: tuple[str, str, bool] | None = None
        # topic → list of SOURCE/BOTH bindings subscribed to it
        self._topic_map: dict[str, list[Any]] = {}
        # set by connect(); one ID for the one connection of this instance (#1265)
        self._client_id: str | None = None
        self._tls_context: Any = None
        # the live client while connected, and the topics subscribed on it
        self._client: Any = None
        self._subscribed: set[str] = set()
        self._subscription_lock = asyncio.Lock()
        # set when a live subscription change failed; the session retries it
        self._resync_subscriptions = asyncio.Event()
        # subscribed topics that gained a binding: subscribing them again makes the
        # broker resend the retained message, so the new binding gets a value too
        self._refresh_topics: set[str] = set()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        try:
            import aiomqtt  # noqa: F401
        except ImportError:
            logger.error("aiomqtt not installed — MQTT adapter disabled")
            await self._publish_status(False, "aiomqtt not installed", code="libNotInstalled", params={"lib": "aiomqtt"})
            return

        # A repeated connect() replaces the running session instead of opening a second one.
        await self._stop_connection()

        self._cfg = MqttAdapterConfig(**self._config)

        # Derive a stable, non-empty client ID from the instance UUID so that brokers
        # with allow_zero_length_clientid false (e.g. Mosquitto, HiveMQ) accept us.
        self._client_id = self._cfg.client_id or f"obs-mqtt-{self._instance_id.hex[:8]}"

        self._tls_context = None
        if self._cfg.tls:
            import ssl

            ctx = ssl.create_default_context()
            if self._cfg.tls_insecure:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            self._tls_context = ctx

        self._conn_task = asyncio.create_task(self._connection_loop(), name="mqtt-adapter")
        await self._publish_status(
            False,
            f"Connecting to {self._cfg.host}:{self._cfg.port}...",
            code="connecting",
            params={"host": self._cfg.host, "port": self._cfg.port},
        )
        logger.info("MQTT adapter started → %s:%d", self._cfg.host, self._cfg.port)

    async def disconnect(self) -> None:
        await self._stop_connection()
        self._topic_map.clear()
        await self._publish_status(False, "Disconnected", code="disconnected")

    async def _stop_connection(self) -> None:
        task, self._conn_task = self._conn_task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------------------------
    # Bindings
    # ------------------------------------------------------------------

    async def _on_bindings_reloaded(self) -> None:
        if self._cfg is None:
            return

        previous = {topic: {_binding_signature(b) for b in bindings} for topic, bindings in self._topic_map.items()}

        # Rebuild topic → binding map for SOURCE/BOTH
        self._topic_map.clear()
        for binding in self._bindings:
            if binding.direction not in ("SOURCE", "BOTH"):
                continue
            try:
                bc = MqttBindingConfig(**binding.config)
            except (ValidationError, TypeError):
                logger.warning("Invalid MQTT binding config for %s — skipped", binding.id)
                continue
            self._topic_map.setdefault(bc.topic, []).append(binding)

        for topic, bindings in self._topic_map.items():
            if {_binding_signature(b) for b in bindings} - previous.get(topic, set()):
                self._refresh_topics.add(topic)

        logger.info(
            "MQTT adapter: %d subscribe topic(s): %s",
            len(self._topic_map),
            list(self._topic_map.keys()),
        )

        # The session's resubscribe worker adjusts the subscriptions, so a binding save
        # does not wait for the broker's SUBACK/UNSUBACK; without a session, the next one
        # subscribes the current topics when it starts.
        self._resync_subscriptions.set()

    async def _sync_subscriptions(self, client: Any) -> None:
        """Subscribe new topics and unsubscribe dropped ones on ``client``."""
        async with self._subscription_lock:
            wanted = set(self._topic_map)
            self._refresh_topics &= wanted
            for topic in sorted(self._subscribed - wanted):
                await client.unsubscribe(topic)
                self._subscribed.discard(topic)
                logger.info("MQTT adapter unsubscribed: %s", topic)
            # A topic subscribed again replaces its subscription, and the broker
            # resends the retained message (MQTT 3.1.1 §3.8.4) for the new binding.
            for topic in sorted((wanted - self._subscribed) | self._refresh_topics):
                # Consume the refresh marker before awaiting SUBACK: a reload that adds
                # a binding meanwhile marks the topic again, and that newer request
                # must survive this subscription, whose retained message may already
                # have been delivered to the older binding set.
                refresh = topic in self._refresh_topics
                self._refresh_topics.discard(topic)
                try:
                    await client.subscribe(topic)
                except ValueError as exc:
                    # Paho rejects the topic itself (e.g. empty): no retry helps, and
                    # failing the whole sync would end the session publishing shares.
                    logger.warning("MQTT adapter: cannot subscribe %r: %s — skipped", topic, exc)
                    continue
                except BaseException:
                    if refresh:
                        self._refresh_topics.add(topic)
                    raise
                self._subscribed.add(topic)
                logger.info("MQTT adapter subscribed: %s", topic)

    # ------------------------------------------------------------------
    # Connection loop — one client for publish and subscribe (#1265)
    # ------------------------------------------------------------------

    async def _connection_loop(self) -> None:
        import aiomqtt

        cfg = self._cfg
        while True:
            try:
                logger.info(
                    "MQTT adapter connecting → %s:%d user=%s client_id=%s",
                    cfg.host,
                    cfg.port,
                    cfg.username,
                    self._client_id,
                )
                async with aiomqtt.Client(
                    hostname=cfg.host,
                    port=cfg.port,
                    username=cfg.username,
                    password=cfg.password,
                    identifier=self._client_id,
                    tls_context=self._tls_context,
                ) as client:
                    try:
                        self._client = client
                        await self._publish_status(
                            True,
                            f"Connected to {cfg.host}:{cfg.port}",
                            code="connectedTo",
                            params={"host": cfg.host, "port": cfg.port},
                        )
                        logger.info("MQTT adapter connected")
                        # Either worker failing ends the session; the TaskGroup cancels
                        # and awaits the other before the client is closed. The resubscribe
                        # worker also makes the first sync of the session, so a SUBSCRIBE
                        # timeout cannot hold back publishing.
                        async with asyncio.TaskGroup() as workers:
                            workers.create_task(self._publish_worker(client), name="mqtt-adapter-pub")
                            workers.create_task(self._receive_worker(client), name="mqtt-adapter-sub")
                            workers.create_task(self._resubscribe_worker(client), name="mqtt-adapter-resub")
                    finally:
                        self._client = None
                        self._subscribed.clear()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("MQTT adapter connection error, reconnecting in 5 s")
                await self._publish_status(
                    False,
                    f"Reconnecting to {cfg.host}:{cfg.port}...",
                    code="reconnecting",
                    params={"host": cfg.host, "port": cfg.port},
                )
                await asyncio.sleep(5)

    async def _publish_worker(self, client: Any) -> None:
        while True:
            if self._pending_publish is None:
                self._pending_publish = await self._publish_queue.get()
            topic, payload, retain = self._pending_publish
            try:
                await client.publish(topic, payload, retain=retain)
            except (ValueError, TypeError) as exc:
                # Paho rejects the message itself (e.g. a wildcard topic): it can never
                # be sent, so drop it instead of blocking every later message.
                self._pending_publish = None
                logger.warning("MQTT adapter: publish to %r rejected: %s — dropped", topic, exc)
                continue
            # only a completed publish is dropped; a connection failure is retried after reconnect
            self._pending_publish = None
            logger.debug("MQTT adapter → %s retain=%s", topic, retain)

    async def _resubscribe_worker(self, client: Any) -> None:
        # Subscribes the topics of a new session, then applies every binding change
        # signalled by a reload and retries a failed one (e.g. a SUBSCRIBE timeout)
        # after 5 s on the same connection; a broken connection ends the session
        # elsewhere.
        first = True
        retry = False
        while True:
            if retry:
                await asyncio.sleep(5)
            elif not first:
                await self._resync_subscriptions.wait()
            first = False
            self._resync_subscriptions.clear()
            try:
                await self._sync_subscriptions(client)
            except Exception:
                logger.exception("MQTT adapter: updating subscriptions failed — retrying in 5 s")
                retry = True
            else:
                retry = False

    async def _receive_worker(self, client: Any) -> None:
        # Iterating also detects a lost connection while there is nothing to publish.
        async for message in client.messages:
            await self._on_message(str(message.topic), message.payload)
        raise ConnectionError("MQTT message stream ended")

    async def _on_message(self, topic: str, payload: bytes) -> None:
        entries = self._topic_map.get(topic)
        if not entries:
            return

        raw = payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else str(payload)
        # Auto-parse baseline (used as fallback and for "json" source type)
        try:
            auto_value = json.loads(raw)
        except json.JSONDecodeError:
            auto_value = raw

        # A topic of the same name on an independent broker is not the alias (#1556).
        alias_loop_possible = self._cfg is not None and is_system_broker(self._cfg.host, self._cfg.port) is True
        for binding in entries:
            if alias_loop_possible and _reads_own_alias(binding, topic):
                logger.warning(
                    "MQTT: skipping message on topic=%s for binding %s: it is the MQTT alias of its own DataPoint %s, "
                    "which OBS publishes to — remove the alias or read another topic",
                    topic,
                    binding.id,
                    binding.datapoint_id,
                )
                continue
            pub_value = auto_value
            try:
                bc = MqttBindingConfig(**binding.config)

                # --- source_data_type coercion / extraction ---
                pub_value = apply_source_type(
                    raw,
                    auto_value,
                    bc.source_data_type,
                    bc.json_key,
                    bc.xml_path,
                    binding.id,
                )

                # --- formula first (numeric), then value_map (text substitution) ---
                if binding.value_formula and pub_value is not None:
                    from obs.core.formula import apply_formula

                    pub_value = apply_formula(binding.value_formula, pub_value)
                pub_value = apply_value_map(pub_value, binding.value_map)
            except SourceExtractionError as exc:
                # No sample in this message (#1471): publishing a stand-in as
                # good would overwrite the last valid value downstream.
                logger.warning(
                    "MQTT: skipping message on topic=%s for binding %s (dp=%s): %s",
                    topic,
                    binding.id,
                    binding.datapoint_id,
                    exc,
                )
                continue
            except Exception:
                logger.exception("MQTT: error processing binding %s", binding.id)
            logger.debug(
                "MQTT adapter received: topic=%s → dp=%s value=%r",
                topic,
                binding.datapoint_id,
                pub_value,
            )
            await self._bus.publish(
                DataValueEvent(
                    datapoint_id=binding.datapoint_id,
                    value=pub_value,
                    quality="good",
                    source_adapter=self.adapter_type,
                    binding_id=binding.id,
                    # The topic it arrived on; the publishing client is unknown to a subscriber.
                    origin=EventOrigin(kind=ORIGIN_MQTT_TOPIC, address=topic),
                ),
            )

    # ------------------------------------------------------------------
    # Read / Write
    # ------------------------------------------------------------------

    async def read(self, binding: Any) -> Any:
        # MQTT ist push-only — kein synchrones Read möglich
        return None

    async def write(self, binding: Any, value: Any) -> None:
        try:
            bc = MqttBindingConfig(**binding.config)
            topic = bc.publish_topic or bc.topic

            # value already transformed by write_router (formula + value_map)
            # Build payload
            if bc.payload_template:
                val_str = value if isinstance(value, str) else json_dumps(value)
                payload = bc.payload_template.replace("###DP###", val_str)
            else:
                # Keep direct MQTT payloads backward-compatible: strings are emitted raw,
                # while template contexts use JSON quoting for embedded values.
                raw_value = jsonable(value)
                if isinstance(raw_value, str):
                    payload = raw_value
                else:
                    payload = json_dumps(raw_value)

            await self._publish_queue.put((topic, payload, bc.retain))
            logger.debug(
                "MQTT adapter write queued: topic=%s value=%r retain=%s",
                topic,
                value,
                bc.retain,
            )
        except Exception:
            logger.exception("MQTT adapter write failed for binding %s", binding.id)

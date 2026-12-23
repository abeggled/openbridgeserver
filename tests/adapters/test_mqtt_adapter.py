"""Unit tests for the MQTT adapter — _on_message and write() logic.
No broker connection; uses mocked bus and direct method calls.
"""

from __future__ import annotations

import asyncio
import datetime
from unittest import mock

import pytest

from obs.adapters.mqtt.adapter import MqttAdapter, MqttAdapterConfig
from obs.core.event_bus import ORIGIN_MQTT_TOPIC, EventOrigin
from tests.adapters.conftest import make_binding

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def adapter(mock_bus):
    a = MqttAdapter(event_bus=mock_bus, config={"host": "localhost", "port": 1883})
    return a


def _mock_create_task(coro, *, name=None, context=None):
    """Side-effect for patched asyncio.create_task — closes the coroutine so Python
    does not emit 'coroutine was never awaited' RuntimeWarnings during GC."""
    if asyncio.iscoroutine(coro):
        coro.close()
    return mock.MagicMock()


def _add_binding(adapter: MqttAdapter, topic: str, **kwargs) -> object:
    binding = make_binding({"topic": topic, **kwargs})
    adapter._topic_map.setdefault(topic, []).append(binding)
    return binding


# ---------------------------------------------------------------------------
# _on_message — auto-parse
# ---------------------------------------------------------------------------


class TestOnMessageAutoParse:
    @pytest.mark.asyncio
    async def test_numeric_json_payload(self, adapter, mock_bus):
        binding = _add_binding(adapter, "sensor/temp")
        await adapter._on_message("sensor/temp", b"21.5")

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.value == 21.5
        assert event.quality == "good"
        assert event.datapoint_id == binding.datapoint_id
        # #1472: the topic the message arrived on is the concrete source.
        assert event.origin == EventOrigin(kind=ORIGIN_MQTT_TOPIC, address="sensor/temp")

    @pytest.mark.asyncio
    async def test_boolean_json_payload_true(self, adapter, mock_bus):
        _add_binding(adapter, "switch/state")
        await adapter._on_message("switch/state", b"true")

        event = mock_bus.publish.call_args[0][0]
        assert event.value is True

    @pytest.mark.asyncio
    async def test_boolean_json_payload_false(self, adapter, mock_bus):
        _add_binding(adapter, "switch/state")
        await adapter._on_message("switch/state", b"false")

        event = mock_bus.publish.call_args[0][0]
        assert event.value is False

    @pytest.mark.asyncio
    async def test_string_payload_not_json(self, adapter, mock_bus):
        _add_binding(adapter, "sensor/label")
        await adapter._on_message("sensor/label", b"hello world")

        event = mock_bus.publish.call_args[0][0]
        assert event.value == "hello world"

    @pytest.mark.asyncio
    async def test_json_object_payload(self, adapter, mock_bus):
        _add_binding(adapter, "device/status")
        await adapter._on_message("device/status", b'{"state": "on", "power": 100}')

        event = mock_bus.publish.call_args[0][0]
        assert isinstance(event.value, dict)
        assert event.value["state"] == "on"


# ---------------------------------------------------------------------------
# _on_message — source_data_type coercion
# ---------------------------------------------------------------------------


class TestOnMessageSourceDataType:
    @pytest.mark.asyncio
    async def test_source_type_float(self, adapter, mock_bus):
        binding = make_binding({"topic": "t", "source_data_type": "float"})
        adapter._topic_map["t"] = [binding]
        await adapter._on_message("t", b"22.75")

        event = mock_bus.publish.call_args[0][0]
        assert isinstance(event.value, float)
        assert event.value == pytest.approx(22.75)

    @pytest.mark.asyncio
    async def test_source_type_int(self, adapter, mock_bus):
        binding = make_binding({"topic": "t", "source_data_type": "int"})
        adapter._topic_map["t"] = [binding]
        await adapter._on_message("t", b"42")

        event = mock_bus.publish.call_args[0][0]
        assert isinstance(event.value, int)
        assert event.value == 42

    @pytest.mark.asyncio
    async def test_source_type_string(self, adapter, mock_bus):
        binding = make_binding({"topic": "t", "source_data_type": "string"})
        adapter._topic_map["t"] = [binding]
        await adapter._on_message("t", b"99.5")

        event = mock_bus.publish.call_args[0][0]
        assert event.value == "99.5"

    @pytest.mark.asyncio
    async def test_source_type_bool_on_off(self, adapter, mock_bus):
        binding = make_binding({"topic": "t", "source_data_type": "bool"})
        adapter._topic_map["t"] = [binding]

        await adapter._on_message("t", b"on")
        ev_on = mock_bus.publish.call_args[0][0]
        assert ev_on.value is True

        mock_bus.publish.reset_mock()
        await adapter._on_message("t", b"off")
        ev_off = mock_bus.publish.call_args[0][0]
        assert ev_off.value is False

    @pytest.mark.asyncio
    async def test_json_key_extraction(self, adapter, mock_bus):
        binding = make_binding({"topic": "t", "source_data_type": "json", "json_key": "temperature"})
        adapter._topic_map["t"] = [binding]
        await adapter._on_message("t", b'{"temperature": 23.1, "humidity": 55}')

        event = mock_bus.publish.call_args[0][0]
        assert event.value == pytest.approx(23.1)


class TestOnMessageXmlExtraction:
    """#1471: an MQTT/XML message without an extractable sample emits nothing."""

    _PATH = "DataRecord[@id='1']/Value"

    def _bind(self, adapter, xml_path=_PATH, **kwargs):
        binding = make_binding({"topic": "meter", "source_data_type": "xml", "xml_path": xml_path, **kwargs})
        adapter._topic_map["meter"] = [binding]
        return binding

    @staticmethod
    def _payload(value_xml: str) -> bytes:
        return f'<root><DataRecord id="1">{value_xml}</DataRecord></root>'.encode()

    @pytest.mark.asyncio
    async def test_valid_value_is_published_good(self, adapter, mock_bus):
        binding = self._bind(adapter)
        await adapter._on_message("meter", self._payload("<Value>811.455</Value>"))

        event = mock_bus.publish.call_args[0][0]
        assert event.value == pytest.approx(811.455)
        assert event.quality == "good"
        assert event.datapoint_id == binding.datapoint_id

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("payload", "xml_path"),
        [
            (b'<root><DataRecord id="1"><Value></Value></DataRecord></root>', _PATH),
            (b'<root><DataRecord id="1"><Value>   </Value></DataRecord></root>', _PATH),
            (b'<root><DataRecord id="2"><Value>1</Value></DataRecord></root>', _PATH),
            (b'<root><DataRecord id="1"><Value>1</Value></DataRecord></root>', "/Value"),
            (b'<root><DataRecord id="1"><Value>1</Value></DataRecord></root>', _PATH + "/text()"),
            (b"<root><DataRecord id=", _PATH),
        ],
        ids=["empty", "whitespace", "missing-path", "invalid-path", "text-step", "malformed"],
    )
    async def test_no_sample_publishes_nothing(self, adapter, mock_bus, caplog, payload, xml_path):
        binding = self._bind(adapter, xml_path=xml_path)
        with caplog.at_level("WARNING", logger="obs.adapters.mqtt.adapter"):
            await adapter._on_message("meter", payload)

        mock_bus.publish.assert_not_called()
        assert "topic=meter" in caplog.text
        assert str(binding.id) in caplog.text

    @pytest.mark.asyncio
    async def test_skipped_binding_does_not_block_others_on_same_topic(self, adapter, mock_bus):
        self._bind(adapter)
        other = make_binding({"topic": "meter", "source_data_type": "xml", "xml_path": "DataRecord[@id='1']/Unit"})
        adapter._topic_map["meter"].append(other)

        await adapter._on_message("meter", self._payload("<Value></Value><Unit>m3</Unit>"))

        assert mock_bus.publish.call_count == 1
        event = mock_bus.publish.call_args[0][0]
        assert event.datapoint_id == other.datapoint_id
        assert event.value == "m3"


# ---------------------------------------------------------------------------
# _on_message — value_map
# ---------------------------------------------------------------------------


class TestOnMessageValueMap:
    @pytest.mark.asyncio
    async def test_value_map_applied(self, adapter, mock_bus):
        binding = make_binding(
            {"topic": "t"},
            value_map={"1": "on", "0": "off"},
        )
        adapter._topic_map["t"] = [binding]

        await adapter._on_message("t", b"1")
        event = mock_bus.publish.call_args[0][0]
        assert event.value == "on"

    @pytest.mark.asyncio
    async def test_value_map_matches_case_insensitive_string_payload(self, adapter, mock_bus):
        binding = make_binding(
            {"topic": "t"},
            value_map={"on": "true", "off": "false"},
        )
        adapter._topic_map["t"] = [binding]

        await adapter._on_message("t", b"OFF")
        event = mock_bus.publish.call_args[0][0]
        assert event.value == "false"

    @pytest.mark.asyncio
    async def test_value_map_no_match_passthrough(self, adapter, mock_bus):
        binding = make_binding(
            {"topic": "t"},
            value_map={"1": "on"},
        )
        adapter._topic_map["t"] = [binding]
        await adapter._on_message("t", b"99")

        event = mock_bus.publish.call_args[0][0]
        assert event.value == 99  # auto-parsed as int, no map match


# ---------------------------------------------------------------------------
# _on_message — unknown topic
# ---------------------------------------------------------------------------


class TestOnMessageUnknownTopic:
    @pytest.mark.asyncio
    async def test_unknown_topic_no_event(self, adapter, mock_bus):
        await adapter._on_message("completely/unknown", b"data")
        mock_bus.publish.assert_not_called()


# ---------------------------------------------------------------------------
# write()
# ---------------------------------------------------------------------------


class TestWrite:
    @pytest.mark.asyncio
    async def test_write_queues_topic_and_payload(self, adapter):
        binding = make_binding({"topic": "actuator/lamp"})
        await adapter.write(binding, True)

        assert not adapter._publish_queue.empty()
        topic, payload, retain = await adapter._publish_queue.get()
        assert topic == "actuator/lamp"
        assert payload == "true"  # json.dumps(True) == "true"
        assert retain is False

    @pytest.mark.asyncio
    async def test_write_uses_publish_topic_when_set(self, adapter):
        binding = make_binding({"topic": "sub/topic", "publish_topic": "pub/topic"})
        await adapter.write(binding, 42)

        topic, _, _ = await adapter._publish_queue.get()
        assert topic == "pub/topic"

    @pytest.mark.asyncio
    async def test_write_with_retain_flag(self, adapter):
        binding = make_binding({"topic": "sensor/val", "retain": True})
        await adapter.write(binding, 100)

        _, _, retain = await adapter._publish_queue.get()
        assert retain is True

    @pytest.mark.asyncio
    async def test_write_with_payload_template(self, adapter):
        binding = make_binding(
            {
                "topic": "home/light",
                "payload_template": '{"state": "###DP###"}',
            },
        )
        await adapter.write(binding, "on")

        _, payload, _ = await adapter._publish_queue.get()
        assert payload == '{"state": "on"}'

    @pytest.mark.asyncio
    async def test_write_with_payload_template_non_string_value(self, adapter):
        binding = make_binding(
            {
                "topic": "home/dim",
                "payload_template": '{"brightness": ###DP###}',
            },
        )
        await adapter.write(binding, 75)

        _, payload, _ = await adapter._publish_queue.get()
        assert payload == '{"brightness": 75}'

    @pytest.mark.asyncio
    async def test_write_publishes_raw_time_value_without_json_quotes(self, adapter):
        binding = make_binding({"topic": "clock/time"})
        await adapter.write(binding, datetime.time(10, 30, 0))

        _, payload, _ = await adapter._publish_queue.get()
        assert payload == "10:30:00"

    @pytest.mark.asyncio
    async def test_write_payload_template_serializes_time_value(self, adapter):
        binding = make_binding(
            {
                "topic": "clock/time",
                "payload_template": '{"time": ###DP###}',
            },
        )
        await adapter.write(binding, datetime.time(10, 30, 0))

        _, payload, _ = await adapter._publish_queue.get()
        assert payload == '{"time": "10:30:00"}'

    @pytest.mark.asyncio
    async def test_write_passes_through_pretransformed_value(self, adapter):
        # write_router applies value_map before calling adapter.write();
        # the adapter receives an already-transformed value and must not re-map it.
        binding = make_binding({"topic": "switch/set"})
        await adapter.write(binding, "ON")

        _, payload, _ = await adapter._publish_queue.get()
        assert payload == "ON"


# ---------------------------------------------------------------------------
# client_id — ensures brokers with allow_zero_length_clientid false work
# ---------------------------------------------------------------------------


class TestClientId:
    def test_config_client_id_defaults_to_none(self):
        cfg = MqttAdapterConfig(host="broker.example.com")
        assert cfg.client_id is None

    def test_config_accepts_explicit_client_id(self):
        cfg = MqttAdapterConfig(host="broker.example.com", client_id="my-device-001")
        assert cfg.client_id == "my-device-001"

    @pytest.mark.asyncio
    async def test_connect_generates_a_nonempty_client_id(self, mock_bus):
        """connect() must always set a non-empty client ID — zero-length IDs are rejected
        by brokers configured with allow_zero_length_clientid false."""
        adapter = MqttAdapter(event_bus=mock_bus, config={"host": "broker.example.com"})
        with mock.patch.object(asyncio, "create_task", side_effect=_mock_create_task):
            await adapter.connect()

        assert adapter._client_id == f"obs-mqtt-{adapter._instance_id.hex[:8]}"

    @pytest.mark.asyncio
    async def test_connect_uses_the_configured_client_id_unchanged(self, mock_bus):
        """One connection per instance (#1265): the configured ID is used as is, without -pub/-sub."""
        adapter = MqttAdapter(
            event_bus=mock_bus,
            config={"host": "broker.example.com", "client_id": "my-device"},
        )
        with mock.patch.object(asyncio, "create_task", side_effect=_mock_create_task):
            await adapter.connect()

        assert adapter._client_id == "my-device"


# ---------------------------------------------------------------------------
# TLS config
# ---------------------------------------------------------------------------


class TestTlsConfig:
    def test_tls_defaults_to_false(self):
        cfg = MqttAdapterConfig(host="broker.example.com")
        assert cfg.tls is False
        assert cfg.tls_insecure is False

    def test_tls_flag_accepted(self):
        cfg = MqttAdapterConfig(host="hivemq.cloud", port=8883, tls=True)
        assert cfg.tls is True

    @pytest.mark.asyncio
    async def test_connect_builds_tls_context_when_tls_enabled(self, mock_bus):
        adapter = MqttAdapter(
            event_bus=mock_bus,
            config={"host": "hivemq.cloud", "port": 8883, "tls": True},
        )
        with mock.patch.object(asyncio, "create_task", side_effect=_mock_create_task):
            await adapter.connect()

        import ssl

        assert isinstance(adapter._tls_context, ssl.SSLContext)

    @pytest.mark.asyncio
    async def test_connect_no_tls_context_when_tls_disabled(self, mock_bus):
        adapter = MqttAdapter(event_bus=mock_bus, config={"host": "localhost"})
        with mock.patch.object(asyncio, "create_task", side_effect=_mock_create_task):
            await adapter.connect()

        assert adapter._tls_context is None

    @pytest.mark.asyncio
    async def test_connect_tls_insecure_disables_cert_verification(self, mock_bus):
        import ssl

        adapter = MqttAdapter(
            event_bus=mock_bus,
            config={"host": "self-signed.example.com", "port": 8883, "tls": True, "tls_insecure": True},
        )
        with mock.patch.object(asyncio, "create_task", side_effect=_mock_create_task):
            await adapter.connect()

        assert isinstance(adapter._tls_context, ssl.SSLContext)
        assert adapter._tls_context.check_hostname is False
        assert adapter._tls_context.verify_mode == ssl.CERT_NONE


# ---------------------------------------------------------------------------
# Connection status accuracy
# ---------------------------------------------------------------------------


class TestConnectionStatus:
    @pytest.mark.asyncio
    async def test_connect_does_not_report_connected_before_broker_responds(self, mock_bus):
        """connect() must not set connected=True — that happens only after the broker
        accepts the MQTT CONNECT packet (inside _connection_loop)."""
        adapter = MqttAdapter(event_bus=mock_bus, config={"host": "broker.example.com"})
        with mock.patch.object(asyncio, "create_task", side_effect=_mock_create_task):
            await adapter.connect()

        assert adapter.connected is False


# ---------------------------------------------------------------------------
# read()
# ---------------------------------------------------------------------------


class TestRead:
    @pytest.mark.asyncio
    async def test_read_returns_none(self, adapter):
        binding = make_binding({"topic": "sensor/temp"})
        result = await adapter.read(binding)
        assert result is None


# ---------------------------------------------------------------------------
# disconnect()
# ---------------------------------------------------------------------------


class TestDisconnect:
    @pytest.mark.asyncio
    async def test_disconnect_cancels_the_connection_task(self, adapter, mock_bus):
        async def sleeper():
            await asyncio.sleep(100)

        task = asyncio.create_task(sleeper())
        adapter._conn_task = task
        adapter._topic_map["t"] = [make_binding({"topic": "t"})]

        await adapter.disconnect()

        assert task.cancelled()
        assert adapter._conn_task is None
        assert adapter._topic_map == {}
        assert mock_bus.publish.called

    @pytest.mark.asyncio
    async def test_disconnect_without_task_does_not_raise(self, adapter):
        await adapter.disconnect()
        assert adapter._conn_task is None

    @pytest.mark.asyncio
    async def test_repeated_connect_replaces_the_running_session(self, mock_bus):
        """A second connect() must not leave a second session running (#1265)."""
        adapter = MqttAdapter(event_bus=mock_bus, config={"host": "broker.example.com"})
        started: list[asyncio.Task] = []

        async def fake_loop():
            started.append(asyncio.current_task())
            await asyncio.sleep(100)

        with mock.patch.object(adapter, "_connection_loop", side_effect=fake_loop):
            await adapter.connect()
            await asyncio.sleep(0)
            await adapter.connect()
            await asyncio.sleep(0)

        assert len(started) == 2
        assert started[0].cancelled()
        assert not started[1].done()
        await adapter.disconnect()


# ---------------------------------------------------------------------------
# _on_bindings_reloaded()
# ---------------------------------------------------------------------------


class TestOnBindingsReloaded:
    @pytest.mark.asyncio
    async def test_returns_early_when_cfg_is_none(self, adapter):
        """_on_bindings_reloaded does nothing before connect() is called."""
        adapter._bindings = [make_binding({"topic": "t"})]
        await adapter._on_bindings_reloaded()
        assert adapter._topic_map == {}

    @pytest.mark.asyncio
    async def test_builds_topic_map_for_source_and_both(self, adapter):
        adapter._cfg = MqttAdapterConfig(host="localhost")
        adapter._bindings = [
            make_binding({"topic": "src"}, direction="SOURCE"),
            make_binding({"topic": "both"}, direction="BOTH"),
            make_binding({"topic": "dst"}, direction="DEST"),
        ]

        with mock.patch.object(asyncio, "create_task", side_effect=_mock_create_task):
            await adapter._on_bindings_reloaded()

        assert "src" in adapter._topic_map
        assert "both" in adapter._topic_map
        assert "dst" not in adapter._topic_map

    @pytest.mark.asyncio
    async def test_skips_invalid_binding_config(self, adapter):
        adapter._cfg = MqttAdapterConfig(host="localhost")
        bad = make_binding({})  # missing required 'topic' -> ValidationError
        good = make_binding({"topic": "ok"}, direction="SOURCE")
        adapter._bindings = [bad, good]

        with mock.patch.object(asyncio, "create_task", side_effect=_mock_create_task):
            await adapter._on_bindings_reloaded()

        assert "ok" in adapter._topic_map
        assert len(adapter._topic_map) == 1

    @pytest.mark.asyncio
    async def test_reload_without_connection_only_rebuilds_the_map(self, adapter):
        adapter._cfg = MqttAdapterConfig(host="localhost")
        adapter._bindings = [make_binding({"topic": "t"}, direction="SOURCE")]

        with mock.patch.object(adapter, "_sync_subscriptions") as sync:
            await adapter._on_bindings_reloaded()

        sync.assert_not_called()
        assert list(adapter._topic_map) == ["t"]

    @pytest.mark.asyncio
    async def test_reload_adjusts_subscriptions_on_the_live_connection(self, adapter):
        """Binding changes subscribe/unsubscribe on the existing client instead of reconnecting."""
        adapter._cfg = MqttAdapterConfig(host="localhost")
        client = _make_mock_aiomqtt_client(None)
        adapter._client = client
        kept = make_binding({"topic": "kept"}, direction="SOURCE")
        adapter._topic_map = {"old": [make_binding({"topic": "old"}, direction="SOURCE")], "kept": [kept]}
        adapter._subscribed = {"old", "kept"}
        adapter._bindings = [
            kept,
            make_binding({"topic": "new"}, direction="BOTH"),
            make_binding({"topic": "out"}, direction="DEST"),
        ]

        await adapter._on_bindings_reloaded()
        # The reload only signals the session's resubscribe worker, which runs the sync.
        client.subscribe.assert_not_awaited()
        assert adapter._resync_subscriptions.is_set()
        await adapter._sync_subscriptions(client)

        client.unsubscribe.assert_awaited_once_with("old")
        client.subscribe.assert_awaited_once_with("new")
        assert adapter._subscribed == {"kept", "new"}

    @pytest.mark.asyncio
    async def test_reload_does_not_wait_for_the_broker(self, adapter):
        """A binding save returns while SUBACK is still outstanding (review on PR #1498)."""
        adapter._cfg = MqttAdapterConfig(host="localhost")
        client = _make_mock_aiomqtt_client(None)
        client.subscribe.side_effect = asyncio.Event().wait
        adapter._client = client
        adapter._bindings = [make_binding({"topic": "new"}, direction="SOURCE")]

        await asyncio.wait_for(adapter._on_bindings_reloaded(), 0.5)

        client.subscribe.assert_not_awaited()
        assert adapter._resync_subscriptions.is_set()

    @pytest.mark.asyncio
    async def test_only_dest_bindings_subscribe_nothing(self, adapter):
        adapter._cfg = MqttAdapterConfig(host="localhost")
        adapter._bindings = [make_binding({"topic": "t"}, direction="DEST")]

        await adapter._on_bindings_reloaded()

        assert adapter._topic_map == {}

    @pytest.mark.asyncio
    async def test_multiple_bindings_same_topic_are_grouped(self, adapter):
        adapter._cfg = MqttAdapterConfig(host="localhost")
        b1 = make_binding({"topic": "t"}, direction="SOURCE")
        b2 = make_binding({"topic": "t"}, direction="BOTH")
        adapter._bindings = [b1, b2]

        with mock.patch.object(asyncio, "create_task", side_effect=_mock_create_task):
            await adapter._on_bindings_reloaded()

        assert len(adapter._topic_map["t"]) == 2


# ---------------------------------------------------------------------------
# _on_message -- formula application
# ---------------------------------------------------------------------------


class TestOnMessageFormula:
    @pytest.mark.asyncio
    async def test_formula_applied_to_numeric_value(self, adapter, mock_bus):
        binding = make_binding(
            {"topic": "t", "source_data_type": "float"},
            value_formula="x * 2",
        )
        adapter._topic_map["t"] = [binding]
        await adapter._on_message("t", b"5.0")

        event = mock_bus.publish.call_args[0][0]
        assert event.value == pytest.approx(10.0)

    @pytest.mark.asyncio
    async def test_formula_skipped_when_value_is_none(self, adapter, mock_bus):
        binding = make_binding({"topic": "t"}, value_formula="x * 2")
        adapter._topic_map["t"] = [binding]

        with mock.patch("obs.adapters.mqtt.adapter.apply_source_type", return_value=None):
            await adapter._on_message("t", b"5.0")

        event = mock_bus.publish.call_args[0][0]
        assert event.value is None


# ---------------------------------------------------------------------------
# _on_message -- exception handling in binding processing
# ---------------------------------------------------------------------------


class TestOnMessageExceptionHandling:
    @pytest.mark.asyncio
    async def test_exception_in_binding_processing_is_caught(self, adapter, mock_bus):
        bad = mock.MagicMock()
        bad.config = None  # MqttBindingConfig(**None) raises TypeError
        bad.value_formula = None
        bad.value_map = None
        adapter._topic_map["t"] = [bad]

        # Exception is caught; event is still published using the raw auto_value fallback.
        await adapter._on_message("t", b"data")

        assert mock_bus.publish.called
        event = mock_bus.publish.call_args[0][0]
        assert event.value == "data"  # json.loads("data") fails -> raw string


# ---------------------------------------------------------------------------
# write() -- exception handling
# ---------------------------------------------------------------------------


class TestWriteExceptionHandling:
    @pytest.mark.asyncio
    async def test_write_exception_is_caught(self, adapter):
        bad = make_binding({})  # missing topic -> Pydantic ValidationError

        await adapter.write(bad, "value")

        assert adapter._publish_queue.empty()


# ---------------------------------------------------------------------------
# _connection_loop — one client for publish and subscribe (#1265)
# ---------------------------------------------------------------------------


def _make_mock_aiomqtt_client(messages_gen):
    """Build an async-context-manager mock for aiomqtt.Client."""
    client = mock.AsyncMock()
    client.__aenter__ = mock.AsyncMock(return_value=client)
    client.__aexit__ = mock.AsyncMock(return_value=None)
    client.subscribe = mock.AsyncMock()
    client.unsubscribe = mock.AsyncMock()
    client.publish = mock.AsyncMock()
    client.messages = messages_gen
    return client


async def _blocking_messages(*messages):
    for message in messages:
        yield message
    await asyncio.Event().wait()  # block until the task is cancelled


def _message(topic: str, payload: bytes):
    msg = mock.MagicMock()
    msg.topic.__str__ = lambda self: topic
    msg.payload = payload
    return msg


async def _cancel(task: asyncio.Task) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def _ready(adapter: MqttAdapter, client_id: str = "obs-mqtt-test") -> None:
    adapter._cfg = MqttAdapterConfig(host="broker.test", username="user", password="pw")
    adapter._client_id = client_id
    adapter._tls_context = None


class TestConnectionLoop:
    @pytest.mark.asyncio
    async def test_one_client_publishes_and_receives(self, adapter, mock_bus):
        """Publish and subscribe share one client and one client ID (#1265)."""
        _ready(adapter)
        _add_binding(adapter, "in")
        published = asyncio.Event()
        received = asyncio.Event()
        original = adapter._on_message

        async def tracking(topic, payload):
            await original(topic, payload)
            received.set()

        adapter._on_message = tracking
        client = _make_mock_aiomqtt_client(_blocking_messages(_message("in", b"42")))
        client.publish.side_effect = lambda *a, **k: published.set()
        mock_aiomqtt = mock.MagicMock()
        mock_aiomqtt.Client.return_value = client
        await adapter._publish_queue.put(("out", "on", True))

        with mock.patch.dict("sys.modules", {"aiomqtt": mock_aiomqtt}):
            task = asyncio.create_task(adapter._connection_loop())
            await asyncio.wait_for(asyncio.gather(published.wait(), received.wait()), timeout=2.0)
            assert adapter.connected is True
            assert adapter._client is client
            await _cancel(task)

        mock_aiomqtt.Client.assert_called_once()
        assert mock_aiomqtt.Client.call_args.kwargs["identifier"] == "obs-mqtt-test"
        assert mock_aiomqtt.Client.call_args.kwargs["username"] == "user"
        client.subscribe.assert_awaited_once_with("in")
        client.publish.assert_awaited_once_with("out", "on", retain=True)
        assert mock_bus.publish.called
        assert adapter._client is None
        assert adapter._subscribed == set()
        assert adapter._pending_publish is None

    @pytest.mark.asyncio
    async def test_reconnects_on_connection_error(self, adapter, mock_bus):
        _ready(adapter)
        attempt = 0

        class FailingCM:
            async def __aenter__(self_cm):
                nonlocal attempt
                attempt += 1
                if attempt >= 3:
                    raise asyncio.CancelledError()
                raise ConnectionRefusedError("broker down")

            async def __aexit__(self_cm, *args):
                pass

        mock_aiomqtt = mock.MagicMock()
        mock_aiomqtt.Client.return_value = FailingCM()

        with (
            mock.patch.dict("sys.modules", {"aiomqtt": mock_aiomqtt}),
            mock.patch("asyncio.sleep", new_callable=mock.AsyncMock),
            pytest.raises(asyncio.CancelledError),
        ):
            await adapter._connection_loop()

        assert attempt == 3
        assert adapter.connected is False

    @pytest.mark.asyncio
    async def test_lost_connection_without_traffic_reconnects_and_resubscribes(self, adapter, mock_bus):
        """The receive side notices a dropped connection even when nothing is published."""
        _ready(adapter)
        _add_binding(adapter, "in")

        async def dropped():
            raise RuntimeError("Disconnected during message iteration")
            yield  # pragma: no cover — makes this an async generator

        first = _make_mock_aiomqtt_client(dropped())
        second = _make_mock_aiomqtt_client(_blocking_messages())
        resubscribed = asyncio.Event()
        second.subscribe.side_effect = lambda *a, **k: resubscribed.set()
        mock_aiomqtt = mock.MagicMock()
        mock_aiomqtt.Client.side_effect = [first, second]

        with mock.patch.dict("sys.modules", {"aiomqtt": mock_aiomqtt}), mock.patch("asyncio.sleep", new_callable=mock.AsyncMock):
            task = asyncio.create_task(adapter._connection_loop())
            await asyncio.wait_for(resubscribed.wait(), timeout=2.0)
            await _cancel(task)

        first.subscribe.assert_awaited_once_with("in")
        second.subscribe.assert_awaited_once_with("in")

    @pytest.mark.asyncio
    async def test_failed_publish_is_retried_after_reconnect(self, adapter, mock_bus):
        _ready(adapter)
        first = _make_mock_aiomqtt_client(_blocking_messages())
        first.publish.side_effect = RuntimeError("socket closed")
        second = _make_mock_aiomqtt_client(_blocking_messages())
        delivered = asyncio.Event()
        second.publish.side_effect = lambda *a, **k: delivered.set()
        mock_aiomqtt = mock.MagicMock()
        mock_aiomqtt.Client.side_effect = [first, second]
        await adapter._publish_queue.put(("out", "1", False))

        with mock.patch.dict("sys.modules", {"aiomqtt": mock_aiomqtt}), mock.patch("asyncio.sleep", new_callable=mock.AsyncMock):
            task = asyncio.create_task(adapter._connection_loop())
            await asyncio.wait_for(delivered.wait(), timeout=2.0)
            await _cancel(task)

        first.publish.assert_awaited_once_with("out", "1", retain=False)
        second.publish.assert_awaited_once_with("out", "1", retain=False)
        assert adapter._pending_publish is None
        assert adapter._publish_queue.empty()

    @pytest.mark.asyncio
    async def test_ending_message_stream_ends_the_session(self, adapter, mock_bus):
        _ready(adapter)

        async def finished():
            return
            yield  # pragma: no cover — makes this an async generator

        client = _make_mock_aiomqtt_client(finished())
        mock_aiomqtt = mock.MagicMock()
        mock_aiomqtt.Client.return_value = client
        slept = asyncio.Event()

        async def fake_sleep(_seconds):
            slept.set()
            raise asyncio.CancelledError()

        with (
            mock.patch.dict("sys.modules", {"aiomqtt": mock_aiomqtt}),
            mock.patch("asyncio.sleep", side_effect=fake_sleep),
            pytest.raises(asyncio.CancelledError),
        ):
            await adapter._connection_loop()

        assert slept.is_set()
        assert adapter.connected is False
        assert adapter._client is None

    @pytest.mark.asyncio
    async def test_failing_initial_subscribe_is_retried_on_the_same_connection(self, adapter, mock_bus):
        """A failed first SUBSCRIBE keeps the session: publishing goes on, the subscribe is retried."""
        _ready(adapter)
        _add_binding(adapter, "in")
        client = _make_mock_aiomqtt_client(_blocking_messages())
        client.subscribe.side_effect = [RuntimeError("Operation timed out"), None]
        mock_aiomqtt = mock.MagicMock()
        mock_aiomqtt.Client.return_value = client
        real_sleep = asyncio.sleep

        async def fast(_seconds):
            await real_sleep(0)

        with (
            mock.patch.dict("sys.modules", {"aiomqtt": mock_aiomqtt}),
            mock.patch("obs.adapters.mqtt.adapter.asyncio.sleep", side_effect=fast),
        ):
            task = asyncio.create_task(adapter._connection_loop())
            try:
                async with asyncio.timeout(1):
                    while adapter._subscribed != {"in"}:
                        await real_sleep(0)
            finally:
                await _cancel(task)

        assert client.subscribe.await_count == 2
        mock_aiomqtt.Client.assert_called_once()


# ---------------------------------------------------------------------------
# _on_message — own MQTT alias (#1556)
# ---------------------------------------------------------------------------


class TestOnMessageOwnAlias:
    """A binding reading its own DataPoint's alias would loop OBS's publications back."""

    @staticmethod
    def _registry(binding, alias):
        from types import SimpleNamespace

        points = {binding.datapoint_id: SimpleNamespace(mqtt_alias=alias)}
        return SimpleNamespace(get=points.get)

    @pytest.fixture
    def on_system_broker(self, adapter):
        """The adapter connects to the broker OBS publishes its aliases to."""
        adapter._cfg = MqttAdapterConfig(host="localhost", port=1883)
        with mock.patch("obs.adapters.mqtt.adapter.is_system_broker", return_value=True) as check:
            yield check

    @pytest.mark.asyncio
    async def test_message_on_own_alias_is_skipped(self, adapter, mock_bus, on_system_broker):
        binding = _add_binding(adapter, "test/status")
        with mock.patch("obs.core.registry.get_registry", return_value=self._registry(binding, "test/status")):
            await adapter._on_message("test/status", b'{"v": "online", "q": "good"}')

        mock_bus.publish.assert_not_called()
        on_system_broker.assert_called_once_with("localhost", 1883)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("system_broker", [False, None], ids=["other-broker", "no-system-client"])
    async def test_alias_topic_of_an_independent_broker_is_delivered(self, adapter, mock_bus, system_broker):
        """Review on PR #1558: the same topic on another broker never carries OBS's publications."""
        binding = _add_binding(adapter, "test/status")
        adapter._cfg = MqttAdapterConfig(host="broker-b", port=1883)
        with (
            mock.patch("obs.adapters.mqtt.adapter.is_system_broker", return_value=system_broker),
            mock.patch("obs.core.registry.get_registry", return_value=self._registry(binding, "test/status")),
        ):
            await adapter._on_message("test/status", b"online")

        assert mock_bus.publish.call_args[0][0].value == "online"

    @pytest.mark.asyncio
    async def test_unconnected_adapter_does_not_check_the_alias(self, adapter, mock_bus):
        binding = _add_binding(adapter, "test/status")
        with mock.patch("obs.core.registry.get_registry", return_value=self._registry(binding, "test/status")) as registry:
            await adapter._on_message("test/status", b"online")

        registry.assert_not_called()
        mock_bus.publish.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("alias", ["test/other", None])
    async def test_message_on_another_topic_than_the_alias_is_delivered(self, adapter, mock_bus, on_system_broker, alias):
        binding = _add_binding(adapter, "test/status")
        with mock.patch("obs.core.registry.get_registry", return_value=self._registry(binding, alias)):
            await adapter._on_message("test/status", b"online")

        assert mock_bus.publish.call_args[0][0].value == "online"

    @pytest.mark.asyncio
    async def test_binding_of_an_unknown_datapoint_is_delivered(self, adapter, mock_bus, on_system_broker):
        from types import SimpleNamespace

        _add_binding(adapter, "test/status")
        with mock.patch("obs.core.registry.get_registry", return_value=SimpleNamespace(get=lambda _id: None)):
            await adapter._on_message("test/status", b"online")

        mock_bus.publish.assert_called_once()

    @pytest.mark.asyncio
    async def test_without_registry_the_message_is_delivered(self, adapter, mock_bus, on_system_broker):
        _add_binding(adapter, "test/status")
        with mock.patch("obs.core.registry.get_registry", side_effect=RuntimeError("not initialized")):
            await adapter._on_message("test/status", b"online")

        mock_bus.publish.assert_called_once()

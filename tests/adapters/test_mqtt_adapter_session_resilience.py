"""One MQTT session for publish and subscribe (#1265): one unusable message or
topic must not stall the other direction, and a failed live subscription change
is retried on the same connection.

Paho validates topics as in production; only the broker transport is replaced.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiomqtt
import pytest
from paho.mqtt.client import CallbackAPIVersion, Client

from obs.adapters.mqtt.adapter import MqttAdapter
from tests.adapters.conftest import make_binding


@pytest.fixture
def session(monkeypatch):
    send = AsyncMock()
    subscribe = AsyncMock()
    paho = Client(CallbackAPIVersion.VERSION2)
    published = asyncio.Event()
    subscribed = asyncio.Event()
    rejected = asyncio.Event()
    sleep = asyncio.sleep

    async def fast_backoff(seconds):
        await sleep(0.01 if seconds == 5 else seconds)

    async def publish(topic, payload, *, retain):
        try:
            paho.publish(topic, payload, retain=retain)
        except ValueError:
            rejected.set()
            raise
        await send(topic, payload)
        published.set()

    async def add(topic):
        paho.subscribe(topic)
        await subscribe(topic)
        subscribed.set()

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        @property
        async def messages(self):
            await asyncio.Event().wait()
            for message in ():
                yield message

        subscribe = staticmethod(add)

    Session.publish = staticmethod(publish)
    monkeypatch.setattr(aiomqtt, "Client", lambda **kwargs: Session())
    monkeypatch.setattr("obs.adapters.mqtt.adapter.asyncio.sleep", fast_backoff)

    @asynccontextmanager
    async def running():
        adapter = MqttAdapter(event_bus=AsyncMock(), config={})
        await adapter.connect()
        try:
            yield adapter
        finally:
            await adapter.disconnect()

    return running, send, subscribe, published, subscribed, rejected


async def _connected(adapter: MqttAdapter) -> None:
    while not adapter.connected:
        await asyncio.sleep(0)


async def _until(predicate) -> None:
    while not predicate():
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_valid_output_follows_rejected_publish(session):
    running, send, _, published, _, rejected = session
    invalid = make_binding({"topic": "out/+"}, direction="DEST")
    valid = make_binding({"topic": "out/value"}, direction="DEST")
    async with running() as adapter:
        await adapter.reload_bindings([invalid, valid])
        await adapter.write(invalid, 1)
        await adapter.write(valid, 2)
        await asyncio.wait_for(rejected.wait(), 1)
        await asyncio.wait_for(published.wait(), 0.25)
        send.assert_awaited_once_with("out/value", "2")
        # the rejected message is gone, not retried
        assert adapter._pending_publish is None


@pytest.mark.asyncio
async def test_invalid_input_binding_does_not_block_valid_output(session):
    running, send, _, published, _, _ = session
    source = make_binding({"topic": ""}, direction="SOURCE")
    dest = make_binding({"topic": "out/value"}, direction="DEST")
    async with running() as adapter:
        await adapter.reload_bindings([source, dest])
        await adapter.write(dest, 2)
        await asyncio.wait_for(published.wait(), 0.25)
        send.assert_awaited_once_with("out/value", "2")
        assert adapter._subscribed == set()


@pytest.mark.asyncio
async def test_live_reload_retries_transient_subscribe_timeout(session):
    running, _, subscribe, _, subscribed, _ = session
    subscribe.side_effect = [aiomqtt.MqttError("Operation timed out"), None]
    source = make_binding({"topic": "sensor/value"}, direction="SOURCE")

    async with running() as adapter:
        await asyncio.wait_for(_connected(adapter), 1)
        await adapter.reload_bindings([source])
        await asyncio.wait_for(subscribed.wait(), 0.25)
        assert subscribe.await_count == 2
        assert adapter._subscribed == {"sensor/value"}


@pytest.mark.asyncio
async def test_live_reload_keeps_retrying_until_the_subscribe_succeeds(session):
    running, _, subscribe, _, subscribed, _ = session
    subscribe.side_effect = [aiomqtt.MqttError("Operation timed out"), aiomqtt.MqttError("Operation timed out"), None]
    source = make_binding({"topic": "sensor/value"}, direction="SOURCE")

    async with running() as adapter:
        await asyncio.wait_for(_connected(adapter), 1)
        await adapter.reload_bindings([source])
        await asyncio.wait_for(subscribed.wait(), 0.5)
        assert subscribe.await_count == 3
        assert not adapter._resync_subscriptions.is_set()


# ── Review findings on PR #1498 ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_new_binding_gets_retained_value_from_already_subscribed_topic(monkeypatch):
    """A second binding on a subscribed topic triggers a new SUBSCRIBE, so the
    broker resends the retained message instead of leaving the binding empty."""
    topic = "sensor/state"
    first = make_binding({"topic": topic}, direction="SOURCE")
    second = make_binding({"topic": topic}, direction="SOURCE")
    events = asyncio.Queue()
    bus = AsyncMock()
    bus.publish.side_effect = events.put

    class BrokerSession:
        def __init__(self):
            self.inbox = asyncio.Queue()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def subscribe(self, name):
            assert name == topic
            await self.inbox.put(SimpleNamespace(topic=name, payload=b"23", retain=True))

        @property
        async def messages(self):
            while True:
                yield await self.inbox.get()

    async def value_for(binding):
        async with asyncio.timeout(0.5):
            while True:
                event = await events.get()
                if getattr(event, "datapoint_id", None) == binding.datapoint_id:
                    return event.value

    monkeypatch.setattr(aiomqtt, "Client", lambda **_: BrokerSession())
    adapter = MqttAdapter(event_bus=bus, config={})
    await adapter.connect()
    try:
        await adapter.reload_bindings([first])
        assert await value_for(first) == 23
        await adapter.reload_bindings([first, second])
        assert await value_for(second) == 23
        # an unchanged binding set does not subscribe again
        assert adapter._refresh_topics == set()
        await adapter.reload_bindings([first, second])
        assert adapter._refresh_topics == set()
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_subscribe_timeout_on_connect_does_not_block_publishing(monkeypatch):
    source = make_binding({"topic": "in/value"}, direction="SOURCE")
    dest = make_binding({"topic": "out/value"}, direction="DEST")
    entered = asyncio.Event()
    release_connection = asyncio.Event()
    subscribed = asyncio.Event()
    sent = asyncio.Event()

    class BrokerSession:
        async def __aenter__(self):
            entered.set()
            await release_connection.wait()
            return self

        async def __aexit__(self, *_):
            pass

        async def subscribe(self, topic):
            assert topic == "in/value"
            subscribed.set()
            raise aiomqtt.MqttError("Operation timed out")

        async def publish(self, topic, payload, *, retain):
            assert (topic, payload) == ("out/value", "42")
            sent.set()

        @property
        async def messages(self):
            await asyncio.Event().wait()
            if False:
                yield

    monkeypatch.setattr(aiomqtt, "Client", lambda **_: BrokerSession())
    adapter = MqttAdapter(event_bus=AsyncMock(), config={})
    await adapter.connect()
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await adapter.reload_bindings([source, dest])
        await adapter.write(dest, 42)
        release_connection.set()
        await asyncio.wait_for(subscribed.wait(), 1)
        await asyncio.wait_for(sent.wait(), 0.5)
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_rejected_topic_is_not_refreshed_again(session):
    """A topic Paho rejects drops out of the refresh set as well."""
    running, _, _, _, _, _ = session
    async with running() as adapter:
        await asyncio.wait_for(_connected(adapter), 1)
        adapter._refresh_topics.add("")
        await adapter.reload_bindings([make_binding({"topic": ""}, direction="SOURCE")])
        await asyncio.wait_for(_until(lambda: adapter._refresh_topics == set()), 1)
        assert adapter._subscribed == set()


@pytest.mark.asyncio
async def test_binding_added_during_retained_refresh_gets_value(monkeypatch):
    """A refresh requested while an earlier one awaits SUBACK is not discarded."""
    from types import SimpleNamespace

    topic = "sensor/state"
    bindings = [make_binding({"topic": topic}, direction="SOURCE") for _ in range(3)]
    events = asyncio.Queue()
    bus = AsyncMock()
    bus.publish.side_effect = events.put
    second_subscribe = asyncio.Event()
    ack = asyncio.Event()
    subscribe_count = 0

    class Session:
        def __init__(self):
            self.inbox = asyncio.Queue()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def subscribe(self, name):
            nonlocal subscribe_count
            subscribe_count += 1
            await self.inbox.put(SimpleNamespace(topic=name, payload=b"23", retain=True))
            if subscribe_count == 2:
                await asyncio.sleep(0)
                second_subscribe.set()
                await ack.wait()

        @property
        async def messages(self):
            while True:
                yield await self.inbox.get()

    async def value_for(binding):
        async with asyncio.timeout(0.5):
            while True:
                event = await events.get()
                if getattr(event, "binding_id", None) == binding.id:
                    return event.value

    monkeypatch.setattr(aiomqtt, "Client", lambda **_: Session())
    adapter = MqttAdapter(event_bus=bus, config={})
    await adapter.connect()
    reloads = []
    try:
        await adapter.reload_bindings(bindings[:1])
        assert await value_for(bindings[0]) == 23
        reloads.append(asyncio.create_task(adapter.reload_bindings(bindings[:2])))
        await asyncio.wait_for(second_subscribe.wait(), 1)
        reloads.append(asyncio.create_task(adapter.reload_bindings(bindings)))
        await asyncio.sleep(0)
        assert adapter.get_bindings() == bindings
        ack.set()
        await asyncio.wait_for(asyncio.gather(*reloads), 1)
        assert await value_for(bindings[2]) == 23
    finally:
        ack.set()
        await asyncio.gather(*reloads, return_exceptions=True)
        await adapter.disconnect()


@pytest.mark.parametrize("marked", [True, False])
@pytest.mark.asyncio
async def test_failed_subscribe_requeues_only_a_consumed_refresh(marked):
    """A transient SUBSCRIBE failure puts a consumed refresh marker back for the retry."""
    adapter = MqttAdapter(event_bus=AsyncMock(), config={})
    adapter._topic_map = {"sensor/state": [make_binding({"topic": "sensor/state"}, direction="SOURCE")]}
    adapter._subscribed = {"sensor/state"} if marked else set()
    adapter._refresh_topics = {"sensor/state"} if marked else set()
    client = AsyncMock()
    client.subscribe.side_effect = aiomqtt.MqttError("Operation timed out")

    with pytest.raises(aiomqtt.MqttError):
        await adapter._sync_subscriptions(client)

    assert adapter._refresh_topics == ({"sensor/state"} if marked else set())
    assert adapter._subscribed == ({"sensor/state"} if marked else set())

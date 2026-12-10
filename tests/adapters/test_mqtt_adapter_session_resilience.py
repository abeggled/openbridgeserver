"""One MQTT session for publish and subscribe (#1265): one unusable message or
topic must not stall the other direction, and a failed live subscription change
is retried on the same connection.

Paho validates topics as in production; only the broker transport is replaced.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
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

"""A binding save does not wait for the MQTT broker's acknowledgements (review on PR #1498).

The Admin GUI gives up on a request after 15 s. Changing the topic of an MQTT source
binding must return before that even when UNSUBACK and SUBACK take 8 s each: the
session's resubscribe worker awaits the broker, not the API request.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from unittest.mock import AsyncMock

import aiomqtt

from obs.adapters import registry as adapter_registry
from obs.adapters.mqtt.adapter import MqttAdapter
from obs.api.v1 import bindings as bindings_api
from obs.models.binding import AdapterBindingCreate, AdapterBindingUpdate
from tests.unit.test_bindings_authz import (  # noqa: F401 - db is a fixture
    _insert_datapoint,
    _insert_instance,
    _insert_tree_and_nodes,
    _principal,
    db,
)
from tests.unit.test_datapoints_binding_race import _dp, _RegistryStub


async def test_mqtt_binding_edit_returns_within_admin_deadline(monkeypatch, db):  # noqa: F811
    dp = _dp(str(uuid.uuid4()))
    instance_id = uuid.uuid4()
    await _insert_tree_and_nodes(db)
    await _insert_datapoint(db, dp.id, "allowed-room")
    await _insert_instance(db, instance_id, "MQTT")
    monkeypatch.setattr(bindings_api, "get_registry", lambda: _RegistryStub(dp))
    principal = _principal("admin", is_admin=True)
    connected = asyncio.Event()
    old_subscribed = asyncio.Event()
    operations = []

    class BrokerSession:
        async def __aenter__(self):
            connected.set()
            return self

        async def __aexit__(self, *_):
            pass

        async def subscribe(self, topic):
            if topic == "sensor/old":
                old_subscribed.set()
                return
            operations.append(("subscribe", topic))
            await asyncio.sleep(8)

        async def unsubscribe(self, topic):
            operations.append(("unsubscribe", topic))
            await asyncio.sleep(8)

        @property
        async def messages(self):
            while True:
                yield await asyncio.Future()

    monkeypatch.setattr(aiomqtt, "Client", lambda **kwargs: BrokerSession())
    adapter = MqttAdapter(event_bus=AsyncMock(), config={})
    monkeypatch.setitem(adapter_registry._instances, str(instance_id), adapter)

    await adapter.connect()
    try:
        await asyncio.wait_for(connected.wait(), 1)
        created = await bindings_api.create_binding(
            dp.id,
            AdapterBindingCreate(adapter_instance_id=instance_id, direction="SOURCE", config={"topic": "sensor/old"}),
            _user=principal,
            db=db,
        )
        await asyncio.wait_for(old_subscribed.wait(), 1)

        save = asyncio.create_task(
            bindings_api.update_binding(
                dp.id,
                created.id,
                AdapterBindingUpdate(config={"topic": "sensor/new"}),
                _user=principal,
                db=db,
            )
        )
        done, _ = await asyncio.wait({save}, timeout=15)
        row = await db.fetchone("SELECT config FROM adapter_bindings WHERE id=?", (str(created.id),))
        stored_topic = json.loads(row["config"])["topic"]
        result = await asyncio.wait_for(save, 4)
        assert result.config["topic"] == "sensor/new"
        assert stored_topic == "sensor/new"
        assert save in done, (
            f"No save response at the GUI's 15 s deadline despite the committed topic {stored_topic!r}. Broker operations: {operations}"
        )
    finally:
        await adapter.disconnect()

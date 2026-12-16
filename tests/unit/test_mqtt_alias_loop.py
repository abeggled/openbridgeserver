"""A DataPoint's MQTT alias read back by an MQTT binding loops without end (#1556).

OBS publishes every value change on the alias as ``{"v": …, "u": …, "t": …, "q": …}``.
An MQTT binding reading that topic delivered it back as a new dict value, which OBS
published again one level deeper. These tests cover the guards on every stage:
saving the configuration, storing a value of another type, restoring it at start-up
and serving a value too deep to serialize.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from obs.api.v1.datapoints import DataPointOut, ValueOut
from obs.api.v1.mqtt_alias import (
    CONFLICT_CODE,
    AliasConflict,
    conflict_error,
    find_alias_read_by_binding,
    find_binding_reading_alias,
    instance_on_system_broker,
    topic_filter_matches,
)
from obs.core import mqtt_client
from obs.core.event_bus import DataValueEvent
from obs.core.json import MAX_SERIALIZED_NESTING, exceeds_nesting
from obs.core.registry import DataPointRegistry
from obs.db.database import Database
from obs.models.datapoint import DataPointCreate


def _nested(depth: int, leaf: object = "online") -> object:
    value = leaf
    for _ in range(depth):
        value = {"v": value}
    return value


# ---------------------------------------------------------------------------
# MQTT topic filter matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("topic_filter", "topic", "expected"),
    [
        ("test/status", "test/status", True),
        ("test/status", "test/other", False),
        ("test/+", "test/status", True),
        ("+/status", "test/status", True),
        ("test/+", "test/status/x", False),
        ("test/#", "test/status/x", True),
        ("test/#", "test", True),
        ("#", "test/status", True),
        ("test/status/x", "test/status", False),
        ("test", "test/status", False),
        ("#", "$SYS/broker", False),
        ("+/broker", "$SYS/broker", False),
        ("$SYS/#", "$SYS/broker", True),
    ],
)
def test_topic_filter_matches(topic_filter, topic, expected):
    assert topic_filter_matches(topic_filter, topic) is expected


# ---------------------------------------------------------------------------
# Lookups behind the 422
# ---------------------------------------------------------------------------


class _Db:
    def __init__(self, rows):
        self.rows = rows
        self.query = None

    async def fetchall(self, sql, params):
        self.query = (sql, params)
        return self.rows


def _registry(*points):
    by_id = {p.id: p for p in points}
    return SimpleNamespace(get=by_id.get, all=lambda: list(points))


def _dp(name="Status", alias=None):
    return SimpleNamespace(id=uuid.uuid4(), name=name, mqtt_alias=alias)


@pytest.mark.asyncio
async def test_alias_read_by_a_binding_is_found_with_its_datapoint():
    reader = _dp("Vaillant Status")
    db = _Db(
        [
            {"datapoint_id": str(uuid.uuid4()), "config": json.dumps({"topic": "other/topic"}), "instance_config": None},
            {"datapoint_id": str(reader.id), "config": json.dumps({"topic": "vaillant/+"}), "instance_config": None},
        ]
    )

    conflict = await find_binding_reading_alias(db, _registry(reader), "vaillant/status")

    assert conflict == AliasConflict(alias="vaillant/status", topic="vaillant/+", datapoint_id=reader.id, datapoint_name="Vaillant Status")
    assert db.query[1] == ("MQTT", "SOURCE", "BOTH")
    assert "b.enabled=1" in db.query[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("config", ["not json", json.dumps(["topic"]), json.dumps({"topic": ""}), json.dumps({"topic": 5}), None])
async def test_bindings_without_a_usable_topic_are_no_conflict(config):
    db = _Db([{"datapoint_id": str(uuid.uuid4()), "config": config, "instance_config": None}])

    assert await find_binding_reading_alias(db, _registry(), "vaillant/status") is None


@pytest.mark.asyncio
async def test_conflict_of_a_vanished_datapoint_names_its_id():
    dp_id = uuid.uuid4()
    db = _Db([{"datapoint_id": str(dp_id), "config": {"topic": "vaillant/status"}, "instance_config": None}])

    conflict = await find_binding_reading_alias(db, _registry(), "vaillant/status")

    assert conflict.datapoint_name == str(dp_id)


def test_binding_reading_an_alias_is_found():
    other = _dp("Without alias")
    aliased = _dp("Aussentemperatur", alias="vaillant/aussentemperatur")
    registry = _registry(other, aliased)

    conflict = find_alias_read_by_binding(registry, "MQTT", "BOTH", {"topic": "vaillant/#"})

    assert conflict == AliasConflict(
        alias="vaillant/aussentemperatur", topic="vaillant/#", datapoint_id=aliased.id, datapoint_name="Aussentemperatur"
    )


@pytest.mark.parametrize(
    ("adapter_type", "direction", "config"),
    [
        ("KNX", "SOURCE", {"topic": "vaillant/status"}),
        ("MQTT", "DEST", {"topic": "vaillant/status"}),
        ("MQTT", "SOURCE", {"topic": ""}),
        ("MQTT", "SOURCE", {"topic": "vaillant/other"}),
    ],
    ids=["other-adapter", "write-only", "no-topic", "other-topic"],
)
def test_bindings_not_reading_an_alias_are_no_conflict(adapter_type, direction, config):
    registry = _registry(_dp(alias="vaillant/status"))

    assert find_alias_read_by_binding(registry, adapter_type, direction, config) is None


# ---------------------------------------------------------------------------
# Only the broker OBS publishes aliases to (review on PR #1558)
# ---------------------------------------------------------------------------


@pytest.fixture
def system_broker(monkeypatch):
    monkeypatch.setattr(mqtt_client, "_mqtt", mqtt_client.MqttClient("localhost", 1883))


@pytest.fixture
def no_system_broker(monkeypatch):
    monkeypatch.setattr(mqtt_client, "_mqtt", None)


@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [
        ("localhost", 1883, True),
        ("127.0.0.1", "1883", True),
        (" LOCALHOST ", 1883, True),
        ("[::1]", 1883, True),
        ("localhost", 1884, False),
        ("broker-b", 1883, False),
        (None, 1883, False),
    ],
)
def test_is_system_broker_compares_host_and_port(system_broker, host, port, expected):
    assert mqtt_client.is_system_broker(host, port) is expected


def test_is_system_broker_is_unknown_without_mqtt_client(no_system_broker):
    assert mqtt_client.is_system_broker("localhost", 1883) is None


@pytest.mark.parametrize(
    ("instance_config", "expected"),
    [
        (json.dumps({"host": "localhost", "port": 1883}), True),
        ({"host": "127.0.0.1"}, True),
        ({}, True),
        ({"host": "broker-b", "port": 1883}, False),
        (json.dumps({"host": "localhost", "port": 1884}), False),
        (None, True),
        ("not json", True),
    ],
    ids=["same-json", "loopback-default-port", "defaults", "other-host", "other-port", "missing", "unreadable"],
)
def test_instance_on_system_broker(system_broker, instance_config, expected):
    assert instance_on_system_broker(instance_config) is expected


def test_instance_counts_as_system_broker_without_mqtt_client(no_system_broker):
    assert instance_on_system_broker({"host": "broker-b"}) is True


@pytest.mark.asyncio
async def test_binding_on_an_independent_broker_is_no_alias_conflict(system_broker):
    reader = _dp("Broker B")
    db = _Db([{"datapoint_id": str(reader.id), "config": {"topic": "vaillant/status"}, "instance_config": {"host": "broker-b"}}])

    assert await find_binding_reading_alias(db, _registry(reader), "vaillant/status") is None


def test_binding_for_an_independent_broker_reads_no_alias(system_broker):
    registry = _registry(_dp(alias="vaillant/status"))

    assert find_alias_read_by_binding(registry, "MQTT", "SOURCE", {"topic": "vaillant/status"}, {"host": "broker-b"}) is None
    assert find_alias_read_by_binding(registry, "MQTT", "SOURCE", {"topic": "vaillant/status"}, {"host": "localhost"}) is not None


def test_conflict_error_is_a_structured_422():
    dp_id = uuid.uuid4()
    error = conflict_error(AliasConflict(alias="a/b", topic="a/#", datapoint_id=dp_id, datapoint_name="Status"))

    assert isinstance(error, HTTPException)
    assert error.status_code == 422
    assert error.detail["code"] == CONFLICT_CODE
    assert error.detail["datapoint_id"] == str(dp_id)
    assert {"alias": "a/b", "topic": "a/#", "datapoint_name": "Status"}.items() <= error.detail.items()
    assert "a/b" in error.detail["message"]


# ---------------------------------------------------------------------------
# Registry: only values of the object's type are stored and published
# ---------------------------------------------------------------------------


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.connect()
    try:
        yield database
    finally:
        await database.disconnect()


@pytest.fixture
async def registry(db):
    reg = DataPointRegistry(db=db, mqtt_client=AsyncMock(), event_bus=AsyncMock())
    await reg.load_from_db()
    return reg


@pytest.mark.asyncio
async def test_value_of_another_type_is_not_stored_or_published_on_the_alias(registry):
    dp = await registry.create(DataPointCreate(name="Status", data_type="STRING", mqtt_alias="test/status", persist_value=True))
    await registry.handle_value_event(DataValueEvent(datapoint_id=dp.id, value="online", quality="good", source_adapter="MQTT"))
    registry._mqtt.publish_value.reset_mock()

    echo = {"v": "online", "u": None, "t": "2026-12-16T00:00:00+00:00", "q": "good"}
    await registry.handle_value_event(DataValueEvent(datapoint_id=dp.id, value=echo, quality="good", source_adapter="MQTT"))

    assert registry.get_value(dp.id).value == "online"
    registry._mqtt.publish_value.assert_not_awaited()
    row = await registry._db.fetchone("SELECT value FROM datapoint_last_values WHERE datapoint_id=?", (str(dp.id),))
    assert json.loads(row["value"]) == "online"


@pytest.mark.asyncio
async def test_value_without_a_value_still_updates_the_quality(registry):
    dp = await registry.create(DataPointCreate(name="Status", data_type="STRING"))

    await registry.handle_value_event(DataValueEvent(datapoint_id=dp.id, value=None, quality="bad", source_adapter="MQTT"))

    assert registry.get_value(dp.id).quality == "bad"
    registry._mqtt.publish_value.assert_awaited_once()


@pytest.mark.asyncio
async def test_unknown_type_still_takes_any_value(registry):
    dp = await registry.create(DataPointCreate(name="Raw", data_type="UNKNOWN"))

    await registry.handle_value_event(DataValueEvent(datapoint_id=dp.id, value={"a": 1}, quality="good", source_adapter="MQTT"))

    assert registry.get_value(dp.id).value == {"a": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (json.dumps({"v": {"v": "online"}}), None),
        ('{"v": ' * 5000 + '"x"' + "}" * 5000, None),
        (json.dumps("online"), "online"),
    ],
    ids=["dict-in-string", "nested-too-deep-to-parse", "string"],
)
async def test_persisted_value_of_another_type_is_dropped_at_start_up(db, registry, stored, expected):
    dp = await registry.create(DataPointCreate(name="Status", data_type="STRING", persist_value=True))
    await db.execute_and_commit(
        "INSERT INTO datapoint_last_values (datapoint_id, value, unit, ts) VALUES (?, ?, NULL, ?)",
        (str(dp.id), stored, "2026-12-16T00:00:00+00:00"),
    )
    reloaded = DataPointRegistry(db=db, mqtt_client=AsyncMock(), event_bus=AsyncMock())

    await reloaded.load_from_db()

    assert reloaded.get_value(dp.id).value == expected


# ---------------------------------------------------------------------------
# API serialization of values too deep to serialize
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("online", False),
        (_nested(MAX_SERIALIZED_NESTING), False),
        (_nested(MAX_SERIALIZED_NESTING + 1), True),
        ([[1, (2, 3)], {"a": [4]}], False),
    ],
    ids=["scalar", "at-limit", "beyond-limit", "mixed-containers"],
)
def test_exceeds_nesting(value, expected):
    assert exceeds_nesting(value) is expected


def test_exceeds_nesting_reports_a_cycle():
    cyclic: list = []
    cyclic.append(cyclic)

    assert exceeds_nesting(cyclic) is True


def test_exceeds_nesting_accepts_a_container_referenced_twice():
    """Review on PR #1558: a shared, acyclic container is no cycle."""
    item = {"label": "online"}
    shared = _nested(10)

    assert exceeds_nesting([item, item]) is False
    assert exceeds_nesting({"a": shared, "b": [shared, (shared,)]}) is False


def test_exceeds_nesting_walks_a_widely_shared_container_once():
    value: object = 0
    for _ in range(MAX_SERIALIZED_NESTING - 1):
        value = [value, value]  # 2**199 paths, but 199 distinct containers

    assert exceeds_nesting(value) is False
    assert exceeds_nesting([[value]]) is True


def test_exceeds_nesting_rechecks_a_shared_container_reached_deeper():
    shared = _nested(100)
    deep: object = shared
    for _ in range(MAX_SERIALIZED_NESTING - 100):
        deep = [deep]
    shallow_first = [shared, deep]

    assert exceeds_nesting(shallow_first) is True
    assert exceeds_nesting([deep, shared]) is True
    assert exceeds_nesting([shared, deep[0]]) is False


def _out(value):
    return DataPointOut(
        id=uuid.uuid4(),
        name="Status",
        data_type="UNKNOWN",
        unit=None,
        tags=[],
        mqtt_topic="dp/x/value",
        mqtt_alias=None,
        persist_value=True,
        record_history=False,
        created_at="2026-12-16T00:00:00+00:00",
        updated_at="2026-12-16T00:00:00+00:00",
        value=value,
    )


def test_datapoint_with_a_value_too_deep_to_serialize_stays_servable():
    body = json.loads(_out(_nested(1000)).model_dump_json())

    assert body["value"] is None
    assert body["name"] == "Status"


@pytest.mark.parametrize(("value", "expected"), [({"v": "online"}, {"v": "online"}), (b"\x01\xff", "01ff")])
def test_datapoint_values_within_the_limit_are_unchanged(value, expected):
    assert json.loads(_out(value).model_dump_json())["value"] == expected


@pytest.mark.parametrize(("value", "expected"), [(_nested(1000), None), ({"v": 1}, {"v": 1})], ids=["too-deep", "shallow"])
def test_value_endpoint_model_serializes_deep_values_as_none(value, expected):
    out = ValueOut(id=uuid.uuid4(), value=value, unit=None, quality="good", ts=None)

    assert json.loads(out.model_dump_json())["value"] == expected


@pytest.mark.parametrize(
    ("data_type", "value", "accepted"),
    [
        ("UNKNOWN", {"v": 1}, True),
        ("STRING", "online", True),
        ("STRING", {"v": "online"}, False),
        ("FLOAT", 1, True),
        ("FLOAT", True, False),
        ("INTEGER", 1.0, False),
    ],
)
def test_data_type_accepts_what_the_write_router_propagates(data_type, value, accepted):
    from obs.models.types import DataTypeRegistry

    assert DataTypeRegistry.get(data_type).accepts(value) is accepted


@pytest.mark.parametrize(
    ("old", "new", "was_enabled", "enabling", "expected"),
    [
        ({"host": "broker", "port": 1883}, {"host": "broker", "port": 1883}, True, False, False),
        ({"host": "broker", "port": 1883}, {"host": "broker", "port": 1883}, True, True, False),
        ({"host": "broker", "port": 1883}, {"host": "broker", "port": 1883}, False, True, True),
        ({"host": "broker", "port": 1883}, {"host": "broker", "port": 1884}, False, False, True),
        ({"host": "localhost", "port": 1883}, '{"host": "127.0.0.1", "port": 1883}', True, True, False),
        ("not json", {"host": "broker", "port": 1883}, True, True, True),
        ("not json", "not json", True, True, False),
    ],
)
def test_instance_change_needs_alias_check(old, new, was_enabled, enabling, expected):
    from obs.api.v1.mqtt_alias import instance_change_needs_alias_check

    assert instance_change_needs_alias_check(old, new, was_enabled, enabling) is expected

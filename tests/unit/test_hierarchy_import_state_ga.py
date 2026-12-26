"""Rooms and trades of the ETS hierarchy link the DataPoint that uses a GA as its state GA (#1313)."""

from __future__ import annotations

import json

import pytest

from obs.api.v1.services.hierarchy_import import _datapoints_for_group_addresses
from obs.db.database import Database

NOW = "2026-12-26T00:00:00+00:00"


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.connect()
    for instance in ("a", "b"):
        await database.execute_and_commit(
            "INSERT INTO adapter_instances (id, adapter_type, name, config, enabled, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (instance, "KNX", instance, "{}", 1, NOW, NOW),
        )
    for dp_id, instance, config in (
        ("dp-light", "a", {"group_address": "1/1/1", "state_group_address": "1/1/2"}),
        ("dp-dimmer", "a", {"group_address": "1/1/3", "state_group_address": "1/1/4"}),
        ("dp-dimmer-state", "a", {"group_address": "1/1/4"}),
        ("dp-central-a", "a", {"group_address": "1/1/5", "state_group_address": "0/0/5"}),
        ("dp-central-b", "a", {"group_address": "1/1/6", "state_group_address": "0/0/5"}),
        # A second instance (another line) uses the same addresses.
        ("dp-b-light", "b", {"group_address": "2/1/1", "state_group_address": "2/1/2"}),
        ("dp-a-light", "a", {"group_address": "2/1/1", "state_group_address": "2/1/2"}),
        ("dp-b-owner", "b", {"group_address": "2/1/3"}),
        ("dp-a-state", "a", {"group_address": "2/1/4", "state_group_address": "2/1/3"}),
    ):
        await database.execute_and_commit(
            "INSERT INTO datapoints (id, name, data_type, tags, mqtt_topic, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (dp_id, dp_id, "BOOLEAN", "[]", f"dp/{dp_id}/value", NOW, NOW),
        )
        await database.execute_and_commit(
            "INSERT INTO adapter_bindings (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (f"b-{dp_id}", dp_id, "KNX", instance, "SOURCE", json.dumps(config), 1, NOW, NOW),
        )
    yield database
    await database.disconnect()


@pytest.mark.parametrize(
    ("addresses", "expected"),
    [
        (["1/1/1"], {"dp-light"}),
        (["1/1/2"], {"dp-light"}),  # no DataPoint of its own: the one using it as state GA
        (["1/1/4"], {"dp-dimmer-state"}),  # its own DataPoint wins
        (["1/1/1", "1/1/2", "1/1/3"], {"dp-light", "dp-dimmer"}),
        (["0/0/5"], set()),  # shared by several: ambiguous
        (["2/1/2"], {"dp-a-light", "dp-b-light"}),  # one user per instance is not ambiguous
        (["2/1/3"], {"dp-b-owner", "dp-a-state"}),  # an own DataPoint counts for its instance only
        (["9/9/9"], set()),
    ],
)
async def test_datapoints_for_group_addresses(db, addresses, expected):
    result = await _datapoints_for_group_addresses(db, addresses)
    assert set(result) == expected
    assert len(result) == len(expected)

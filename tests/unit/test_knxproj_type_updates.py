"""Which binding decides about data type and unit when a .knxproj import changes DPTs (#1313)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from obs.api.v1.knxproj import _bulk_import_datapoints, _type_updates
from obs.db.database import Database

NOW = "2026-12-26T00:00:00+00:00"
CELSIUS = ("FLOAT", "°C")
BOOLEAN = ("BOOLEAN", None)


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.connect()
    for instance, adapter_type in (("knx", "KNX"), ("knx-2", "KNX"), ("mqtt", "MQTT")):
        await database.execute_and_commit(
            "INSERT INTO adapter_instances (id, adapter_type, name, config, enabled, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (instance, adapter_type, instance, "{}", 1, NOW, NOW),
        )
    yield database
    await database.disconnect()


@pytest.mark.parametrize(
    ("current", "bindings", "changed", "expected"),
    [
        pytest.param(CELSIUS, {"a": ("knx", "DPT9.001")}, "a", BOOLEAN, id="single"),
        pytest.param(("STRING", "x"), {"a": ("knx", "DPT9.001")}, "a", BOOLEAN, id="single-edited-by-hand"),
        pytest.param(("UNKNOWN", ""), {"a": ("knx", None)}, "a", BOOLEAN, id="single-without-dpt"),
        pytest.param(CELSIUS, {"a": ("knx", "DPT9.001"), "b": ("knx", "DPT5.001")}, "a", BOOLEAN, id="origin-changed"),
        pytest.param(CELSIUS, {"a": ("knx", "DPT9.001"), "b": ("knx", "DPT5.001")}, "b", None, id="other-changed"),
        pytest.param(CELSIUS, {"a": ("knx", "DPT9.001"), "b": ("knx", "DPT9.001")}, "b", None, id="twin-unchanged"),
        pytest.param(("FLOAT", "K"), {"a": ("knx", "DPT9.001"), "b": ("knx", "DPT9.001")}, "ab", BOOLEAN, id="all-changed-unit-by-hand"),
        pytest.param(("FLOAT", "K"), {"a": ("knx", "DPT9.001"), "b": ("knx", "DPT5.010")}, "a", BOOLEAN, id="fits-by-type-alone"),
        pytest.param(CELSIUS, {"a": ("knx", "DPT5.010"), "b": ("mqtt", None)}, "a", None, id="type-from-mqtt"),
        pytest.param(CELSIUS, {"a": ("knx", "DPT5.010"), "b": ("knx-2", "DPT9.001")}, "a", None, id="type-from-other-instance"),
        pytest.param(CELSIUS, {"a": ("knx", "DPT9.001"), "b": ("mqtt", None)}, "a", BOOLEAN, id="origin-beside-mqtt"),
        pytest.param(BOOLEAN, {"a": ("knx", None), "b": ("mqtt", None)}, "a", CELSIUS, id="knx-without-dpt-is-dpt1"),
        pytest.param(("UNKNOWN", None), {"a": ("knx", None), "b": ("mqtt", None)}, "a", BOOLEAN, id="untyped-beside-mqtt"),
        pytest.param(("UNKNOWN", None), {"b": ("mqtt", None), "x": ("knx", None)}, "x", BOOLEAN, id="untyped-after-mqtt"),
    ],
)
async def test_type_follows_the_binding_it_came_from(db, current, bindings, changed, expected):
    await db.execute_and_commit(
        "INSERT INTO datapoints (id, name, data_type, unit, tags, mqtt_topic, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        ("dp", "dp", *current, "[]", "dp/dp/value", NOW, NOW),
    )
    for index, (binding_id, (instance, dpt)) in enumerate(bindings.items()):
        config = {"group_address": f"1/1/{index}", **({"dpt_id": dpt} if dpt else {})} if instance != "mqtt" else {"topic": "t"}
        await db.execute_and_commit(
            """INSERT INTO adapter_bindings
               (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (binding_id, "dp", "MQTT" if instance == "mqtt" else "KNX", instance, "SOURCE", json.dumps(config), 1, NOW, NOW),
        )

    updates = await _type_updates(db, "knx", dict.fromkeys(changed, ("DPT9.001" if expected == CELSIUS else "DPT1.001", NOW)))

    assert updates == ([(*expected, NOW, "dp")] if expected else [])


@pytest.mark.parametrize(
    ("project", "previous", "stored", "expected"),
    [
        pytest.param("DPT5.001", "DPT5.001", ("DPT5.001", "DPT5.010"), ("DPT5.001", "DPT5.010"), id="unchanged"),
        pytest.param("DPT5.001", None, ("DPT5.001", "DPT5.010"), ("DPT5.001", "DPT5.010"), id="unchanged-no-catalog"),
        pytest.param("DPT5.010", "DPT5.001", ("DPT5.001", "DPT5.010"), ("DPT5.010", "DPT5.010"), id="corrected-to-the-other-one"),
        pytest.param("DPT9.001", "DPT5.001", ("DPT5.001", "DPT5.010"), ("DPT9.001", "DPT9.001"), id="changed"),
        pytest.param("DPT9.001", "DPT9.001", ("DPT5.001", "DPT5.010"), ("DPT9.001", "DPT9.001"), id="changed-but-catalog-already-new"),
        pytest.param("DPT5", "DPT5", ("DPT5.001", "DPT6.010"), ("DPT5.001", "DPT6.010"), id="main-type-only"),
        pytest.param("DPT5", "DPT5", (None, "DPT6.010"), ("DPT5", "DPT5"), id="main-type-only-not-in-use"),
    ],
)
async def test_two_bindings_on_one_address(db, monkeypatch, project, previous, stored, expected):
    async def no_reload(*_args):
        return None

    monkeypatch.setattr("obs.adapters.registry.reload_instance_bindings", no_reload)
    for index, dpt in enumerate(stored):
        await db.execute_and_commit(
            "INSERT INTO datapoints (id, name, data_type, tags, mqtt_topic, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (f"dp{index}", "dp", "FLOAT", "[]", f"dp/dp{index}/value", NOW, NOW),
        )
        await db.execute_and_commit(
            """INSERT INTO adapter_bindings
               (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                f"b{index}",
                f"dp{index}",
                "KNX",
                "knx",
                "SOURCE",
                json.dumps({"group_address": "1/1/1", **({"dpt_id": dpt} if dpt else {})}),
                1,
                NOW,
                NOW,
            ),
        )

    record = SimpleNamespace(address="1/1/1", name="GA", dpt=project)
    previous_dpts = {"1/1/1": previous} if previous else None
    result = await _bulk_import_datapoints([record], "knx", "SOURCE", db, NOW, previous_dpts=previous_dpts)

    assert result == (0, 1, 0, 0)
    rows = await db.fetchall("SELECT json_extract(config, '$.dpt_id') AS dpt FROM adapter_bindings ORDER BY id")
    assert tuple(row["dpt"] for row in rows) == expected


async def test_names_are_taken_over_by_the_oldest_binding_of_an_address(db, monkeypatch):
    async def no_reload(*_args):
        return None

    monkeypatch.setattr("obs.adapters.registry.reload_instance_bindings", no_reload)
    for name, created in (("Second", "2026-12-26T00:00:00+00:00"), ("Imported", "2026-01-01T00:00:00+00:00")):
        await db.execute_and_commit(
            "INSERT INTO datapoints (id, name, data_type, tags, mqtt_topic, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (name, name, "FLOAT", "[]", f"dp/{name}/value", created, created),
        )
        await db.execute_and_commit(
            """INSERT INTO adapter_bindings
               (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (f"b-{name}", name, "KNX", "knx", "SOURCE", '{"group_address": "1/1/1", "dpt_id": "DPT5.001"}', 1, created, created),
        )

    record = SimpleNamespace(address="1/1/1", name="From ETS", dpt="DPT5.001")
    await _bulk_import_datapoints([record], "knx", "SOURCE", db, NOW, update_names=True)

    rows = await db.fetchall("SELECT id, name FROM datapoints WHERE id IN ('Second', 'Imported')")
    assert {row["id"]: row["name"] for row in rows} == {"Second": "Second", "Imported": "From ETS"}

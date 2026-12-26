"""Which binding decides about data type and unit when a .knxproj import changes DPTs (#1313)."""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from obs.api.v1.knxproj import _bulk_import_datapoints, _running_imports, _type_updates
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
        pytest.param(CELSIUS, {"a": ("knx", "DPT9.001"), "b": ("knx", "DPT9.001")}, "b", BOOLEAN, id="twin-no-longer-fits"),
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

    updates = await _type_updates(db, "knx", dict.fromkeys(changed, "DPT9.001" if expected == CELSIUS else "DPT1.001"))

    assert [update[:3] for update in updates] == ([(*expected, "dp")] if expected else [])
    assert all(update[3] in changed for update in updates)


DPTS = {"DPT1.001": BOOLEAN, "DPT5.010": ("INTEGER", None), "DPT9.001": CELSIUS}


@pytest.mark.parametrize(
    ("current", "bindings", "changed", "expected"),
    [
        pytest.param(BOOLEAN, [("DEST", 1, "DPT1.001"), ("SOURCE", 1, "DPT1.001")], ("DPT5.010", "DPT9.001"), CELSIUS, id="reading-wins"),
        pytest.param(BOOLEAN, [("DEST", 1, "DPT1.001"), ("BOTH", 1, "DPT1.001")], ("DPT5.010", "DPT9.001"), CELSIUS, id="both-directions-read"),
        pytest.param(BOOLEAN, [("DEST", 1, "DPT1.001"), ("SOURCE", 0, "DPT1.001")], ("DPT5.010", "DPT9.001"), DPTS["DPT5.010"], id="disabled"),
        pytest.param(BOOLEAN, [("DEST", 1, "DPT1.001"), ("SOURCE", 1, "DPT1.001")], (None, "DPT9.001"), CELSIUS, id="only-reading-changed"),
        pytest.param(BOOLEAN, [("DEST", 1, "DPT1.001"), ("SOURCE", 1, "DPT1.001")], ("DPT9.001", None), None, id="only-writing-changed"),
        pytest.param(("FLOAT", "%"), [("DEST", 1, "DPT5.001"), ("SOURCE", 1, "DPT9.001")], ("DPT1.001", "DPT5.010"), DPTS["DPT5.010"], id="unit"),
        pytest.param(CELSIUS, [("DEST", 1, "DPT9.001"), ("SOURCE", 1, "DPT1.001")], ("DPT5.010", "DPT1.001"), DPTS["DPT5.010"], id="type-first"),
        pytest.param(("UNKNOWN", None), [("DEST", 1, None), ("SOURCE", 1, None)], ("DPT5.010", "DPT9.001"), CELSIUS, id="untyped"),
    ],
)
async def test_type_follows_the_reading_binding_among_equally_fitting_ones(db, current, bindings, changed, expected):
    """The values a reading binding receives must fit the DataPoint, or OBS drops them."""
    await db.execute_and_commit(
        "INSERT INTO datapoints (id, name, data_type, unit, tags, mqtt_topic, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        ("dp", "dp", *current, "[]", "dp/dp/value", NOW, NOW),
    )
    for index, (direction, enabled, dpt) in enumerate(bindings):
        config = {"group_address": f"1/1/{index}", **({"dpt_id": dpt} if dpt else {})}
        await db.execute_and_commit(
            """INSERT INTO adapter_bindings
               (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (str(index), "dp", "KNX", "knx", direction, json.dumps(config), enabled, NOW, NOW),
        )

    updates = await _type_updates(db, "knx", {str(index): dpt for index, dpt in enumerate(changed) if dpt})

    assert [update[:2] for update in updates] == ([expected] if expected else [])


@pytest.mark.parametrize(
    ("project", "previous", "stored", "expected"),
    [
        pytest.param("DPT5.001", "DPT5.001", ("DPT5.001", "DPT5.010"), ("DPT5.001", "DPT5.010"), id="unchanged"),
        pytest.param("DPT5.001", None, ("DPT5.001", "DPT5.010"), ("DPT5.001", "DPT5.010"), id="unchanged-first-import"),
        pytest.param("DPT5.010", "DPT5.001", ("DPT5.001", "DPT5.010"), ("DPT5.010", "DPT5.010"), id="corrected-to-the-other-one"),
        pytest.param("DPT9.001", "DPT5.001", ("DPT5.001", "DPT5.010"), ("DPT9.001", "DPT9.001"), id="changed"),
        pytest.param("DPT9.001", "DPT9.001", ("DPT5.001", "DPT5.010"), ("DPT9.001", "DPT9.001"), id="stored-ones-differ-from-unchanged-project"),
        pytest.param("DPT5", "DPT5", ("DPT5.001", "DPT6.010"), ("DPT5.001", "DPT6.010"), id="main-type-only"),
        pytest.param("DPT5", "DPT5", (None, "DPT6.010"), ("DPT5", "DPT5"), id="main-type-only-not-in-use"),
        pytest.param("DPT1.001", None, (None, "DPT5.010"), (None, "DPT5.010"), id="default-is-in-use"),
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
    # Was der Katalog oder der Import in eine andere Instanz nennt, zählt nicht
    await db.execute_and_commit("INSERT INTO knx_group_addresses (address, dpt) VALUES ('1/1/1', 'DPT7.001')")
    await _add_binding(db, "x", instance="knx-2", datapoint="dp0", address="1/1/1", dpt="DPT5.001")
    await db.execute_and_commit("INSERT INTO knx_imported_dpts VALUES ('x', '1/1/1', 'DPT7.001')")
    for binding in ("b0", "b1") if previous else ():
        await db.execute_and_commit("INSERT INTO knx_imported_dpts VALUES (?, '1/1/1', ?)", (binding, previous))
    result = await _bulk_import_datapoints([record], "knx", "SOURCE", db, NOW)

    assert result == (0, 1, 0, 0, 0)
    rows = await db.fetchall("SELECT json_extract(config, '$.dpt_id') AS dpt FROM adapter_bindings WHERE adapter_instance_id='knx' ORDER BY id")
    assert tuple(row["dpt"] for row in rows) == expected
    remembered = await db.fetchall("SELECT binding_id, dpt FROM knx_imported_dpts ORDER BY binding_id")
    assert [tuple(row) for row in remembered] == [("b0", project), ("b1", project), ("x", "DPT7.001")]


async def _add_binding(db, key, *, datapoint, dpt, instance="knx", address="1/1/1", direction="DEST", value_map=None, formula=None) -> None:
    config = {"group_address": address, "dpt_id": dpt} if instance != "mqtt" else {"topic": "t"}
    await db.execute_and_commit(
        """INSERT INTO adapter_bindings
           (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled, value_map, value_formula, created_at, updated_at)
           VALUES (?,?,?,?,?,?,1,?,?,?,?)""",
        (
            key,
            datapoint,
            "MQTT" if instance == "mqtt" else "KNX",
            instance,
            direction,
            json.dumps(config),
            json.dumps(value_map) if value_map else None,
            formula,
            NOW,
            NOW,
        ),
    )


async def test_previous_dpt_counts_per_binding_and_address(db, monkeypatch):
    """A config import may bring back one binding of an address, and a binding may move."""
    await _one_binding(db, monkeypatch, data_type="FLOAT", unit="%", dpt="DPT5.001")
    for key in ("unknown", "moved", "manual"):
        await _add_binding(db, key, datapoint="dp", dpt="DPT5.010" if key == "manual" else "DPT5.001")
    for key, address, dpt in (("b", "1/1/1", "DPT5.001"), ("moved", "1/1/2", "DPT5.001"), ("manual", "1/1/1", "DPT5.010")):
        await db.execute_and_commit("INSERT INTO knx_imported_dpts VALUES (?,?,?)", (key, address, dpt))

    await _bulk_import_datapoints([SimpleNamespace(address="1/1/1", name="GA", dpt="DPT5.010")], "knx", "SOURCE", db, NOW)

    rows = await db.fetchall("SELECT id, json_extract(config, '$.dpt_id') AS dpt FROM adapter_bindings")
    assert {row["id"]: row["dpt"] for row in rows} == {"b": "DPT5.010", "unknown": "DPT5.001", "moved": "DPT5.001", "manual": "DPT5.010"}
    remembered = {tuple(row) for row in await db.fetchall("SELECT * FROM knx_imported_dpts")}
    assert remembered == {(key, "1/1/1", "DPT5.010") for key in ("b", "unknown", "moved", "manual")}


RUN = {"true": "RUN", "false": "STOP"}
PERCENT = ("FLOAT", "%")


@pytest.mark.parametrize(
    ("current", "write_only", "reading", "changed", "expected"),
    [
        pytest.param(("STRING", None), ("DPT16.001", {"RUN": "50"}), ("DPT1.001", RUN, None), "w", None, id="read-map-makes-the-type"),
        pytest.param(("STRING", None), ("DPT16.001", None), ("DPT1.001", RUN, None), "wr", None, id="read-map-with-new-dpt"),
        pytest.param(("INTEGER", None), ("DPT5.010", None), ("DPT5.001", None, "round(x)"), "w", None, id="read-formula-makes-the-type"),
        pytest.param(("INTEGER", None), ("DPT5.010", None), ("DPT1.001", None, "x * 100"), "w", PERCENT, id="read-formula-does-not-fit-the-type"),
        pytest.param(("INTEGER", None), ("DPT5.010", None), ("DPT5.001", {"1": "a"}, "round(x)"), "w", None, id="read-formula-beside-map"),
        pytest.param(("INTEGER", None), ("DPT5.010", None), ("DPT11.001", None, "x"), "w", PERCENT, id="read-formula-on-a-date"),
        pytest.param(("INTEGER", None), ("DPT16.001", None), ("DPT5.010", None, "x * 1"), "r", PERCENT, id="read-formula-fits-the-new-type"),
        pytest.param(("INTEGER", None), ("DPT5.010", None), ("DPT1.001", None, None), "w", PERCENT, id="read-without-conversion"),
        pytest.param(("INTEGER", None), ("DPT5.010", None), ("DPT1.001", RUN, None), "w", PERCENT, id="read-map-does-not-fit-the-type"),
        pytest.param(BOOLEAN, ("DPT16.001", None), ("DPT1.001", {"true": "0", "false": "1"}, None), "r", PERCENT, id="read-map-fits-neither-type"),
        pytest.param(("STRING", None), ("DPT16.001", None), ("DPT16.001", {"1": "50"}, None), "r", None, id="read-map-delivers-numeric-text"),
        pytest.param(("STRING", None), ("DPT16.001", {"on": "1"}), None, "w", None, id="written-key-is-no-text-of-the-new-type"),
        pytest.param(("STRING", None), ("DPT16.001", {"RUN": "50"}), None, "w", None, id="written-values-do-not-fit"),
        pytest.param(("STRING", None), ("DPT16.001", {"1": "RUN"}), None, "w", PERCENT, id="written-values-fit"),
        pytest.param(("STRING", None), ("DPT16.001", None), "mqtt", "w", None, id="other-adapter-reads"),
        pytest.param(("UNKNOWN", None), ("DPT1.001", {"RUN": "1"}), None, "w", None, id="untyped-with-map"),
    ],
)
async def test_type_fits_what_the_bindings_exchange(db, current, write_only, reading, changed, expected):
    """OBS drops values that do not fit the type, also those a value map or formula produced from a telegram."""
    await db.execute_and_commit(
        "INSERT INTO datapoints (id, name, data_type, unit, tags, mqtt_topic, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        ("dp", "dp", *current, "[]", "dp/dp/value", NOW, NOW),
    )
    await _add_binding(db, "w", datapoint="dp", dpt=write_only[0], value_map=write_only[1])
    if reading == "mqtt":
        await _add_binding(db, "r", datapoint="dp", instance="mqtt", dpt=None, direction="SOURCE")
    elif reading:
        dpt, value_map, formula = reading
        await _add_binding(db, "r", datapoint="dp", address="1/1/2", dpt=dpt, direction="SOURCE", value_map=value_map, formula=formula)

    updates = await _type_updates(db, "knx", dict.fromkeys(changed, "DPT5.001"))

    assert [update[:2] for update in updates] == ([expected] if expected else [])


@pytest.mark.parametrize(
    ("formula", "direction", "expected"),
    [
        pytest.param("x / 2", "SOURCE", PERCENT, id="always-float"),
        pytest.param("x / 2", "BOTH", PERCENT, id="both-directions-read"),
        # Only the raw value 100 gives a float
        pytest.param("max(round(x), 100.5 - 2 * abs(x - 100))", "SOURCE", PERCENT, id="rarely-float"),
        pytest.param("x / 2", "DEST", ("INTEGER", None), id="not-read"),
    ],
)
async def test_type_fits_what_the_read_formula_gives(db, monkeypatch, formula, direction, expected):
    await _one_binding(db, monkeypatch, data_type="FLOAT", unit="%", dpt="DPT5.001")
    await db.execute_and_commit("UPDATE adapter_bindings SET value_formula=?, direction=?", (formula, direction))

    await _bulk_import_datapoints([SimpleNamespace(address="1/1/1", name="GA", dpt="DPT5.010")], "knx", "SOURCE", db, NOW)

    assert await _stored(db) == ({"group_address": "1/1/1", "dpt_id": "DPT5.010"}, ("By hand", *expected))


@pytest.mark.parametrize(
    ("value_map", "formula", "direction", "expected"),
    [
        (None, None, "DEST", BOOLEAN),
        ({"RUN": "1"}, None, "DEST", ("UNKNOWN", None)),
        (None, "x * 100", "SOURCE", ("UNKNOWN", None)),
        (None, "x * 100", "DEST", BOOLEAN),
    ],
)
async def test_missing_type_is_filled_in_only_if_the_converted_values_fit(db, monkeypatch, value_map, formula, direction, expected):
    await _one_binding(db, monkeypatch, data_type="UNKNOWN", unit=None, dpt="DPT1.001")
    await db.execute_and_commit(
        "UPDATE adapter_bindings SET value_map=?, value_formula=?, direction=?", (json.dumps(value_map) if value_map else None, formula, direction)
    )

    await _bulk_import_datapoints([SimpleNamespace(address="1/1/1", name="GA", dpt="DPT1.001")], "knx", "SOURCE", db, NOW)

    assert (await _stored(db))[1] == ("By hand", *expected)


@pytest.mark.parametrize(
    ("edit", "kept"),
    [
        # A value map passes on every text without an entry, so it does not let the DPT through
        pytest.param("""UPDATE adapter_bindings SET value_map='{"RUN": "50", "STOP": "0"}' WHERE id='b'""", 1, id="map-changed"),
        pytest.param("DELETE FROM adapter_bindings WHERE id='b'", 0, id="deleted"),
    ],
)
async def test_text_binding_with_value_map_keeps_its_dpt(db, monkeypatch, edit, kept):
    import obs.adapters.modbus_tcp.adapter  # noqa: F401 — registers the adapter

    await _one_binding(db, monkeypatch, data_type="STRING", unit=None, dpt="DPT16.001")
    await db.execute_and_commit("UPDATE adapter_bindings SET value_map=?", (json.dumps({"RUN": "50"}),))
    text = {"register_type": "input", "address": 1, "count": 3, "data_format": "string"}
    await db.execute_and_commit(
        """INSERT INTO adapter_bindings
           (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled, created_at, updated_at)
           VALUES ('text', 'dp', 'MODBUS_TCP', 'mqtt', 'SOURCE', ?, 1, ?, ?)""",
        (json.dumps(text), NOW, NOW),
    )
    fetchall = db.fetchall

    async def edit_after_read(sql, params=()):
        rows = await fetchall(sql, params)
        if "LEFT JOIN datapoints dp" in sql:
            await db.execute_and_commit(edit)
        return rows

    monkeypatch.setattr(db, "fetchall", edit_after_read)
    result = await _bulk_import_datapoints([SimpleNamespace(address="1/1/1", name="GA", dpt="DPT5.001")], "knx", "SOURCE", db, NOW)

    assert result == (0, 1, 0, 0, kept)
    rows = await fetchall("SELECT json_extract(config, '$.dpt_id') AS dpt FROM adapter_bindings WHERE id='b'")
    assert [row["dpt"] for row in rows] == ["DPT16.001"] * kept


async def _one_binding(db, monkeypatch, *, data_type: str, unit: str | None, dpt: str | None) -> None:
    async def no_reload(*_args):
        return None

    monkeypatch.setattr("obs.adapters.registry.reload_instance_bindings", no_reload)
    await db.execute_and_commit(
        "INSERT INTO datapoints (id, name, data_type, unit, tags, mqtt_topic, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        ("dp", "By hand", data_type, unit, "[]", "dp/dp/value", NOW, NOW),
    )
    config = {"group_address": "1/1/1", **({"dpt_id": dpt} if dpt else {})}
    await db.execute_and_commit(
        """INSERT INTO adapter_bindings
           (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        ("b", "dp", "KNX", "knx", "DEST", json.dumps(config), 1, NOW, NOW),
    )


async def _stored(db) -> tuple[dict, tuple]:
    binding = await db.fetchone("SELECT config FROM adapter_bindings WHERE id='b'")
    datapoint = await db.fetchone("SELECT name, data_type, unit FROM datapoints WHERE id='dp'")
    return json.loads(binding["config"]), tuple(datapoint)


@pytest.mark.parametrize(
    ("project", "current", "expected"),
    [
        pytest.param("DPT1.001", ("INTEGER", "Zustand"), ("INTEGER", "Zustand"), id="default-named-keeps-the-type"),
        pytest.param("DPT1.001", ("UNKNOWN", None), BOOLEAN, id="default-named-fills-in-the-type"),
        pytest.param(None, ("UNKNOWN", None), ("UNKNOWN", None), id="no-dpt-in-the-project"),
    ],
)
async def test_binding_without_dpt_already_uses_the_default(db, monkeypatch, project, current, expected):
    await _one_binding(db, monkeypatch, data_type=current[0], unit=current[1], dpt=None)

    await _bulk_import_datapoints([SimpleNamespace(address="1/1/1", name="GA", dpt=project)], "knx", "SOURCE", db, NOW)

    assert await _stored(db) == ({"group_address": "1/1/1"}, ("By hand", *expected))


@pytest.mark.parametrize("empty", ["", None])
async def test_empty_dpt_is_not_the_default(db, monkeypatch, empty):
    """The adapter resolves a stored empty DPT to UNKNOWN, so the project's DPT1.001 is a change."""
    await _one_binding(db, monkeypatch, data_type="UNKNOWN", unit=None, dpt=None)
    await db.execute_and_commit("UPDATE adapter_bindings SET config=?", (json.dumps({"group_address": "1/1/1", "dpt_id": empty}),))

    await _bulk_import_datapoints([SimpleNamespace(address="1/1/1", name="GA", dpt="DPT1.001")], "knx", "SOURCE", db, NOW)

    assert await _stored(db) == ({"group_address": "1/1/1", "dpt_id": "DPT1.001"}, ("By hand", *BOOLEAN))


@pytest.mark.parametrize(
    ("current", "stored", "project", "kept"),
    [
        pytest.param("STRING", "DPT16.001", "DPT5.001", 1, id="changed"),
        pytest.param("STRING", "DPT240.800", "DPT5.001", 1, id="text-dpt-with-numeric-codec"),
        pytest.param("STRING", "DPT1.001", "DPT5.001", 1, id="switch-encodes-any-text"),
        pytest.param("STRING", "", "DPT5.001", 1, id="empty"),
        pytest.param("UNKNOWN", "DPT5.001", "DPT5.001", 0, id="filled-in"),
        pytest.param("STRING", "DPT5.010", "DPT5.001", 0, id="numeric-corrected"),
        pytest.param("STRING", "DPT5.001", "DPT5.010", 0, id="numeric-corrected-to-integer"),
        pytest.param("STRING", "DPT1.001", "DPT1.002", 0, id="switch-corrected"),
    ],
)
async def test_type_and_dpt_stay_if_another_binding_cannot_take_the_new_one(db, monkeypatch, caplog, current, stored, project, kept):
    """The DataPoint PATCH rejects the same change with 422: a Modbus text register needs a STRING object.

    The DPT stays only if the KNX binding could no longer encode the texts with the new one.
    """
    import obs.adapters.modbus_tcp.adapter  # noqa: F401 — registers the adapter

    await _one_binding(db, monkeypatch, data_type=current, unit=None, dpt=stored or None)
    if not stored:
        await db.execute_and_commit("UPDATE adapter_bindings SET config=json_set(config, '$.dpt_id', '')")
    text = {"register_type": "input", "address": 1, "count": 3, "data_format": "string"}
    await db.execute_and_commit(
        """INSERT INTO adapter_bindings
           (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled, created_at, updated_at)
           VALUES ('text', 'dp', 'MODBUS_TCP', 'mqtt', 'SOURCE', ?, 1, ?, ?)""",
        (json.dumps(text), NOW, NOW),
    )

    records = [SimpleNamespace(address="1/1/1", name="GA", dpt=project)]
    for _ in range(2):
        assert await _bulk_import_datapoints(records, "knx", "SOURCE", db, NOW) == (0, 1, 0, 0, kept)

    assert await _stored(db) == ({"group_address": "1/1/1", "dpt_id": stored if kept else project}, ("By hand", current, None))
    assert "Datentyp des DataPoints dp bleibt" in caplog.text
    assert ("Binding b (1/1/1) behält seinen DPT" in caplog.text) == bool(kept)
    # Not taken over, so not remembered either: the next import still sees the change
    assert len(await db.fetchall("SELECT dpt FROM knx_imported_dpts")) == 1 - kept


@pytest.mark.parametrize(
    ("direction", "stored", "project", "kept"),
    [
        pytest.param("DEST", "DPT16.001", "DPT5.001", 1, id="write-only"),
        pytest.param("DEST", "DPT1.001", "DPT5.001", 1, id="switch"),
        pytest.param("DEST", "DPT5.010", "DPT5.001", 0, id="no-texts-before-either"),
        pytest.param("DEST", "DPT16.001", "DPT16.000", 0, id="still-text"),
    ],
)
async def test_writing_binding_of_a_text_fed_by_another_one_keeps_its_dpt(db, monkeypatch, direction, stored, project, kept):
    """Without it, OBS stores the texts another KNX binding reads, but no longer sends them."""
    await _one_binding(db, monkeypatch, data_type="STRING", unit=None, dpt=stored)
    await db.execute_and_commit("UPDATE adapter_bindings SET direction=?", (direction,))
    await _add_binding(db, "r", datapoint="dp", address="1/1/2", dpt="DPT16.001", direction="SOURCE")

    records = [SimpleNamespace(address="1/1/1", name="GA", dpt=project)]
    for _ in range(2):
        assert await _bulk_import_datapoints(records, "knx", "SOURCE", db, NOW) == (0, 1, 0, 0, kept)

    assert await _stored(db) == ({"group_address": "1/1/1", "dpt_id": stored if kept else project}, ("By hand", "STRING", None))
    assert len(await db.fetchall("SELECT dpt FROM knx_imported_dpts")) == 1 - kept


@pytest.mark.parametrize("direction", ["SOURCE", "BOTH"])
@pytest.mark.parametrize(
    ("current", "stored", "project", "expected"),
    [
        pytest.param(("STRING", None), "DPT16.001", "DPT5.001", PERCENT, id="values-no-longer-fit"),
        pytest.param(PERCENT, "DPT5.001", "DPT5.010", PERCENT, id="float-takes-ints"),
    ],
)
async def test_reading_binding_follows_the_project_beside_an_unchanged_one(db, monkeypatch, direction, current, stored, project, expected):
    """With the old DPT it would decode the telegrams wrongly, with the old type OBS would drop them."""
    await _one_binding(db, monkeypatch, data_type=current[0], unit=current[1], dpt=stored)
    await db.execute_and_commit("UPDATE adapter_bindings SET direction=?", (direction,))
    await _add_binding(db, "r", datapoint="dp", address="1/1/2", dpt=stored, direction="SOURCE")

    result = await _bulk_import_datapoints([SimpleNamespace(address="1/1/1", name="GA", dpt=project)], "knx", "SOURCE", db, NOW)

    assert result == (0, 1, 0, 0, 0)
    assert await _stored(db) == ({"group_address": "1/1/1", "dpt_id": project}, ("By hand", *expected))


@pytest.mark.parametrize("stored", [True, False], ids=["filled-in", "changed"])
@pytest.mark.parametrize(
    ("write_only", "reader", "expected"),
    [
        pytest.param("DPT1.001", {"dpt": "DPT5.001"}, PERCENT, id="reader-decides"),
        pytest.param("DPT5.001", {"dpt": "DPT5.010"}, PERCENT, id="float-takes-ints"),
        pytest.param("DPT1.001", {"dpt": "DPT99.999"}, ("UNKNOWN", None), id="reader-with-unknown-dpt"),
        pytest.param("DPT1.001", {"dpt": None, "instance": "mqtt"}, ("UNKNOWN", None), id="reader-of-another-adapter"),
        pytest.param("DPT16.001", {"dpt": "DPT1.001", "value_map": RUN}, ("STRING", None), id="reader-map-fits"),
        pytest.param("DPT1.001", {"dpt": "DPT1.001", "value_map": RUN}, ("UNKNOWN", None), id="reader-map-does-not-fit"),
        pytest.param("DPT5.001", {"dpt": "DPT5.010", "formula": "x / 2"}, PERCENT, id="reader-formula-fits"),
        pytest.param("DPT5.010", {"dpt": "DPT5.010", "formula": "x // 2"}, ("UNKNOWN", None), id="reader-formula-may-give-a-float"),
    ],
)
async def test_missing_type_has_to_fit_every_reading_binding(db, monkeypatch, stored, write_only, reader, expected):
    await _one_binding(db, monkeypatch, data_type="UNKNOWN", unit=None, dpt=write_only if stored else "DPT7.001")
    await _add_binding(db, "r", datapoint="dp", address="1/1/2", direction="SOURCE", **reader)

    records = [SimpleNamespace(address="1/1/1", name="GA", dpt=write_only)]
    if reader["dpt"]:
        records.append(SimpleNamespace(address="1/1/2", name="GA", dpt=reader["dpt"]))
    await _bulk_import_datapoints(records, "knx", "SOURCE", db, NOW)

    assert (await _stored(db))[1] == ("By hand", *expected)


async def test_missing_type_comes_from_a_reading_binding_beside_another_adapter(db, monkeypatch):
    await _one_binding(db, monkeypatch, data_type="UNKNOWN", unit=None, dpt="DPT5.001")
    await db.execute_and_commit("UPDATE adapter_bindings SET direction='SOURCE'")
    await _add_binding(db, "r", datapoint="dp", instance="mqtt", dpt=None, direction="SOURCE")

    await _bulk_import_datapoints([SimpleNamespace(address="1/1/1", name="GA", dpt="DPT5.001")], "knx", "SOURCE", db, NOW)

    assert (await _stored(db))[1] == ("By hand", *PERCENT)


async def test_project_without_dpt_keeps_the_remembered_one(db, monkeypatch):
    await _one_binding(db, monkeypatch, data_type="FLOAT", unit="%", dpt="DPT5.001")
    for dpt in ("DPT5.001", None):
        await _bulk_import_datapoints([SimpleNamespace(address="1/1/1", name="GA", dpt=dpt)], "knx", "SOURCE", db, NOW)

    assert [row["dpt"] for row in await db.fetchall("SELECT dpt FROM knx_imported_dpts")] == ["DPT5.001"]


@pytest.mark.parametrize("project", ["DPT5.001", "DPT9.001"])
@pytest.mark.parametrize(
    ("edited", "name"),
    [
        pytest.param({"group_address": "31/7/249", "dpt_id": "DPT1.001"}, "By hand", id="moved"),
        pytest.param({"group_address": "31/7/249", "dpt_id": "DPT5.001"}, "By hand", id="moved-same-dpt"),
        pytest.param({"group_address": "1/1/1", "dpt_id": "DPT1.001"}, "From ETS", id="other-dpt"),
    ],
)
async def test_binding_edited_while_the_import_runs_keeps_its_new_address_and_dpt(db, monkeypatch, edited, name, project):
    """DPT9.001 changes the binding, DPT5.001 only fills in the type of the UNKNOWN DataPoint: neither fits any more."""
    await _one_binding(db, monkeypatch, data_type="UNKNOWN", unit=None, dpt="DPT5.001")
    fetchall = db.fetchall

    async def edit_after_read(sql, params=()):
        rows = await fetchall(sql, params)
        if "LEFT JOIN datapoints dp" in sql:
            await db.execute_and_commit("UPDATE adapter_bindings SET config=? WHERE id='b'", (json.dumps(edited),))
        return rows

    monkeypatch.setattr(db, "fetchall", edit_after_read)
    record = SimpleNamespace(address="1/1/1", name="From ETS", dpt=project)
    await _bulk_import_datapoints([record], "knx", "SOURCE", db, NOW, update_names=True)

    assert await _stored(db) == (edited, (name, "UNKNOWN", None))


async def test_import_overtaken_by_another_one_leaves_its_result_alone(db, monkeypatch):
    """Bindings and remembered DPT come from the same import, or the next one mistakes the project for changed."""
    await _one_binding(db, monkeypatch, data_type="INTEGER", unit=None, dpt="DPT5.010")
    await db.execute_and_commit(
        """INSERT INTO adapter_bindings
           (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled, created_at, updated_at)
           VALUES ('b2', 'dp', 'KNX', 'knx', 'DEST', '{"group_address": "1/1/2", "dpt_id": "DPT5.010"}', 1, ?, ?)""",
        (NOW, NOW),
    )
    fetchall = db.fetchall
    second = None

    def records(*dpts):
        return [SimpleNamespace(address=f"1/1/{n}", name="GA", dpt=dpt) for n, dpt in enumerate(dpts, 1)]

    async def import_after_read(sql, params=()):
        nonlocal second
        rows = await fetchall(sql, params)
        if "LEFT JOIN datapoints dp" in sql and second is None:
            second = ()
            second = await _bulk_import_datapoints(records("DPT5.010"), "knx", "SOURCE", db, NOW)
            # An import into another instance does not count
            await _bulk_import_datapoints(records(None, "DPT9.001"), "knx-2", "SOURCE", db, NOW)
        return rows

    monkeypatch.setattr(db, "fetchall", import_after_read)
    # The second import changes no binding on 1/1/1, so only the overtaken mark protects it
    await _bulk_import_datapoints(records("DPT1.001", "DPT1.001"), "knx", "SOURCE", db, NOW)

    assert second == (0, 1, 0, 0, 0)
    dpts = await fetchall("SELECT json_extract(config, '$.dpt_id') AS dpt FROM adapter_bindings WHERE adapter_instance_id='knx' ORDER BY id")
    assert [row["dpt"] for row in dpts] == ["DPT5.010", "DPT1.001"]
    remembered = await fetchall("SELECT address, dpt FROM knx_imported_dpts WHERE binding_id IN ('b', 'b2') ORDER BY address")
    assert [tuple(row) for row in remembered] == [("1/1/1", "DPT5.010"), ("1/1/2", "DPT1.001")]
    assert _running_imports == {}


async def test_remembered_dpts_go_with_their_binding_and_hold_internal_addresses(db, monkeypatch):
    await _one_binding(db, monkeypatch, data_type="FLOAT", unit="%", dpt="DPT5.001")
    await _add_binding(db, "b2", datapoint="dp", dpt="DPT5.001")
    await db.execute_and_commit("INSERT INTO knx_imported_dpts VALUES ('b', '1/1/1', 'DPT5.001')")
    for raw in ("2305", "1/257"):
        with pytest.raises(sqlite3.IntegrityError, match="#1296"):
            await db.execute_and_commit("INSERT INTO knx_imported_dpts VALUES ('b2', ?, 'DPT5.001')", (raw,))
        with pytest.raises(sqlite3.IntegrityError, match="#1296"):
            await db.execute_and_commit("UPDATE knx_imported_dpts SET address=?", (raw,))

    await db.execute_and_commit("DELETE FROM adapter_bindings WHERE id='b'")

    assert await db.fetchall("SELECT * FROM knx_imported_dpts") == []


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

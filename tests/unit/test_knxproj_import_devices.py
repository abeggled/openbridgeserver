from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException, UploadFile

from obs.api.v1 import knxproj as knxproj_api
from obs.db.database import Database


def _ga(address: str, name: str = "GA") -> SimpleNamespace:
    return SimpleNamespace(
        address=address,
        name=name,
        description="",
        dpt="DPT1.001",
        main_group_name="Main",
        mid_group_name="Mid",
    )


def _device(identifier: str, pa: str, name: str, space_id: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        identifier=identifier,
        individual_address=pa,
        name=name,
        space_id=space_id,
        description="",
        manufacturer_name="Acme",
        order_number="ORD-1",
        application="APP-1",
    )


def _co(identifier: str, pa: str, number: int, name: str, dpts: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        identifier=identifier,
        device_address=pa,
        number=number,
        name=name,
        text="",
        function_text="",
        dpts=dpts,
    )


def _co_link(comm_object_id: str, ga: str) -> SimpleNamespace:
    return SimpleNamespace(comm_object_id=comm_object_id, ga_address=ga)


@pytest.mark.asyncio
async def test_device_parser_runs_in_threadpool(monkeypatch: pytest.MonkeyPatch):
    db = Database(":memory:")
    await db.connect()
    try:
        calls = []

        async def _run_in_threadpool(func, *args, **kwargs):
            calls.append((func, args, kwargs))
            return func(*args, **kwargs)

        monkeypatch.setattr(knxproj_api, "run_in_threadpool", _run_in_threadpool)
        monkeypatch.setattr(
            knxproj_api,
            "parse_knxproj_devices",
            lambda *_args, **_kwargs: (
                [_device("dev-1", "1.1.10", "Kitchen Actuator")],
                [_co("co-1", "1.1.10", 1, "Switch", ["DPT1.001"])],
                [_co_link("co-1", "1/2/3")],
            ),
        )

        imported_devices, imported_comm_objects = await knxproj_api._import_knx_devices_and_comm_objects(
            file_bytes=b"dummy",
            password="secret",
            db=db,
            now="2026-06-09T10:00:00+00:00",
        )

        assert imported_devices == 1
        assert imported_comm_objects == 1
        assert calls == [(knxproj_api.parse_knxproj_devices, (b"dummy", "secret"), {})]
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_import_knxproj_persists_devices_comm_objects_and_links(monkeypatch: pytest.MonkeyPatch):
    db = Database(":memory:")
    await db.connect()
    try:
        monkeypatch.setattr(knxproj_api, "parse_knxproj_with_style", lambda *_args, **_kwargs: ([_ga("1/2/3")], "ThreeLevel"))
        monkeypatch.setattr(knxproj_api, "parse_knxproj_locations", lambda *_args, **_kwargs: ([], []))
        monkeypatch.setattr(knxproj_api, "parse_knxproj_trades", lambda *_args, **_kwargs: [])
        monkeypatch.setattr(
            knxproj_api,
            "parse_knxproj_devices",
            lambda *_args, **_kwargs: (
                [_device("dev-1", "1.1.10", "Kitchen Actuator")],
                [_co("co-1", "1.1.10", 1, "Switch", ["DPT1.001"])],
                [_co_link("co-1", "1/2/3")],
            ),
        )

        file = UploadFile(filename="project.knxproj", file=BytesIO(b"dummy"))
        result = await knxproj_api.import_knxproj_file(file=file, password=None, adapter_name=None, direction="SOURCE", _user="admin", db=db)
        assert result.imported == 1

        row = await db.fetchone("SELECT individual_address, name, product_name, product_refid FROM knx_devices WHERE id='dev-1'")
        assert row is not None
        assert row["individual_address"] == "1.1.10"
        assert row["name"] == "Kitchen Actuator"
        assert row["product_name"] == "Acme"
        assert row["product_refid"] == "ORD-1"

        co_row = await db.fetchone("SELECT id, device_id, number, datapoint_type FROM knx_comm_objects WHERE id='co-1'")
        assert co_row is not None
        assert co_row["device_id"] == "dev-1"
        assert co_row["number"] == "1"
        assert co_row["datapoint_type"] == "DPT1.001"

        link_row = await db.fetchone("SELECT comm_object_id, ga_address FROM knx_co_ga_links WHERE comm_object_id='co-1'")
        assert link_row is not None
        assert link_row["ga_address"] == "1/2/3"
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_import_knxproj_persists_device_space_links(monkeypatch: pytest.MonkeyPatch):
    db = Database(":memory:")
    await db.connect()
    try:
        await db.execute(
            """INSERT INTO knx_locations (id, parent_id, name, space_type, sort_order, imported_at)
               VALUES ('space-1', NULL, 'Kitchen', 'Room', 1, '2026-06-09T10:00:00+00:00')"""
        )
        await db.commit()

        monkeypatch.setattr(
            knxproj_api,
            "parse_knxproj_devices",
            lambda *_args, **_kwargs: (
                [
                    _device("dev-1", "1.1.10", "Kitchen Actuator", space_id="space-1"),
                    _device("dev-2", "1.1.11", "Unknown Room Actuator", space_id="missing-space"),
                    _device("dev-without-pa", "", "Unassigned Device", space_id="space-1"),
                ],
                [],
                [],
            ),
        )

        imported_devices, imported_comm_objects = await knxproj_api._import_knx_devices_and_comm_objects(
            file_bytes=b"dummy",
            password=None,
            db=db,
            now="2026-06-09T10:00:00+00:00",
        )

        assert imported_devices == 3
        assert imported_comm_objects == 0
        rows = await db.fetchall("SELECT space_id, device_id FROM knx_space_device_links ORDER BY device_id")
        assert [(row["space_id"], row["device_id"]) for row in rows] == [("space-1", "dev-1")]
        skipped = await db.fetchone("SELECT id FROM knx_devices WHERE id='dev-without-pa'")
        assert skipped is None
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_import_knxproj_replaces_device_snapshot_on_reimport(monkeypatch: pytest.MonkeyPatch):
    db = Database(":memory:")
    await db.connect()
    try:
        monkeypatch.setattr(knxproj_api, "parse_knxproj_with_style", lambda *_args, **_kwargs: ([_ga("1/2/3")], "ThreeLevel"))
        monkeypatch.setattr(knxproj_api, "parse_knxproj_locations", lambda *_args, **_kwargs: ([], []))
        monkeypatch.setattr(knxproj_api, "parse_knxproj_trades", lambda *_args, **_kwargs: [])

        state = {"name": "Version A", "co": "co-a"}

        def _parse_devices(*_args, **_kwargs):
            return (
                [_device("dev-1", "1.1.10", state["name"])],
                [_co(state["co"], "1.1.10", 1, "Switch", ["DPT1.001"])],
                [_co_link(state["co"], "1/2/3")],
            )

        monkeypatch.setattr(knxproj_api, "parse_knxproj_devices", _parse_devices)

        file = UploadFile(filename="project.knxproj", file=BytesIO(b"dummy"))
        await knxproj_api.import_knxproj_file(file=file, password=None, adapter_name=None, direction="SOURCE", _user="admin", db=db)

        state["name"] = "Version B"
        state["co"] = "co-b"
        file2 = UploadFile(filename="project.knxproj", file=BytesIO(b"dummy-v2"))
        await knxproj_api.import_knxproj_file(file=file2, password=None, adapter_name=None, direction="SOURCE", _user="admin", db=db)

        row = await db.fetchone("SELECT name FROM knx_devices WHERE id='dev-1'")
        assert row["name"] == "Version B"

        count_row = await db.fetchone("SELECT COUNT(*) AS n FROM knx_comm_objects")
        assert count_row["n"] == 1
        only_co = await db.fetchone("SELECT id FROM knx_comm_objects")
        assert only_co["id"] == "co-b"
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_device_reimport_preserves_manual_hierarchy_links(monkeypatch: pytest.MonkeyPatch):
    db = Database(":memory:")
    await db.connect()
    try:
        monkeypatch.setattr(knxproj_api, "parse_knxproj_with_style", lambda *_args, **_kwargs: ([_ga("1/2/3")], "ThreeLevel"))
        monkeypatch.setattr(knxproj_api, "parse_knxproj_locations", lambda *_args, **_kwargs: ([], []))
        monkeypatch.setattr(knxproj_api, "parse_knxproj_trades", lambda *_args, **_kwargs: [])
        monkeypatch.setattr(
            knxproj_api,
            "parse_knxproj_devices",
            lambda *_args, **_kwargs: (
                [_device("dev-1", "1.1.10", "Kitchen Actuator")],
                [],
                [],
            ),
        )

        file = UploadFile(filename="project.knxproj", file=BytesIO(b"dummy"))
        await knxproj_api.import_knxproj_file(file=file, password=None, adapter_name=None, direction="SOURCE", _user="admin", db=db)

        await db.execute(
            """INSERT INTO hierarchy_trees (id, name, description, source, created_at, updated_at)
               VALUES ('tree-1', 'Gebäude', '', '', '2026-06-09T10:00:00+00:00', '2026-06-09T10:00:00+00:00')"""
        )
        await db.execute(
            """INSERT INTO hierarchy_nodes
               (id, tree_id, parent_id, name, description, node_order, icon, created_at, updated_at)
               VALUES ('node-1', 'tree-1', NULL, 'Küche', '', 0, NULL, '2026-06-09T10:00:00+00:00', '2026-06-09T10:00:00+00:00')"""
        )
        await db.execute(
            """INSERT INTO hierarchy_device_links (id, node_id, device_id, created_at)
               VALUES ('hdl-1', 'node-1', 'dev-1', '2026-06-09T10:00:00+00:00')"""
        )
        await db.commit()

        file2 = UploadFile(filename="project.knxproj", file=BytesIO(b"dummy-v2"))
        await knxproj_api.import_knxproj_file(file=file2, password=None, adapter_name=None, direction="SOURCE", _user="admin", db=db)

        row = await db.fetchone("SELECT node_id, device_id FROM hierarchy_device_links")
        assert row is not None
        assert (row["node_id"], row["device_id"]) == ("node-1", "dev-1")
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_device_import_skips_invalid_comm_objects(monkeypatch: pytest.MonkeyPatch):
    db = Database(":memory:")
    await db.connect()
    try:
        monkeypatch.setattr(
            knxproj_api,
            "parse_knxproj_devices",
            lambda *_args, **_kwargs: (
                [_device("dev-1", "1.1.10", "Kitchen Actuator")],
                [
                    _co("", "1.1.10", 1, "Missing ID", ["DPT1.001"]),
                    _co("co-missing-device", "1.1.11", 2, "Missing Device", ["DPT1.001"]),
                    _co("co-valid", "1.1.10", 3, "Valid", ["DPT1.001"]),
                ],
                [
                    _co_link("", "1/2/3"),
                    _co_link("co-missing-device", "1/2/4"),
                    _co_link("co-valid", "1/2/5"),
                ],
            ),
        )

        imported_devices, imported_comm_objects = await knxproj_api._import_knx_devices_and_comm_objects(
            file_bytes=b"dummy",
            password=None,
            db=db,
            now="2024-01-01T00:00:00Z",
        )

        assert imported_devices == 1
        assert imported_comm_objects == 1
        comm_rows = await db.fetchall("SELECT id FROM knx_comm_objects ORDER BY id")
        assert [row["id"] for row in comm_rows] == ["co-valid"]
        link_rows = await db.fetchall("SELECT comm_object_id, ga_address FROM knx_co_ga_links ORDER BY ga_address")
        assert [(row["comm_object_id"], row["ga_address"]) for row in link_rows] == [("co-valid", "1/2/5")]
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_failed_device_snapshot_rolls_back_before_adapter_import_commit(monkeypatch: pytest.MonkeyPatch):
    db = Database(":memory:")
    await db.connect()
    try:
        await db.execute(
            """INSERT INTO adapter_instances (id, adapter_type, name, config, enabled, created_at, updated_at)
               VALUES ('inst-1', 'KNX', 'knx-main', '{}', 1, '2024-01-01T00:00:00Z', '2024-01-01T00:00:00Z')"""
        )
        await db.execute(
            """INSERT INTO knx_group_addresses (address, name, description, dpt, imported_at)
               VALUES ('1/2/3', 'Existing GA', '', 'DPT1.001', '2024-01-01T00:00:00Z')"""
        )
        await db.execute(
            """INSERT INTO knx_devices
                   (id, individual_address, name, description, product_name, product_refid, hardware2program_refid, imported_at)
               VALUES ('dev-old', '1.1.10', 'Old Snapshot', '', 'Acme', 'OLD', 'APP-OLD', '2024-01-01T00:00:00Z')"""
        )
        await db.execute(
            """INSERT INTO knx_comm_objects
                   (id, device_id, number, name, text, function_text, datapoint_type, imported_at)
               VALUES ('co-old', 'dev-old', '1', 'Old KO', '', '', 'DPT1.001', '2024-01-01T00:00:00Z')"""
        )
        await db.execute("INSERT INTO knx_co_ga_links (comm_object_id, ga_address) VALUES ('co-old', '1/2/3')")
        await db.commit()

        monkeypatch.setattr(knxproj_api, "parse_knxproj_with_style", lambda *_args, **_kwargs: ([_ga("1/2/3")], "ThreeLevel"))
        monkeypatch.setattr(knxproj_api, "parse_knxproj_locations", lambda *_args, **_kwargs: ([], []))
        monkeypatch.setattr(knxproj_api, "parse_knxproj_trades", lambda *_args, **_kwargs: [])
        monkeypatch.setattr(
            knxproj_api,
            "parse_knxproj_devices",
            lambda *_args, **_kwargs: (
                [
                    _device("dev-new-a", "1.1.10", "New Snapshot A"),
                    _device("dev-new-b", "1.1.10", "New Snapshot B"),
                ],
                [_co("co-new", "1.1.10", 1, "New KO", ["DPT1.001"])],
                [_co_link("co-new", "1/2/3")],
            ),
        )

        file = UploadFile(filename="project.knxproj", file=BytesIO(b"dummy"))
        result = await knxproj_api.import_knxproj_file(
            file=file,
            password=None,
            adapter_name="knx-main",
            direction="SOURCE",
            _user="admin",
            db=db,
        )

        assert result.created == 1
        device = await db.fetchone("SELECT id, name FROM knx_devices WHERE individual_address = '1.1.10'")
        assert device["id"] == "dev-old"
        assert device["name"] == "Old Snapshot"
        link = await db.fetchone("SELECT comm_object_id FROM knx_co_ga_links WHERE ga_address = '1/2/3'")
        assert link["comm_object_id"] == "co-old"
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_bulk_import_datapoints_updates_existing_and_adds_new_records(monkeypatch: pytest.MonkeyPatch):
    db = MagicMock()
    db.fetchone = AsyncMock(return_value={"id": "inst-1", "adapter_type": "KNX"})
    db.fetchall = AsyncMock(
        return_value=[
            {
                "id": "binding-1",
                "address": "1/1/1",
                "reads": 1,
                "dpt": "DPT1.001",
                "datapoint_id": "dp-1",
                "config": '{"group_address":"1/1/1"}',
                "direction": "SOURCE",
                "value_map": None,
                "value_formula": None,
                "is_knx": 1,
                "imported_address": None,
                "imported_dpt": None,
                "adapter_type": "KNX",
                "dpt_id": None,
                "data_type": "BOOLEAN",
                "unit": None,
            }
        ],
    )
    db.executemany = AsyncMock()
    db.commit = AsyncMock()

    class _Dpt:
        dpt_id = "DPT1.001"
        data_type = "BOOLEAN"
        unit = None

    def _raise_registry():
        raise RuntimeError("registry unavailable")

    async def _noop_reload(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        "obs.adapters.knx.dpt_registry.DPTRegistry.get",
        lambda _dpt: _Dpt(),
    )
    monkeypatch.setattr("obs.core.registry.get_registry", _raise_registry)
    monkeypatch.setattr("obs.adapters.registry.reload_instance_bindings", _noop_reload)

    records = [
        SimpleNamespace(address="1/1/1", name="Existing GA", dpt="DPT1.002"),
        SimpleNamespace(address="1/1/2", name="New GA", dpt=None),
    ]
    created, updated, skipped_system, skipped_state, kept_dpt = await knxproj_api._bulk_import_datapoints(
        records=records,
        adapter_name="knx-main",
        direction="SOURCE",
        db=db,
        now="2026-06-10T00:00:00+00:00",
    )

    assert created == 1
    assert updated == 1
    assert (skipped_system, skipped_state, kept_dpt) == (0, 0, 0)
    assert db.executemany.await_count == 5
    assert db.commit.await_count == 1


@pytest.mark.asyncio
async def test_bulk_import_datapoints_adapter_instance_missing(monkeypatch: pytest.MonkeyPatch):
    db = MagicMock()
    db.fetchone = AsyncMock(return_value=None)

    with pytest.raises(HTTPException) as exc_info:
        await knxproj_api._bulk_import_datapoints(
            records=[],
            adapter_name="missing",
            direction="SOURCE",
            db=db,
            now="2026-06-10T00:00:00+00:00",
        )

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_import_knx_devices_and_comm_objects_returns_zero_when_schema_missing(monkeypatch: pytest.MonkeyPatch):
    db = Database(":memory:")
    await db.connect()
    await db.commit()

    async def _schema_not_ready(_db_arg):
        return False

    parse_calls = []

    def _parse_calls_not_expected(*_args, **_kwargs):
        parse_calls.append(True)
        return ([], [], [])

    monkeypatch.setattr(knxproj_api, "_knx_device_schema_ready", _schema_not_ready)
    monkeypatch.setattr(knxproj_api, "parse_knxproj_devices", _parse_calls_not_expected)

    try:
        imported_devices, imported_comm_objects = await knxproj_api._import_knx_devices_and_comm_objects(
            file_bytes=b"dummy",
            password=None,
            db=db,
            now="2026-06-10T00:00:00+00:00",
        )
        assert imported_devices == 0
        assert imported_comm_objects == 0
        assert parse_calls == []
    finally:
        await db.disconnect()

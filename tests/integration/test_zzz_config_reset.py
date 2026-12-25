"""Integration Tests — Config Reset / Clear Endpoints

These tests MUST run last (filename starts with zzz) because the endpoints
are destructive: they wipe all bindings, datapoints, logic graphs, adapter
instances, or everything at once.  All prior tests will have completed before
this file runs.

Covers:
  DELETE /api/v1/config/reset/bindings    clear all bindings
  DELETE /api/v1/config/reset/logic       clear all logic graphs
  DELETE /api/v1/config/reset/adapters    clear all adapter instances + bindings
  DELETE /api/v1/config/reset/datapoints  clear all datapoints + bindings
  DELETE /api/v1/config/reset             factory reset (runs last)
"""

from __future__ import annotations

import uuid

import pytest

from obs.core.system_datapoints import SYSTEM_DATAPOINTS

pytestmark = pytest.mark.integration

_ADAPTER_TYPE = "ANWESENHEITSSIMULATION"


async def _create_dp(client, auth_headers) -> dict:
    resp = await client.post(
        "/api/v1/datapoints/",
        json={"name": f"ResetDP-{uuid.uuid4().hex[:8]}", "data_type": "FLOAT"},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_instance(client, auth_headers) -> dict:
    resp = await client.post(
        "/api/v1/adapters/instances",
        json={
            "adapter_type": _ADAPTER_TYPE,
            "name": f"ResetInst-{uuid.uuid4().hex[:8]}",
            "config": {},
            "enabled": False,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_binding(client, auth_headers, dp_id: str, inst_id: str) -> dict:
    resp = await client.post(
        f"/api/v1/datapoints/{dp_id}/bindings",
        json={"adapter_instance_id": inst_id, "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_graph(client, auth_headers) -> dict:
    resp = await client.post(
        "/api/v1/logic/graphs",
        json={"name": f"ResetGraph-{uuid.uuid4().hex[:8]}", "description": "", "enabled": True, "flow_data": {"nodes": [], "edges": []}},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# DELETE /config/reset/bindings
# ---------------------------------------------------------------------------


async def test_clear_bindings_requires_admin(client):
    resp = await client.delete("/api/v1/config/reset/bindings")
    assert resp.status_code == 401


async def test_clear_bindings_success(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)
    await _create_binding(client, auth_headers, dp["id"], inst["id"])

    resp = await client.delete("/api/v1/config/reset/bindings", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert "deleted" in body
    assert body["deleted"] >= 1
    assert body["errors"] == []


async def test_clear_bindings_result_shape(client, auth_headers):
    resp = await client.delete("/api/v1/config/reset/bindings", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert "deleted" in body
    assert "errors" in body


async def test_clear_bindings_leaves_datapoints_intact(client, auth_headers):
    dp = await _create_dp(client, auth_headers)

    await client.delete("/api/v1/config/reset/bindings", headers=auth_headers)

    get_resp = await client.get(f"/api/v1/datapoints/{dp['id']}", headers=auth_headers)
    assert get_resp.status_code == 200


# ---------------------------------------------------------------------------
# DELETE /config/reset/logic
# ---------------------------------------------------------------------------


async def test_clear_logic_requires_admin(client):
    resp = await client.delete("/api/v1/config/reset/logic")
    assert resp.status_code == 401


async def test_clear_logic_success(client, auth_headers):
    graph = await _create_graph(client, auth_headers)

    resp = await client.delete("/api/v1/config/reset/logic", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted"] >= 1
    assert body["errors"] == []

    get_resp = await client.get(f"/api/v1/logic/graphs/{graph['id']}", headers=auth_headers)
    assert get_resp.status_code == 404


async def test_clear_logic_result_shape(client, auth_headers):
    resp = await client.delete("/api/v1/config/reset/logic", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert "deleted" in body
    assert "errors" in body


# ---------------------------------------------------------------------------
# DELETE /config/reset/adapters
# ---------------------------------------------------------------------------


async def test_clear_adapters_requires_admin(client):
    resp = await client.delete("/api/v1/config/reset/adapters")
    assert resp.status_code == 401


async def test_clear_adapters_success(client, auth_headers):
    inst = await _create_instance(client, auth_headers)
    dp = await _create_dp(client, auth_headers)
    await _create_binding(client, auth_headers, dp["id"], inst["id"])

    resp = await client.delete("/api/v1/config/reset/adapters", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted"] >= 1
    assert body["errors"] == []

    get_resp = await client.get(f"/api/v1/adapters/instances/{inst['id']}", headers=auth_headers)
    assert get_resp.status_code == 404


async def test_clear_adapters_also_removes_bindings(client, auth_headers):
    inst = await _create_instance(client, auth_headers)
    dp = await _create_dp(client, auth_headers)
    await _create_binding(client, auth_headers, dp["id"], inst["id"])

    resp = await client.delete("/api/v1/config/reset/adapters", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["bindings_deleted"] >= 1


# ---------------------------------------------------------------------------
# DELETE /config/reset/datapoints
# ---------------------------------------------------------------------------


async def test_clear_datapoints_requires_admin(client):
    resp = await client.delete("/api/v1/config/reset/datapoints")
    assert resp.status_code == 401


async def test_clear_datapoints_success(client, auth_headers):
    dp = await _create_dp(client, auth_headers)

    resp = await client.delete("/api/v1/config/reset/datapoints", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted"] >= 1
    assert body["errors"] == []

    get_resp = await client.get(f"/api/v1/datapoints/{dp['id']}", headers=auth_headers)
    assert get_resp.status_code == 404
    for definition in SYSTEM_DATAPOINTS:
        assert (await client.get(f"/api/v1/datapoints/{definition.id}", headers=auth_headers)).status_code == 200


async def test_clear_datapoints_result_shape(client, auth_headers):
    resp = await client.delete("/api/v1/config/reset/datapoints", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert "deleted" in body
    assert "bindings_deleted" in body
    assert "errors" in body


# ---------------------------------------------------------------------------
# DELETE /config/reset  (factory reset — runs absolutely last)
# ---------------------------------------------------------------------------


async def test_factory_reset_requires_admin(client):
    resp = await client.delete("/api/v1/config/reset")
    assert resp.status_code == 401


async def test_factory_reset_success(client, auth_headers):
    from obs.logic.manager import get_logic_manager

    get_logic_manager().update_app_config({"timezone": "UTC", "date_format": "yyyy", "time_format": "H", "language": "en"})
    resp = await client.delete("/api/v1/config/reset", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert "datapoints_deleted" in body
    assert "bindings_deleted" in body
    assert "adapter_instances_deleted" in body
    assert "logic_graphs_deleted" in body
    assert "errors" in body
    assert get_logic_manager()._app_config == {
        "timezone": "Europe/Zurich",
        "date_format": "dd.MM.yyyy",
        "time_format": "HH:mm:ss",
        "language": "de",
        "region_format": "auto",
        "currency": "auto",
    }


async def test_factory_reset_keeps_the_update_channel(client, auth_headers):
    from obs.db.database import get_db

    before = (await client.get("/api/v1/system/update-status", headers=auth_headers)).json()["channel"]
    await client.put("/api/v1/system/update-channel", json={"channel": "pre-release"}, headers=auth_headers)
    try:
        resp = await client.delete("/api/v1/config/reset", headers=auth_headers)
        assert resp.status_code == 200
        row = await get_db().fetchone("SELECT value FROM app_settings WHERE key = 'update.channel'")
        assert row["value"] == "pre-release"
    finally:
        await client.put("/api/v1/system/update-channel", json={"channel": before}, headers=auth_headers)


async def test_factory_reset_keeps_the_telemetry_decision(client, auth_headers):
    from obs.db.database import get_db

    key = "telemetry.basic_consent"
    await get_db().execute_and_commit("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, 'false')", (key,))
    try:
        assert (await client.delete("/api/v1/config/reset", headers=auth_headers)).status_code == 200
        row = await get_db().fetchone("SELECT value FROM app_settings WHERE key = ?", (key,))
        assert row["value"] == "false"
    finally:
        await get_db().execute_and_commit("DELETE FROM app_settings WHERE key = ?", (key,))


async def test_factory_reset_leaves_db_empty(client, auth_headers):
    await client.delete("/api/v1/config/reset", headers=auth_headers)

    dp_resp = await client.get("/api/v1/datapoints/", headers=auth_headers)
    assert dp_resp.status_code == 200
    # Only the backend-managed system DataPoints (#1370) survive a factory reset.
    assert {item["id"] for item in dp_resp.json()["items"]} == {str(d.id) for d in SYSTEM_DATAPOINTS}

    inst_resp = await client.get("/api/v1/adapters/instances", headers=auth_headers)
    assert inst_resp.json() == []

    ga_resp = await client.get("/api/v1/knxproj/group-addresses", headers=auth_headers)
    assert ga_resp.json()["total"] == 0


async def test_factory_reset_clears_knx_health(client, auth_headers):
    """Monitoring, check states and diagnostic events go, in the tables and in memory (#1474)."""
    from obs.db.database import get_db
    from obs.knx_health.service import get_knx_health

    resp = await client.put("/api/v1/knx/health/devices/1.1.99/monitoring", json={"method": "pa_check"}, headers=auth_headers)
    assert resp.status_code == 200
    resp = await client.put(
        "/api/v1/knx/health/group-addresses/monitoring", json={"group_address": "1/2/99", "method": "ga_read"}, headers=auth_headers
    )
    assert resp.status_code == 200
    await client.delete("/api/v1/config/reset", headers=auth_headers)

    db = get_db()
    for table in (
        "knx_device_monitoring",
        "knx_device_check_state",
        "knx_ga_monitoring",
        "knx_ga_check_state",
        "knx_diagnostic_events",
        "knx_device_observations",
    ):
        row = await db.fetchone(f"SELECT COUNT(*) AS n FROM {table}")
        assert row["n"] == 0, table
    assert get_knx_health().monitoring_for("1.1.99").method == "none"
    assert get_knx_health().monitored_group_addresses() == []

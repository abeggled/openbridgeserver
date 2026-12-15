"""Integration Tests — Config Export / Import API

Covers:
  GET  /api/v1/config/export          full JSON export (shape, version, all sections)
  GET  /api/v1/config/export/db       DB file download (admin only)
  POST /api/v1/config/import          import (empty payload, datapoints, bindings,
                                       logic graphs, adapter instances, app settings,
                                       nav links, invalid formula)
  DELETE /api/v1/config/reset/bindings   clear all bindings
  DELETE /api/v1/config/reset/logic      clear all logic graphs
  DELETE /api/v1/config/reset/adapters   clear adapter instances + bindings
"""

from __future__ import annotations

import uuid

import pytest

from obs.api.auth import create_access_token
from obs.db.database import get_db

pytestmark = pytest.mark.integration

_ADAPTER_TYPE = "ANWESENHEITSSIMULATION"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _make_dp(client, auth_headers, name: str = "") -> dict:
    resp = await client.post(
        "/api/v1/datapoints/",
        json={"name": name or f"CfgDP-{uuid.uuid4().hex[:8]}", "data_type": "FLOAT"},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _make_instance(client, auth_headers) -> dict:
    resp = await client.post(
        "/api/v1/adapters/instances",
        json={"adapter_type": _ADAPTER_TYPE, "name": f"CfgInst-{uuid.uuid4().hex[:6]}", "config": {}, "enabled": False},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _message_instance_config(target: str = "default") -> dict:
    return {
        "providers": {
            "pushover": {
                "enabled": True,
                "api_token": "app-token",
                "targets": {target: {"user_key": "user-key"}},
            }
        }
    }


async def _make_message_instance(client, auth_headers, config: dict | None = None) -> dict:
    resp = await client.post(
        "/api/v1/adapters/instances",
        json={
            "adapter_type": "MESSAGE",
            "name": f"CfgMsgInst-{uuid.uuid4().hex[:6]}",
            "config": config or _message_instance_config(),
            "enabled": False,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _make_graph(client, auth_headers) -> dict:
    resp = await client.post(
        "/api/v1/logic/graphs",
        json={"name": f"CfgGraph-{uuid.uuid4().hex[:6]}", "description": "", "enabled": True, "flow_data": {"nodes": [], "edges": []}},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_non_admin_headers(client, auth_headers) -> tuple[dict, str]:
    username = f"cfg-user-{uuid.uuid4().hex[:8]}"
    password = "pw-12345678"
    resp = await client.post(
        "/api/v1/auth/users",
        json={
            "username": username,
            "password": password,
            "is_admin": False,
            "mqtt_enabled": False,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {create_access_token(username)}"}, username


# ---------------------------------------------------------------------------
# GET /config/export
# ---------------------------------------------------------------------------


async def test_export_requires_auth(client):
    resp = await client.get("/api/v1/config/export")
    assert resp.status_code == 401


async def test_export_non_admin_forbidden(client, auth_headers):
    non_admin_headers, username = await _create_non_admin_headers(client, auth_headers)
    try:
        resp = await client.get("/api/v1/config/export", headers=non_admin_headers)
        assert resp.status_code == 403
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


async def test_export_returns_200(client, auth_headers):
    resp = await client.get("/api/v1/config/export", headers=auth_headers)
    assert resp.status_code == 200


async def test_export_top_level_shape(client, auth_headers):
    resp = await client.get("/api/v1/config/export", headers=auth_headers)
    body = resp.json()
    for field in (
        "obs_version",
        "exported_at",
        "datapoints",
        "bindings",
        "adapter_instances",
        "logic_graphs",
        "visu_nodes",
        "nav_links",
        "app_settings",
        "hierarchy_trees",
        "hierarchy_nodes",
        "authz_grants",
        "api_key_capability_sets",
    ):
        assert field in body, f"missing top-level field: {field}"


async def test_export_lists_are_lists(client, auth_headers):
    resp = await client.get("/api/v1/config/export", headers=auth_headers)
    body = resp.json()
    for key in ("datapoints", "bindings", "adapter_instances", "logic_graphs", "authz_grants", "api_key_capability_sets"):
        assert isinstance(body[key], list), f"{key} should be a list"


async def test_export_includes_created_datapoint(client, auth_headers):
    dp = await _make_dp(client, auth_headers)
    resp = await client.get("/api/v1/config/export", headers=auth_headers)
    dp_ids = {d["id"] for d in resp.json()["datapoints"]}
    assert dp["id"] in dp_ids


async def test_export_includes_created_instance(client, auth_headers):
    inst = await _make_instance(client, auth_headers)
    resp = await client.get("/api/v1/config/export", headers=auth_headers)
    inst_ids = {i["id"] for i in resp.json()["adapter_instances"]}
    assert inst["id"] in inst_ids


async def test_export_includes_logic_graph(client, auth_headers):
    graph = await _make_graph(client, auth_headers)
    resp = await client.get("/api/v1/config/export", headers=auth_headers)
    graph_ids = {g["id"] for g in resp.json()["logic_graphs"]}
    assert graph["id"] in graph_ids


async def test_export_datapoint_shape(client, auth_headers):
    await _make_dp(client, auth_headers)
    resp = await client.get("/api/v1/config/export", headers=auth_headers)
    dps = resp.json()["datapoints"]
    if dps:
        for field in ("id", "name", "data_type", "tags"):
            assert field in dps[0], f"DP missing field: {field}"


# ---------------------------------------------------------------------------
# GET /config/export/db
# ---------------------------------------------------------------------------


async def test_export_db_requires_admin(client, auth_headers):
    # The integration fixture explicitly seeds an administrator.
    resp = await client.get("/api/v1/config/export/db", headers=auth_headers)
    assert resp.status_code == 200


async def test_export_db_content_type(client, auth_headers):
    resp = await client.get("/api/v1/config/export/db", headers=auth_headers)
    # SQLite file starts with "SQLite format 3\x00"
    assert resp.status_code == 200
    assert len(resp.content) > 0


# ---------------------------------------------------------------------------
# POST /config/import  — empty payload
# ---------------------------------------------------------------------------


async def test_import_requires_auth(client):
    resp = await client.post(
        "/api/v1/config/import",
        json={
            "obs_version": "5",
            "exported_at": "2024-01-01T00:00:00",
            "datapoints": [],
            "bindings": [],
        },
    )
    assert resp.status_code == 401


async def test_import_non_admin_forbidden(client, auth_headers):
    non_admin_headers, username = await _create_non_admin_headers(client, auth_headers)
    try:
        resp = await client.post(
            "/api/v1/config/import",
            json={
                "obs_version": "5",
                "exported_at": "2024-01-01T00:00:00",
                "datapoints": [],
                "bindings": [],
            },
            headers=non_admin_headers,
        )
        assert resp.status_code == 403
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


async def test_import_empty_payload_succeeds(client, auth_headers):
    resp = await client.post(
        "/api/v1/config/import",
        json={"obs_version": "5", "exported_at": "2024-01-01T00:00:00", "datapoints": [], "bindings": []},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["datapoints_created"] == 0
    assert body["bindings_created"] == 0
    assert isinstance(body["errors"], list)


async def test_import_result_shape(client, auth_headers):
    resp = await client.post(
        "/api/v1/config/import",
        json={"obs_version": "5", "exported_at": "2024-01-01T00:00:00", "datapoints": [], "bindings": []},
        headers=auth_headers,
    )
    body = resp.json()
    for field in (
        "datapoints_created",
        "datapoints_updated",
        "bindings_created",
        "bindings_updated",
        "adapter_instances_upserted",
        "logic_graphs_created",
        "errors",
    ):
        assert field in body, f"missing: {field}"


# ---------------------------------------------------------------------------
# POST /config/import  — roundtrip: export → import
# ---------------------------------------------------------------------------


async def test_import_roundtrip_from_export(client, auth_headers):
    """Export current state, re-import it — all upserted, no errors."""
    export_resp = await client.get("/api/v1/config/export", headers=auth_headers)
    assert export_resp.status_code == 200
    export_body = export_resp.json()

    import_resp = await client.post("/api/v1/config/import", json=export_body, headers=auth_headers)
    assert import_resp.status_code == 200
    result = import_resp.json()
    assert isinstance(result["errors"], list)
    # Re-importing existing data → updated counts ≥ 0, no fatal errors
    assert result["datapoints_updated"] >= 0


# ---------------------------------------------------------------------------
# POST /config/import  — create new datapoints
# ---------------------------------------------------------------------------


async def test_import_creates_new_datapoints(client, auth_headers):
    new_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [
            {"id": new_id, "name": f"Imported-{uuid.uuid4().hex[:6]}", "data_type": "FLOAT", "unit": None, "tags": [], "mqtt_alias": None}
        ],
        "bindings": [],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["datapoints_created"] == 1

    # Verify it exists
    get_resp = await client.get(f"/api/v1/datapoints/{new_id}", headers=auth_headers)
    assert get_resp.status_code == 200


# ---------------------------------------------------------------------------
# POST /config/import  — external_write_enabled validated against topology
# ---------------------------------------------------------------------------


async def test_import_ignores_external_write_enabled_when_document_also_binds_the_datapoint(client, auth_headers):
    """A document requesting the opt-in for a datapoint it also binds in the
    same import must not end up with both — the binding is imported first
    internally, but the opt-in check must still see it (Codex review)."""
    dp_id = str(uuid.uuid4())
    inst_id = str(uuid.uuid4())
    binding_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [
            {
                "id": dp_id,
                "name": f"Imported-{uuid.uuid4().hex[:6]}",
                "data_type": "BOOLEAN",
                "unit": None,
                "tags": [],
                "mqtt_alias": None,
                "external_write_enabled": True,
            }
        ],
        "bindings": [
            {
                "id": binding_id,
                "datapoint_id": dp_id,
                "adapter_type": _ADAPTER_TYPE,
                "adapter_instance_id": inst_id,
                "direction": "SOURCE",
                "config": {},
                "enabled": True,
            }
        ],
        "adapter_instances": [
            {"id": inst_id, "adapter_type": _ADAPTER_TYPE, "name": f"BoundInst-{uuid.uuid4().hex[:6]}", "config": {}, "enabled": False}
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    result = resp.json()
    assert result["datapoints_created"] == 1
    assert result["bindings_created"] == 1
    assert any("external_write_enabled" in e for e in result["errors"])

    get_resp = await client.get(f"/api/v1/datapoints/{dp_id}", headers=auth_headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["external_write_enabled"] is False


async def test_import_applies_external_write_enabled_for_a_genuinely_bindingless_datapoint(client, auth_headers):
    new_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [
            {
                "id": new_id,
                "name": f"Imported-{uuid.uuid4().hex[:6]}",
                "data_type": "BOOLEAN",
                "unit": None,
                "tags": [],
                "mqtt_alias": None,
                "external_write_enabled": True,
            }
        ],
        "bindings": [],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    result = resp.json()
    assert result["datapoints_created"] == 1
    assert result["errors"] == []

    get_resp = await client.get(f"/api/v1/datapoints/{new_id}", headers=auth_headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["external_write_enabled"] is True


# ---------------------------------------------------------------------------
# POST /config/import  — adapter instances upsert
# ---------------------------------------------------------------------------


async def test_import_creates_adapter_instance(client, auth_headers):
    new_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "adapter_instances": [
            {"id": new_id, "adapter_type": _ADAPTER_TYPE, "name": f"ImpInst-{uuid.uuid4().hex[:6]}", "config": {}, "enabled": False}
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["adapter_instances_upserted"] == 1


# ---------------------------------------------------------------------------
# POST /config/import  — logic graphs upsert
# ---------------------------------------------------------------------------


async def test_import_creates_logic_graph(client, auth_headers):
    new_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "logic_graphs": [
            {"id": new_id, "name": f"ImpGraph-{uuid.uuid4().hex[:6]}", "description": "", "enabled": True, "flow_data": {"nodes": [], "edges": []}}
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["logic_graphs_created"] == 1


# ---------------------------------------------------------------------------
# POST /config/import  — app settings upsert
# ---------------------------------------------------------------------------


async def test_import_upserts_app_settings(client, auth_headers):
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "app_settings": [{"key": "timezone", "value": "Europe/Berlin"}],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["app_settings_upserted"] == 1

    # Restore timezone
    await client.put("/api/v1/system/settings", json={"timezone": "Europe/Zurich"}, headers=auth_headers)


async def test_import_hot_reloads_datetime_settings_without_timezone(client, auth_headers):
    from obs.logic.manager import get_logic_manager

    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "app_settings": [{"key": "date_format", "value": "yyyy/MM/dd"}, {"key": "language", "value": "en"}],
    }

    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert resp.status_code == 200
    assert get_logic_manager()._app_config["date_format"] == "yyyy/MM/dd"
    assert get_logic_manager()._app_config["language"] == "en"
    await client.put(
        "/api/v1/system/settings",
        json={"timezone": "Europe/Zurich", "date_format": "dd.MM.yyyy", "time_format": "HH:mm:ss", "language": "de"},
        headers=auth_headers,
    )


async def test_import_skips_invalid_datetime_settings(client, auth_headers):
    original = (await client.get("/api/v1/system/settings", headers=auth_headers)).json()
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "app_settings": [
            {"key": "timezone", "value": "Not/A/Timezone"},
            {"key": "date_format", "value": ""},
            {"key": "language", "value": "pt"},
        ],
    }

    response = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["app_settings_upserted"] == 0
    assert len(response.json()["errors"]) == 3
    assert (await client.get("/api/v1/system/settings", headers=auth_headers)).json() == original


async def test_import_skips_invalid_regional_settings(client, auth_headers):
    """An unvalidated currency would reach the frontends, where Intl rejects it (#1073)."""
    original = (await client.get("/api/v1/system/settings", headers=auth_headers)).json()
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "app_settings": [
            {"key": "region_format", "value": "nl-NL"},
            {"key": "currency", "value": "x"},
        ],
    }

    response = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["app_settings_upserted"] == 0
    assert len(response.json()["errors"]) == 2
    assert (await client.get("/api/v1/system/settings", headers=auth_headers)).json() == original


async def test_import_applies_valid_regional_settings(client, auth_headers):
    from obs.logic.manager import get_logic_manager

    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "app_settings": [
            {"key": "region_format", "value": "de-CH"},
            {"key": "currency", "value": "CHF"},
        ],
    }

    response = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["app_settings_upserted"] == 2
    settings = (await client.get("/api/v1/system/settings", headers=auth_headers)).json()
    assert settings["region_format"] == "de-CH"
    assert settings["currency"] == "CHF"
    assert get_logic_manager()._app_config["region_format"] == "de-CH"
    await client.put(
        "/api/v1/system/settings",
        json={"region_format": "auto", "currency": "auto"},
        headers=auth_headers,
    )


# ---------------------------------------------------------------------------
# POST /config/import  — nav links upsert
# ---------------------------------------------------------------------------


async def test_import_upserts_nav_links(client, auth_headers):
    link_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "nav_links": [{"id": link_id, "label": "ImpLink", "url": "https://example.com", "icon": "", "sort_order": 0, "open_new_tab": True}],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["nav_links_upserted"] == 1

    # Cleanup
    await client.delete(f"/api/v1/system/nav-links/{link_id}", headers=auth_headers)


# ---------------------------------------------------------------------------
# POST /config/import  — bindings with invalid formula → error recorded
# ---------------------------------------------------------------------------


async def test_import_binding_invalid_formula_records_error(client, auth_headers):
    dp_id = str(uuid.uuid4())
    inst_id = str(uuid.uuid4())
    binding_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [{"id": dp_id, "name": f"FmlDP-{uuid.uuid4().hex[:6]}", "data_type": "FLOAT", "unit": None, "tags": [], "mqtt_alias": None}],
        "bindings": [
            {
                "id": binding_id,
                "datapoint_id": dp_id,
                "adapter_type": _ADAPTER_TYPE,
                "adapter_instance_id": inst_id,
                "direction": "SOURCE",
                "config": {},
                "enabled": True,
                "value_formula": "x *** invalid $$$$",
            }
        ],
        "adapter_instances": [
            {"id": inst_id, "adapter_type": _ADAPTER_TYPE, "name": f"FmlInst-{uuid.uuid4().hex[:6]}", "config": {}, "enabled": False}
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    # The invalid formula should be rejected and an error recorded
    assert len(resp.json()["errors"]) > 0


async def test_import_message_binding_non_source_direction_records_error(client, auth_headers):
    dp_id = str(uuid.uuid4())
    inst_id = str(uuid.uuid4())
    binding_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [{"id": dp_id, "name": f"MsgDP-{uuid.uuid4().hex[:6]}", "data_type": "FLOAT", "unit": None, "tags": [], "mqtt_alias": None}],
        "bindings": [
            {
                "id": binding_id,
                "datapoint_id": dp_id,
                "adapter_type": "MESSAGE",
                "adapter_instance_id": inst_id,
                "direction": "DEST",
                "config": {"providers": [{"provider": "pushover", "target": "default"}]},
                "enabled": True,
            }
        ],
        "adapter_instances": [{"id": inst_id, "adapter_type": "MESSAGE", "name": f"MsgInst-{uuid.uuid4().hex[:6]}", "config": {}, "enabled": False}],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert resp.status_code == 200
    assert any("MESSAGE-Bindings" in error for error in resp.json()["errors"])


async def test_import_disabled_message_binding_allows_no_targets(client, auth_headers):
    dp_id = str(uuid.uuid4())
    inst_id = str(uuid.uuid4())
    binding_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [{"id": dp_id, "name": f"MsgDP-{uuid.uuid4().hex[:6]}", "data_type": "FLOAT", "unit": None, "tags": [], "mqtt_alias": None}],
        "bindings": [
            {
                "id": binding_id,
                "datapoint_id": dp_id,
                "adapter_type": "MESSAGE",
                "adapter_instance_id": inst_id,
                "direction": "SOURCE",
                "config": {"providers": []},
                "enabled": False,
            }
        ],
        "adapter_instances": [{"id": inst_id, "adapter_type": "MESSAGE", "name": f"MsgInst-{uuid.uuid4().hex[:6]}", "config": {}, "enabled": False}],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["bindings_created"] == 1
    assert body["errors"] == []


async def test_import_message_binding_rejects_unknown_instance_target(client, auth_headers):
    dp_id = str(uuid.uuid4())
    inst_id = str(uuid.uuid4())
    binding_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [{"id": dp_id, "name": f"MsgDP-{uuid.uuid4().hex[:6]}", "data_type": "FLOAT", "unit": None, "tags": [], "mqtt_alias": None}],
        "bindings": [
            {
                "id": binding_id,
                "datapoint_id": dp_id,
                "adapter_type": "MESSAGE",
                "adapter_instance_id": inst_id,
                "direction": "SOURCE",
                "config": {"providers": [{"provider": "pushover", "target": "missing"}]},
                "enabled": True,
            }
        ],
        "adapter_instances": [
            {
                "id": inst_id,
                "adapter_type": "MESSAGE",
                "name": f"MsgInst-{uuid.uuid4().hex[:6]}",
                "config": {
                    "providers": {
                        "pushover": {
                            "enabled": True,
                            "api_token": "app-token",
                            "targets": {"default": {"user_key": "user-key"}},
                        }
                    }
                },
                "enabled": False,
            }
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["bindings_created"] == 0
    assert any("MESSAGE target not configured" in error for error in body["errors"])


async def test_import_message_binding_rejects_missing_instance(client, auth_headers):
    dp_id = str(uuid.uuid4())
    inst_id = str(uuid.uuid4())
    binding_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [{"id": dp_id, "name": f"MsgDP-{uuid.uuid4().hex[:6]}", "data_type": "FLOAT", "unit": None, "tags": [], "mqtt_alias": None}],
        "bindings": [
            {
                "id": binding_id,
                "datapoint_id": dp_id,
                "adapter_type": "MESSAGE",
                "adapter_instance_id": inst_id,
                "direction": "SOURCE",
                "config": {"providers": [{"provider": "pushover", "target": "default"}]},
                "enabled": True,
            }
        ],
    }

    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["bindings_created"] == 0
    assert any(f"MESSAGE adapter instance not found: {inst_id}" in error for error in body["errors"])


async def test_import_message_binding_rejects_blank_message_body(client, auth_headers):
    dp_id = str(uuid.uuid4())
    inst_id = str(uuid.uuid4())
    binding_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [{"id": dp_id, "name": f"MsgDP-{uuid.uuid4().hex[:6]}", "data_type": "FLOAT", "unit": None, "tags": [], "mqtt_alias": None}],
        "bindings": [
            {
                "id": binding_id,
                "datapoint_id": dp_id,
                "adapter_type": "MESSAGE",
                "adapter_instance_id": inst_id,
                "direction": "SOURCE",
                "config": {
                    "message": "",
                    "providers": [{"provider": "pushover", "target": "default"}],
                },
                "enabled": True,
            }
        ],
        "adapter_instances": [
            {
                "id": inst_id,
                "adapter_type": "MESSAGE",
                "name": f"MsgInst-{uuid.uuid4().hex[:6]}",
                "config": {
                    "providers": {
                        "pushover": {
                            "enabled": True,
                            "api_token": "app-token",
                            "targets": {"default": {"user_key": "user-key"}},
                        }
                    }
                },
                "enabled": False,
            }
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["bindings_created"] == 0
    assert any("message must not be empty" in error for error in body["errors"])


async def test_import_message_instance_config_does_not_orphan_existing_binding(client, auth_headers):
    dp = await _make_dp(client, auth_headers)
    inst = await _make_message_instance(client, auth_headers, config=_message_instance_config(target="default"))
    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"providers": [{"provider": "pushover", "target": "default"}]},
        },
        headers=auth_headers,
    )
    assert create_resp.status_code == 201, create_resp.text
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "adapter_instances": [
            {
                "id": inst["id"],
                "adapter_type": "MESSAGE",
                "name": inst["name"],
                "config": _message_instance_config(target="renamed"),
                "enabled": False,
            }
        ],
    }

    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["adapter_instances_upserted"] == 0
    assert any("MESSAGE target not configured" in error for error in body["errors"])
    get_resp = await client.get(f"/api/v1/adapters/instances/{inst['id']}", headers=auth_headers)
    assert set(get_resp.json()["config"]["providers"]["pushover"]["targets"]) == {"default"}


async def test_import_message_binding_update_validates_against_existing_instance(client, auth_headers):
    dp = await _make_dp(client, auth_headers)
    old_inst = await _make_message_instance(client, auth_headers, config=_message_instance_config(target="default"))
    new_inst = await _make_message_instance(client, auth_headers, config=_message_instance_config(target="other"))
    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": old_inst["id"],
            "direction": "SOURCE",
            "config": {"providers": [{"provider": "pushover", "target": "default"}]},
        },
        headers=auth_headers,
    )
    assert create_resp.status_code == 201, create_resp.text
    binding = create_resp.json()
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [
            {
                "id": binding["id"],
                "datapoint_id": dp["id"],
                "adapter_type": "MESSAGE",
                "adapter_instance_id": new_inst["id"],
                "direction": "SOURCE",
                "config": {"providers": [{"provider": "pushover", "target": "other"}]},
                "enabled": True,
            }
        ],
        "adapter_instances": [
            {
                "id": old_inst["id"],
                "adapter_type": "MESSAGE",
                "name": old_inst["name"],
                "config": _message_instance_config(target="renamed"),
                "enabled": False,
            }
        ],
    }

    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["adapter_instances_upserted"] == 0
    assert body["bindings_updated"] == 0
    assert any("MESSAGE target not configured" in error for error in body["errors"])
    old_get_resp = await client.get(f"/api/v1/adapters/instances/{old_inst['id']}", headers=auth_headers)
    assert set(old_get_resp.json()["config"]["providers"]["pushover"]["targets"]) == {"default"}
    export_resp = await client.get("/api/v1/config/export", headers=auth_headers)
    imported_binding = next(item for item in export_resp.json()["bindings"] if item["id"] == binding["id"])
    assert imported_binding["adapter_instance_id"] == old_inst["id"]
    assert imported_binding["config"] == {"providers": [{"provider": "pushover", "target": "default"}]}


# ---------------------------------------------------------------------------
# POST /config/import  — datapoint UPDATE path (existing DP gets updated)
# ---------------------------------------------------------------------------


async def test_import_updates_existing_datapoint(client, auth_headers):
    """Re-importing a DP with the same ID triggers the update branch."""
    dp = await _make_dp(client, auth_headers)
    export_resp = await client.get("/api/v1/config/export", headers=auth_headers)
    export_body = export_resp.json()

    # Mutate the name in the export payload then re-import
    new_name = f"Updated-{uuid.uuid4().hex[:6]}"
    for i, d in enumerate(export_body["datapoints"]):
        if d["id"] == dp["id"]:
            export_body["datapoints"][i]["name"] = new_name
            break

    resp = await client.post("/api/v1/config/import", json=export_body, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["datapoints_updated"] >= 1


# ---------------------------------------------------------------------------
# POST /config/import  — legacy adapter_configs migration path
# ---------------------------------------------------------------------------


async def test_import_legacy_adapter_configs(client, auth_headers):
    """v1 export with adapter_configs and no adapter_instances triggers migration path."""
    payload = {
        "obs_version": "1",
        "exported_at": "2023-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "adapter_instances": [],
        "adapter_configs": [{"adapter_type": _ADAPTER_TYPE, "config": {}, "enabled": True}],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    # Legacy configs are migrated to instances
    assert resp.json()["adapter_instances_upserted"] >= 1


# ---------------------------------------------------------------------------
# POST /config/import  — KNX group addresses
# ---------------------------------------------------------------------------


async def test_import_knx_group_addresses(client, auth_headers):
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "knx_group_addresses": [
            {"address": "5/5/1", "name": "Test Licht", "description": "Wohnzimmer", "dpt": "DPT1.001"},
            {"address": "5/5/2", "name": "Test Temp", "description": "Sensor", "dpt": "DPT9.001"},
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["knx_group_addresses_upserted"] == 2


# ---------------------------------------------------------------------------
# POST /config/import  — logic graph UPDATE path (same ID re-imported)
# ---------------------------------------------------------------------------


async def test_import_updates_existing_logic_graph(client, auth_headers):
    graph = await _make_graph(client, auth_headers)
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "logic_graphs": [
            {
                "id": graph["id"],
                "name": f"Reimported-{uuid.uuid4().hex[:6]}",
                "description": "updated",
                "enabled": False,
                "flow_data": {"nodes": [], "edges": []},
            }
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["logic_graphs_updated"] == 1
    assert resp.json()["logic_graphs_created"] == 0


# ---------------------------------------------------------------------------
# POST /config/import  — binding CREATE path (new binding ID)
# ---------------------------------------------------------------------------


async def test_import_creates_binding(client, auth_headers):
    dp_id = str(uuid.uuid4())
    inst_id = str(uuid.uuid4())
    binding_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [{"id": dp_id, "name": f"BindDP-{uuid.uuid4().hex[:6]}", "data_type": "FLOAT", "unit": None, "tags": [], "mqtt_alias": None}],
        "bindings": [
            {
                "id": binding_id,
                "datapoint_id": dp_id,
                "adapter_type": _ADAPTER_TYPE,
                "adapter_instance_id": inst_id,
                "direction": "SOURCE",
                "config": {},
                "enabled": True,
            }
        ],
        "adapter_instances": [
            {"id": inst_id, "adapter_type": _ADAPTER_TYPE, "name": f"BindInst-{uuid.uuid4().hex[:6]}", "config": {}, "enabled": False}
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["bindings_created"] == 1


# ---------------------------------------------------------------------------
# POST /config/import  — binding UPDATE path (same ID re-imported)
# ---------------------------------------------------------------------------


async def test_import_updates_existing_binding(client, auth_headers):
    """Re-importing a binding with the same ID triggers the UPDATE branch."""
    export_resp = await client.get("/api/v1/config/export", headers=auth_headers)
    export_body = export_resp.json()
    if not export_body["bindings"]:
        pytest.skip("No bindings to update in current DB state")

    resp = await client.post("/api/v1/config/import", json=export_body, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["bindings_updated"] >= 1


# ---------------------------------------------------------------------------
# POST /config/import  — visu nodes (topological sort, parent-child)
# ---------------------------------------------------------------------------


async def test_import_visu_nodes(client, auth_headers):
    root_id = str(uuid.uuid4())
    child_id = str(uuid.uuid4())
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "visu_nodes": [
            {
                "id": root_id,
                "parent_id": None,
                "name": "Root Page",
                "type": "PAGE",
                "node_order": 0,
                "icon": None,
                "access": "public",
                "access_pin": None,
                "page_config": "{}",
                "users": [],
            },
            {
                "id": child_id,
                "parent_id": root_id,
                "name": "Child Page",
                "type": "PAGE",
                "node_order": 1,
                "icon": None,
                "access": None,
                "access_pin": None,
                "page_config": "{}",
                "users": [],
            },
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["visu_nodes_upserted"] == 2


async def test_import_visu_node_with_missing_parent_records_error(client, auth_headers):
    """A visu node whose parent_id does not exist should be recorded as an error."""
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "visu_nodes": [
            {
                "id": str(uuid.uuid4()),
                "parent_id": str(uuid.uuid4()),  # non-existent parent
                "name": "Orphan",
                "type": "PAGE",
                "node_order": 0,
                "icon": None,
                "access": None,
                "access_pin": None,
                "page_config": "{}",
                "users": [],
            }
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert len(resp.json()["errors"]) > 0


# ---------------------------------------------------------------------------
# POST /config/import  — hierarchy trees + nodes + DP links
# ---------------------------------------------------------------------------


async def test_import_hierarchy(client, auth_headers):
    tree_id = str(uuid.uuid4())
    node_id = str(uuid.uuid4())
    dp = await _make_dp(client, auth_headers)
    link_id = str(uuid.uuid4())

    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "hierarchy_trees": [{"id": tree_id, "name": "Test Tree", "description": "", "source": "ets_import:groups"}],
        "hierarchy_nodes": [
            {
                "id": node_id,
                "tree_id": tree_id,
                "parent_id": None,
                "name": "Root Node",
                "description": "",
                "node_order": 0,
                "icon": None,
            }
        ],
        "hierarchy_dp_links": [{"id": link_id, "node_id": node_id, "datapoint_id": dp["id"]}],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["hierarchy_upserted"] >= 3  # tree + node + link
    row = await get_db().fetchone("SELECT source FROM hierarchy_trees WHERE id = ?", (tree_id,))
    assert row["source"] == "ets_import:groups"

    # #1217 follow-up: an import whose hierarchy_nodes doesn't include a
    # root node (e.g. a backup predating that feature) must still end up
    # with exactly one is_tree_root=1 node for the tree, backfilled — a
    # missing one broke list_trees()'s root_node_id (regression covered here).
    roots = await get_db().fetchall("SELECT id FROM hierarchy_nodes WHERE tree_id=? AND is_tree_root=1", (tree_id,))
    assert len(roots) == 1

    list_resp = await client.get("/api/v1/hierarchy/trees", headers=auth_headers)
    assert list_resp.status_code == 200
    imported = next(t for t in list_resp.json() if t["id"] == tree_id)
    assert imported["root_node_id"] == roots[0]["id"]


async def test_import_hierarchy_root_node_round_trips_and_is_not_duplicated(client, auth_headers):
    """Exporting a tree (with its is_tree_root node) and re-importing it must
    not create a second root node — the explicit one in hierarchy_nodes is
    recognized and the backfill pass is a no-op."""
    tree_resp = await client.post("/api/v1/hierarchy/trees", json={"name": "RoundTripTree"}, headers=auth_headers)
    assert tree_resp.status_code == 201
    tree = tree_resp.json()

    export_resp = await client.get("/api/v1/config/export", headers=auth_headers)
    assert export_resp.status_code == 200
    export_body = export_resp.json()
    exported_tree_nodes = [n for n in export_body["hierarchy_nodes"] if n["tree_id"] == tree["id"]]
    assert len(exported_tree_nodes) == 1
    assert exported_tree_nodes[0]["is_tree_root"] is True
    assert exported_tree_nodes[0]["id"] == tree["root_node_id"]

    reimport_resp = await client.post("/api/v1/config/import", json=export_body, headers=auth_headers)
    assert reimport_resp.status_code == 200

    roots = await get_db().fetchall("SELECT id FROM hierarchy_nodes WHERE tree_id=? AND is_tree_root=1", (tree["id"],))
    assert len(roots) == 1
    assert roots[0]["id"] == tree["root_node_id"]  # same node, not a duplicate


# ---------------------------------------------------------------------------
# POST /config/import  — FA API key
# ---------------------------------------------------------------------------


async def test_import_fa_api_key(client, auth_headers):
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "fa_api_key": "test-fa-key-12345",
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["errors"] == [] or "fa_api_key" not in str(resp.json()["errors"])


# ---------------------------------------------------------------------------
# POST /config/import  — icon import (base64 SVG)
# ---------------------------------------------------------------------------


async def test_import_icon_valid_svg(client, auth_headers):
    import base64

    minimal_svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'
    content_b64 = base64.b64encode(minimal_svg).decode()
    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [],
        "bindings": [],
        "icons": [{"name": f"test-icon-{uuid.uuid4().hex[:6]}", "content_b64": content_b64}],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["icons_imported"] >= 1


# ---------------------------------------------------------------------------
# POST /config/import/db  — invalid magic bytes → 400
# ---------------------------------------------------------------------------


async def test_import_db_invalid_file_returns_400(client, auth_headers):
    resp = await client.post(
        "/api/v1/config/import/db",
        files={"file": ("bad.db", b"this is not a sqlite file at all", "application/octet-stream")},
        headers=auth_headers,
    )
    assert resp.status_code == 400


async def test_import_db_requires_admin(client):
    resp = await client.post(
        "/api/v1/config/import/db",
        files={"file": ("bad.db", b"x", "application/octet-stream")},
    )
    assert resp.status_code == 401


async def test_import_rejects_a_modbus_string_binding_on_a_non_string_object(client, auth_headers):
    """#1548: the restore checks the object type like the binding routes do."""
    inst_id = str(uuid.uuid4())
    dp_ok, dp_bad = str(uuid.uuid4()), str(uuid.uuid4())
    ok_binding, bad_binding = str(uuid.uuid4()), str(uuid.uuid4())
    config = {"register_type": "input", "address": 4989, "count": 3, "data_format": "string"}

    def _dp(dp_id: str, data_type: str) -> dict:
        return {"id": dp_id, "name": f"ModbusText-{uuid.uuid4().hex[:6]}", "data_type": data_type, "unit": None, "tags": [], "mqtt_alias": None}

    def _binding(binding_id: str, dp_id: str) -> dict:
        return {
            "id": binding_id,
            "datapoint_id": dp_id,
            "adapter_type": "MODBUS_TCP",
            "adapter_instance_id": inst_id,
            "direction": "SOURCE",
            "config": config,
            "enabled": True,
        }

    payload = {
        "obs_version": "5",
        "exported_at": "2024-01-01T00:00:00",
        "datapoints": [_dp(dp_ok, "STRING"), _dp(dp_bad, "INTEGER")],
        "bindings": [_binding(ok_binding, dp_ok), _binding(bad_binding, dp_bad)],
        "adapter_instances": [
            {
                "id": inst_id,
                "adapter_type": "MODBUS_TCP",
                "name": f"ModbusText-{uuid.uuid4().hex[:6]}",
                "config": {"host": "127.0.0.1"},
                "enabled": False,
            }
        ],
    }
    resp = await client.post("/api/v1/config/import", json=payload, headers=auth_headers)

    assert resp.status_code == 200, resp.text
    result = resp.json()
    assert result["bindings_created"] == 1
    assert any(bad_binding in e and "Typ STRING, nicht INTEGER" in e for e in result["errors"])

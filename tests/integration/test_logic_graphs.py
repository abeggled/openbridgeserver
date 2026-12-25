"""Integration Tests — Logic Graphs API

Covers:
  GET    /api/v1/logic/graphs                list + entry shape
  POST   /api/v1/logic/graphs                create (success, defaults)
  GET    /api/v1/logic/graphs/{id}           get (success, 404)
  PUT    /api/v1/logic/graphs/{id}           full replace (success, 404)
  PATCH  /api/v1/logic/graphs/{id}           partial update (name, enabled, description, flow_data)
  DELETE /api/v1/logic/graphs/{id}           delete (success, 404)
  POST   /api/v1/logic/graphs/{id}/run       run (empty flow, node execution, disabled 422, 404)
  POST   /api/v1/logic/graphs/{id}/duplicate duplicate (success, 404)
  GET    /api/v1/logic/graphs/{id}/export    export JSON download (success, 404)
  POST   /api/v1/logic/graphs/import         import from JSON (success, bad format)
"""

from __future__ import annotations

import json
import uuid

import pytest

from obs.logic.capabilities import LOGIC_CREATE_CAPABILITY

pytestmark = pytest.mark.integration

_MISSING_ID = "00000000-0000-0000-0000-000000000000"
_EMPTY_FLOW = {"nodes": [], "edges": []}


async def _create_graph(client, auth_headers, name: str = "", enabled: bool = True, flow_data: dict | None = None) -> dict:
    resp = await client.post(
        "/api/v1/logic/graphs",
        json={
            "name": name or f"LG-{uuid.uuid4().hex[:8]}",
            "description": "test",
            "enabled": enabled,
            "flow_data": flow_data or _EMPTY_FLOW,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_non_admin_user_and_headers(client, auth_headers, username: str, password: str) -> dict:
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

    from obs.api.auth import create_access_token

    token = create_access_token(username)
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# GET /logic/graphs
# ---------------------------------------------------------------------------


async def test_list_graphs_requires_auth(client):
    resp = await client.get("/api/v1/logic/graphs")
    assert resp.status_code == 401


async def test_list_graphs_returns_list(client, auth_headers):
    resp = await client.get("/api/v1/logic/graphs", headers=auth_headers)
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


async def test_list_graphs_includes_created(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    resp = await client.get("/api/v1/logic/graphs", headers=auth_headers)
    ids = {g["id"] for g in resp.json()}
    assert graph["id"] in ids


# ---------------------------------------------------------------------------
# POST /logic/graphs/validate
# ---------------------------------------------------------------------------


async def test_validate_graph_reports_direct_cycles(client, auth_headers):
    flow_data = {
        "nodes": [
            {"id": "a", "type": "not", "position": {"x": 0, "y": 0}, "data": {}},
            {"id": "b", "type": "not", "position": {"x": 160, "y": 0}, "data": {}},
        ],
        "edges": [
            {"id": "a-b", "source": "a", "target": "b", "sourceHandle": "out", "targetHandle": "in1"},
            {"id": "b-a", "source": "b", "target": "a", "sourceHandle": "out", "targetHandle": "in1"},
        ],
    }

    resp = await client.post("/api/v1/logic/graphs/validate", json=flow_data, headers=auth_headers)

    assert resp.status_code == 200
    assert {warning["node_id"] for warning in resp.json()["warnings"]} == {"a", "b"}


async def test_validate_graph_allows_feedback_through_memory(client, auth_headers):
    flow_data = {
        "nodes": [
            {"id": "mem", "type": "memory", "position": {"x": 0, "y": 0}, "data": {"initial_value": "false", "data_type": "bool"}},
            {"id": "not", "type": "not", "position": {"x": 160, "y": 0}, "data": {}},
        ],
        "edges": [
            {"id": "mem-not", "source": "mem", "target": "not", "sourceHandle": "out", "targetHandle": "in1"},
            {"id": "not-mem", "source": "not", "target": "mem", "sourceHandle": "out", "targetHandle": "in"},
        ],
    }

    resp = await client.post("/api/v1/logic/graphs/validate", json=flow_data, headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["warnings"] == []


async def test_validate_graph_reports_invalid_enum_value(client, auth_headers):
    flow_data = {
        "nodes": [
            {"id": "cmp", "type": "compare", "position": {"x": 0, "y": 0}, "data": {"operator": "greater_than"}},
        ],
        "edges": [],
    }

    resp = await client.post("/api/v1/logic/graphs/validate", json=flow_data, headers=auth_headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["warnings"] == [
        {
            "node_id": "cmp",
            "code": "config_schema_enum_invalid",
            "message": "operator: 'greater_than' is not one of ['>', '<', '=', '>=', '<=', '!='].",
        }
    ]


async def test_validate_graph_reports_unknown_node_type_and_nested_config_schema_issues(client, auth_headers):
    flow_data = {
        "nodes": [
            {"id": "ghost", "type": "totally_made_up", "position": {"x": 0, "y": 0}, "data": {}},
            {
                "id": "dec",
                "type": "decision",
                "position": {"x": 200, "y": 0},
                "data": {"conditions": [{"operator": "greater_than"}]},
            },
        ],
        "edges": [],
    }

    resp = await client.post("/api/v1/logic/graphs/validate", json=flow_data, headers=auth_headers)

    assert resp.status_code == 200
    codes = {(w["node_id"], w["code"]) for w in resp.json()["warnings"]}
    assert codes == {
        ("ghost", "unknown_node_type"),
        ("dec", "config_schema_missing_required_field"),
        ("dec", "config_schema_enum_invalid"),
    }


async def test_validate_graph_accepts_a_usable_timer_duration_under_the_sibling_key(client, auth_headers):
    """#1377: the runtime adopts it, so it is no ignored field; an unusable one still is."""
    flow_data = {
        "nodes": [
            {"id": "delay", "type": "timer_delay", "position": {"x": 0, "y": 0}, "data": {"duration_s": 8}},
            {"id": "pulse", "type": "timer_pulse", "position": {"x": 200, "y": 0}, "data": {"delay_s": "bad"}},
        ],
        "edges": [],
    }

    resp = await client.post("/api/v1/logic/graphs/validate", json=flow_data, headers=auth_headers)

    assert resp.status_code == 200
    assert [(w["node_id"], w["code"]) for w in resp.json()["warnings"]] == [("pulse", "unknown_config_field")]


async def test_api_client_file_fields_use_the_names_the_runtime_reads(client, auth_headers):
    """#1445: GET /node-types and /graphs/validate agree on the current names; legacy ones still validate."""
    resp = await client.get("/api/v1/logic/node-types", headers=auth_headers)
    assert resp.status_code == 200
    schema = next(nt for nt in resp.json() if nt["type"] == "api_client")["config_schema"]
    assert {"headers_value_file", "auth_value_file"} <= schema.keys()
    assert not {"headers_secret_file", "auth_token_file"} & schema.keys()

    flow_data = {
        "nodes": [
            {
                "id": "current",
                "type": "api_client",
                "position": {"x": 0, "y": 0},
                "data": {"headers_value_file": "/run/secrets/h", "auth_value_file": "/run/secrets/t"},
            },
            {
                "id": "legacy",
                "type": "api_client",
                "position": {"x": 200, "y": 0},
                "data": {"headers_secret_file": "/run/secrets/h", "auth_token_file": "/run/secrets/t"},
            },
        ],
        "edges": [],
    }

    resp = await client.post("/api/v1/logic/graphs/validate", json=flow_data, headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["warnings"] == []


async def test_validate_graph_reports_unknown_config_field_and_missing_node_placeholder(client, auth_headers):
    flow_data = {
        "nodes": [
            {"id": "cmp", "type": "compare", "position": {"x": 0, "y": 0}, "data": {"operater": ">", "label": "Schwelle"}},
            {"id": "ph", "type": "missing_node", "position": {"x": 200, "y": 0}, "data": {"original_type": "legacy_block"}},
        ],
        "edges": [],
    }

    resp = await client.post("/api/v1/logic/graphs/validate", json=flow_data, headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["warnings"] == [
        {
            "node_id": "cmp",
            "code": "unknown_config_field",
            "message": "operater: not a config field of this node type; it is ignored and the default is used. Did you mean 'operator'?",
        },
        {
            "node_id": "ph",
            "code": "missing_node_type",
            "message": "Placeholder for node type 'legacy_block' that is not available on this server; the block does nothing at run time.",
        },
    ]


async def test_validate_graph_reports_negation_typo_and_label_only_placeholder(client, auth_headers):
    # Review findings F3/F4 on PR #1405.
    flow_data = {
        "nodes": [
            {"id": "and", "type": "and", "position": {"x": 0, "y": 0}, "data": {"negate_inn1": True, "negate_in1": True, "negate_out": True}},
            {"id": "ph", "type": "missing_node", "position": {"x": 200, "y": 0}, "data": {"label": "legacy_block"}},
        ],
        "edges": [],
    }

    resp = await client.post("/api/v1/logic/graphs/validate", json=flow_data, headers=auth_headers)

    assert resp.status_code == 200
    warnings = resp.json()["warnings"]
    assert [(w["node_id"], w["code"]) for w in warnings] == [("and", "unknown_config_field"), ("ph", "missing_node_type")]
    assert warnings[0]["message"].startswith("negate_inn1:")
    assert "'legacy_block'" in warnings[1]["message"]


async def test_validate_graph_openapi_description_names_every_warning_code(client, auth_headers):
    # Review finding F1 on PR #1405: AI agents read this description, so it must list every code
    # graph_analysis.py can emit — collected from the module source, not from a second hand list.
    import inspect
    import re

    from obs.logic import graph_analysis

    emitted = set(re.findall(r'"code": "([a-z_]+)"', inspect.getsource(graph_analysis)))
    emitted |= set(re.findall(r'_schema_warning\(\s*[\w.]+,\s*"([a-z_]+)"', inspect.getsource(graph_analysis)))
    assert {"graph_cycle", "unknown_config_field", "ignored_config_field", "missing_node_type"} <= emitted

    spec = (await client.get("/openapi.json", headers=auth_headers)).json()
    description = spec["paths"]["/api/v1/logic/graphs/validate"]["post"]["description"]

    assert sorted(code for code in emitted if f"`{code}`" not in description) == []
    assert description.count("\n- **") == 5
    assert "Five checks" in description


# ---------------------------------------------------------------------------
# POST /logic/graphs
# ---------------------------------------------------------------------------


async def test_create_graph_requires_auth(client):
    resp = await client.post("/api/v1/logic/graphs", json={"name": "x", "flow_data": _EMPTY_FLOW})
    assert resp.status_code == 401


async def test_create_graph_success(client, auth_headers):
    resp = await client.post(
        "/api/v1/logic/graphs",
        json={"name": f"LG-Create-{uuid.uuid4().hex[:6]}", "description": "desc", "enabled": True, "flow_data": _EMPTY_FLOW},
        headers=auth_headers,
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["enabled"] is True
    assert "id" in body
    assert "flow_data" in body


async def test_create_graph_adopts_a_delay_duration_saved_under_the_pulse_key(client, auth_headers):
    """#1377: a Delay with only `duration_s` used to run with the 1 s default."""
    flow = {"nodes": [{"id": "delay", "type": "timer_delay", "position": {"x": 0, "y": 0}, "data": {"duration_s": 8}}], "edges": []}
    resp = await client.post(
        "/api/v1/logic/graphs",
        json={"name": f"LG-Delay-{uuid.uuid4().hex[:6]}", "enabled": False, "flow_data": flow},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text

    # Read back through the API, which migrates on read; the row keeps duration_s until the next GUI save.
    read_back = await client.get(f"/api/v1/logic/graphs/{resp.json()['id']}", headers=auth_headers)
    assert read_back.json()["flow_data"]["nodes"][0]["data"] == {"delay_s": 8}


async def test_config_import_keeps_a_sheet_whose_delay_uses_the_pulse_key(client, auth_headers):
    """#1377: restoring a backup with such a Delay keeps the sheet and its duration."""
    graph_id = str(uuid.uuid4())
    flow = {"nodes": [{"id": "delay", "type": "timer_delay", "position": {"x": 0, "y": 0}, "data": {"duration_s": 8}}], "edges": []}
    try:
        resp = await client.post(
            "/api/v1/config/import",
            json={
                "obs_version": "5",
                "exported_at": "2026-01-01T00:00:00",
                "datapoints": [],
                "bindings": [],
                "logic_graphs": [{"id": graph_id, "name": "LG-Delay-Restore", "description": "", "enabled": False, "flow_data": flow}],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["logic_graphs_created"] == 1, resp.text

        read_back = await client.get(f"/api/v1/logic/graphs/{graph_id}", headers=auth_headers)
        assert read_back.json()["flow_data"]["nodes"][0]["data"] == {"delay_s": 8}
    finally:
        await client.delete(f"/api/v1/logic/graphs/{graph_id}", headers=auth_headers)


async def test_create_graph_response_shape(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    for field in ("id", "name", "description", "enabled", "flow_data", "created_at", "updated_at"):
        assert field in graph, f"missing: {field}"


async def test_create_graph_default_enabled_true(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    assert graph["enabled"] is True


async def test_create_graph_disabled(client, auth_headers):
    graph = await _create_graph(client, auth_headers, enabled=False)
    assert graph["enabled"] is False


async def test_create_graph_non_admin_forbidden(client, auth_headers):
    username = f"logic-na-{uuid.uuid4().hex[:8]}"
    user_headers = await _create_non_admin_user_and_headers(client, auth_headers, username=username, password="pw-12345678")
    try:
        resp = await client.post(
            "/api/v1/logic/graphs",
            json={
                "name": f"LG-Create-NA-{uuid.uuid4().hex[:6]}",
                "description": "desc",
                "enabled": True,
                "flow_data": _EMPTY_FLOW,
            },
            headers=user_headers,
        )
        assert resp.status_code == 403, resp.text
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


async def test_create_graph_non_admin_with_closed_capability_is_disabled_and_readable(client, auth_headers):
    username = f"logic-create-{uuid.uuid4().hex[:8]}"
    user_headers = await _create_non_admin_user_and_headers(client, auth_headers, username=username, password="pw-12345678")
    graph_ids = []
    try:
        current = await client.get(f"/api/v1/authz/principals/user/{username}/grants", headers=auth_headers)
        assert current.status_code == 200, current.text
        replaced = await client.put(
            f"/api/v1/authz/principals/user/{username}/grants",
            json={
                "grants": [
                    {
                        "node_type": "logic_capability",
                        "node_id": LOGIC_CREATE_CAPABILITY,
                        "role": "operator",
                    }
                ]
            },
            headers={**auth_headers, "If-Match": current.headers["etag"]},
        )
        assert replaced.status_code == 200, replaced.text

        created = await client.post(
            "/api/v1/logic/graphs",
            json={
                "name": f"LG-Delegated-{uuid.uuid4().hex[:6]}",
                "enabled": True,
                "flow_data": {
                    "nodes": [
                        {"id": "original-a", "type": "const_value", "position": {"x": 0, "y": 0}, "data": {}},
                        {"id": "original-b", "type": "not", "position": {"x": 100, "y": 0}, "data": {}},
                    ],
                    "edges": [{"id": "original-edge", "source": "original-a", "target": "original-b"}],
                },
            },
            headers=user_headers,
        )
        assert created.status_code == 201, created.text
        graph_id = created.json()["id"]
        graph_ids.append(graph_id)
        assert created.json()["enabled"] is False

        readable = await client.get(f"/api/v1/logic/graphs/{graph_id}", headers=user_headers)
        assert readable.status_code == 200, readable.text
        run = await client.post(f"/api/v1/logic/graphs/{graph_id}/run", headers=user_headers)
        assert run.status_code == 422, run.text

        duplicate = await client.post(f"/api/v1/logic/graphs/{graph_id}/duplicate", headers=user_headers)
        assert duplicate.status_code == 201, duplicate.text
        graph_ids.append(duplicate.json()["id"])
        assert duplicate.json()["enabled"] is False
        copied_ids = {node["id"] for node in duplicate.json()["flow_data"]["nodes"]}
        assert copied_ids.isdisjoint({"original-a", "original-b"})
        copied_edge = duplicate.json()["flow_data"]["edges"][0]
        assert copied_edge["id"] != "original-edge"
        assert {copied_edge["source"], copied_edge["target"]} == copied_ids
    finally:
        for graph_id in reversed(graph_ids):
            await client.delete(f"/api/v1/logic/graphs/{graph_id}", headers=auth_headers)
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


# ---------------------------------------------------------------------------
# GET /logic/graphs/{id}
# ---------------------------------------------------------------------------


async def test_get_graph_requires_auth(client):
    resp = await client.get(f"/api/v1/logic/graphs/{_MISSING_ID}")
    assert resp.status_code == 401


async def test_get_graph_success(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    resp = await client.get(f"/api/v1/logic/graphs/{graph['id']}", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["id"] == graph["id"]


async def test_get_graph_404(client, auth_headers):
    resp = await client.get(f"/api/v1/logic/graphs/{_MISSING_ID}", headers=auth_headers)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# PUT /logic/graphs/{id}  (full replace)
# ---------------------------------------------------------------------------


async def test_full_update_graph_requires_auth(client):
    resp = await client.put(f"/api/v1/logic/graphs/{_MISSING_ID}", json={"name": "x", "flow_data": _EMPTY_FLOW})
    assert resp.status_code == 401


async def test_full_update_graph_404(client, auth_headers):
    resp = await client.put(
        f"/api/v1/logic/graphs/{_MISSING_ID}",
        json={"name": "x", "description": "", "enabled": True, "flow_data": _EMPTY_FLOW},
        headers=auth_headers,
    )
    assert resp.status_code == 404


async def test_full_update_graph_success(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    new_name = f"Updated-{uuid.uuid4().hex[:6]}"
    resp = await client.put(
        f"/api/v1/logic/graphs/{graph['id']}",
        json={"name": new_name, "description": "updated desc", "enabled": False, "flow_data": _EMPTY_FLOW},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == new_name
    assert body["enabled"] is False
    assert body["description"] == "updated desc"


async def test_full_update_graph_non_admin_concealed(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    username = f"logic-na-{uuid.uuid4().hex[:8]}"
    user_headers = await _create_non_admin_user_and_headers(client, auth_headers, username=username, password="pw-12345678")
    try:
        resp = await client.put(
            f"/api/v1/logic/graphs/{graph['id']}",
            json={"name": "x", "description": "", "enabled": True, "flow_data": _EMPTY_FLOW},
            headers=user_headers,
        )
        assert resp.status_code == 404, resp.text
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


# ---------------------------------------------------------------------------
# PATCH /logic/graphs/{id}  (partial update)
# ---------------------------------------------------------------------------


async def test_partial_update_graph_requires_auth(client):
    resp = await client.patch(f"/api/v1/logic/graphs/{_MISSING_ID}", json={"enabled": False})
    assert resp.status_code == 401


async def test_partial_update_graph_404(client, auth_headers):
    resp = await client.patch(f"/api/v1/logic/graphs/{_MISSING_ID}", json={"enabled": False}, headers=auth_headers)
    assert resp.status_code == 404


async def test_partial_update_graph_name(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    new_name = f"Patched-{uuid.uuid4().hex[:6]}"
    resp = await client.patch(f"/api/v1/logic/graphs/{graph['id']}", json={"name": new_name}, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["name"] == new_name


async def test_partial_update_graph_name_manager_failure_logged(client, auth_headers, monkeypatch):
    """Name-only PATCH refreshes the logic manager cache best-effort (#…);
    a manager failure (e.g. not initialized) must not fail the request, only
    log it — covers the except branch around update_cached_graph_name.
    """
    graph = await _create_graph(client, auth_headers)

    def _boom():
        raise RuntimeError("logic manager unavailable")

    monkeypatch.setattr("obs.logic.manager.get_logic_manager", _boom)
    new_name = f"Patched-{uuid.uuid4().hex[:6]}"
    resp = await client.patch(f"/api/v1/logic/graphs/{graph['id']}", json={"name": new_name}, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["name"] == new_name


async def test_partial_update_graph_enabled_false(client, auth_headers):
    graph = await _create_graph(client, auth_headers, enabled=True)
    resp = await client.patch(f"/api/v1/logic/graphs/{graph['id']}", json={"enabled": False}, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False


async def test_partial_update_graph_description(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    resp = await client.patch(f"/api/v1/logic/graphs/{graph['id']}", json={"description": "new desc"}, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["description"] == "new desc"


async def test_partial_update_graph_persists(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    new_name = f"Persisted-{uuid.uuid4().hex[:6]}"
    await client.patch(f"/api/v1/logic/graphs/{graph['id']}", json={"name": new_name}, headers=auth_headers)
    resp = await client.get(f"/api/v1/logic/graphs/{graph['id']}", headers=auth_headers)
    assert resp.json()["name"] == new_name


async def test_partial_update_graph_non_admin_concealed(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    username = f"logic-na-{uuid.uuid4().hex[:8]}"
    user_headers = await _create_non_admin_user_and_headers(client, auth_headers, username=username, password="pw-12345678")
    try:
        resp = await client.patch(
            f"/api/v1/logic/graphs/{graph['id']}",
            json={"enabled": False},
            headers=user_headers,
        )
        assert resp.status_code == 404, resp.text
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


# ---------------------------------------------------------------------------
# DELETE /logic/graphs/{id}
# ---------------------------------------------------------------------------


async def test_delete_graph_requires_auth(client):
    resp = await client.delete(f"/api/v1/logic/graphs/{_MISSING_ID}")
    assert resp.status_code == 401


async def test_delete_graph_404(client, auth_headers):
    resp = await client.delete(f"/api/v1/logic/graphs/{_MISSING_ID}", headers=auth_headers)
    assert resp.status_code == 404


async def test_delete_graph_success(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    resp = await client.delete(f"/api/v1/logic/graphs/{graph['id']}", headers=auth_headers)
    assert resp.status_code == 204
    get_resp = await client.get(f"/api/v1/logic/graphs/{graph['id']}", headers=auth_headers)
    assert get_resp.status_code == 404


async def test_delete_graph_non_admin_concealed(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    username = f"logic-na-{uuid.uuid4().hex[:8]}"
    user_headers = await _create_non_admin_user_and_headers(client, auth_headers, username=username, password="pw-12345678")
    try:
        resp = await client.delete(
            f"/api/v1/logic/graphs/{graph['id']}",
            headers=user_headers,
        )
        assert resp.status_code == 404, resp.text
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


# ---------------------------------------------------------------------------
# POST /logic/graphs/{id}/run
# ---------------------------------------------------------------------------


async def test_run_graph_requires_auth(client):
    resp = await client.post(f"/api/v1/logic/graphs/{_MISSING_ID}/run")
    assert resp.status_code == 401


async def test_run_graph_404(client, auth_headers):
    resp = await client.post(f"/api/v1/logic/graphs/{_MISSING_ID}/run", headers=auth_headers)
    assert resp.status_code == 404


async def test_run_graph_empty_flow_returns_ok(client, auth_headers):
    graph = await _create_graph(client, auth_headers)
    resp = await client.post(f"/api/v1/logic/graphs/{graph['id']}/run", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert resp.json()["warnings"] == []


async def test_run_graph_cycle_returns_node_warnings(client, auth_headers):
    flow_data = {
        "nodes": [
            {"id": "a", "type": "not", "position": {"x": 0, "y": 0}, "data": {}},
            {"id": "b", "type": "not", "position": {"x": 160, "y": 0}, "data": {}},
        ],
        "edges": [
            {"id": "a-b", "source": "a", "target": "b", "sourceHandle": "out", "targetHandle": "in1"},
            {"id": "b-a", "source": "b", "target": "a", "sourceHandle": "out", "targetHandle": "in1"},
        ],
    }
    graph = await _create_graph(client, auth_headers, flow_data=flow_data)

    resp = await client.post(f"/api/v1/logic/graphs/{graph['id']}/run", headers=auth_headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["outputs"]["a"]["__diagnostic__"] == "graph_cycle"
    assert body["outputs"]["b"]["__diagnostic__"] == "graph_cycle"
    assert {warning["node_id"] for warning in body["warnings"]} == {"a", "b"}


async def test_run_graph_applies_string_replace_rules_in_order(client, auth_headers):
    """The rule list is persisted as JSON inside the node data — run it for real."""
    flow_data = {
        "nodes": [
            {
                "id": "src",
                "type": "const_value",
                "position": {"x": 0, "y": 0},
                "data": {"value": "the cold water 12-34", "data_type": "string"},
            },
            {
                "id": "rep",
                "type": "string_replace",
                "position": {"x": 160, "y": 0},
                "data": {
                    "rules": json.dumps(
                        [
                            {"search": "COLD", "replace": "warm", "mode": "plain", "case_sensitive": False},
                            {"search": r"(\d+)-(\d+)", "replace": r"\2/\1", "mode": "regex"},
                        ]
                    )
                },
            },
        ],
        "edges": [{"id": "src-rep", "source": "src", "target": "rep", "sourceHandle": "value", "targetHandle": "text"}],
    }
    graph = await _create_graph(client, auth_headers, flow_data=flow_data)

    resp = await client.post(f"/api/v1/logic/graphs/{graph['id']}/run", headers=auth_headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    assert body["outputs"]["rep"] == {"result": "the warm water 34/12"}
    assert not body["warnings"]


async def test_run_disabled_graph_returns_422(client, auth_headers):
    graph = await _create_graph(client, auth_headers, enabled=False)
    resp = await client.post(f"/api/v1/logic/graphs/{graph['id']}/run", headers=auth_headers)
    assert resp.status_code == 422


async def test_run_graph_non_admin_forbidden(client, auth_headers):
    graph = await _create_graph(client, auth_headers, enabled=True)
    username = f"logic-na-{uuid.uuid4().hex[:8]}"
    user_headers = await _create_non_admin_user_and_headers(client, auth_headers, username=username, password="pw-12345678")
    try:
        resp = await client.post(f"/api/v1/logic/graphs/{graph['id']}/run", headers=user_headers)
        assert resp.status_code == 404, resp.text
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


# ---------------------------------------------------------------------------
# POST /logic/graphs/{id}/duplicate
# ---------------------------------------------------------------------------


async def test_duplicate_graph_requires_auth(client):
    resp = await client.post(f"/api/v1/logic/graphs/{_MISSING_ID}/duplicate")
    assert resp.status_code == 401


async def test_duplicate_graph_404(client, auth_headers):
    resp = await client.post(f"/api/v1/logic/graphs/{_MISSING_ID}/duplicate", headers=auth_headers)
    assert resp.status_code == 404


async def test_duplicate_graph_success(client, auth_headers):
    original = await _create_graph(client, auth_headers, name=f"Original-{uuid.uuid4().hex[:6]}")
    resp = await client.post(f"/api/v1/logic/graphs/{original['id']}/duplicate", headers=auth_headers)
    assert resp.status_code == 201
    copy = resp.json()
    assert copy["id"] != original["id"]
    assert original["name"] in copy["name"]
    assert copy["enabled"] is original["enabled"]


async def test_duplicate_graph_new_id(client, auth_headers):
    original = await _create_graph(client, auth_headers)
    resp = await client.post(f"/api/v1/logic/graphs/{original['id']}/duplicate", headers=auth_headers)
    copy = resp.json()
    graphs = (await client.get("/api/v1/logic/graphs", headers=auth_headers)).json()
    ids = {g["id"] for g in graphs}
    assert copy["id"] in ids
    assert original["id"] in ids


async def test_duplicate_graph_non_admin_source_is_concealed(client, auth_headers):
    original = await _create_graph(client, auth_headers)
    username = f"logic-na-{uuid.uuid4().hex[:8]}"
    user_headers = await _create_non_admin_user_and_headers(client, auth_headers, username=username, password="pw-12345678")
    try:
        resp = await client.post(f"/api/v1/logic/graphs/{original['id']}/duplicate", headers=user_headers)
        assert resp.status_code == 404, resp.text
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


async def test_duplicate_graph_non_admin_readable_source_without_create_capability_is_denied(client, auth_headers):
    original = await _create_graph(client, auth_headers)
    username = f"logic-duplicate-{uuid.uuid4().hex[:8]}"
    user_headers = await _create_non_admin_user_and_headers(client, auth_headers, username=username, password="pw-12345678")
    try:
        current = await client.get(f"/api/v1/authz/principals/user/{username}/grants", headers=auth_headers)
        replaced = await client.put(
            f"/api/v1/authz/principals/user/{username}/grants",
            json={"grants": [{"node_type": "logic_graph", "node_id": original["id"], "role": "resident"}]},
            headers={**auth_headers, "If-Match": current.headers["etag"]},
        )
        assert replaced.status_code == 200, replaced.text

        resp = await client.post(f"/api/v1/logic/graphs/{original['id']}/duplicate", headers=user_headers)
        assert resp.status_code == 403, resp.text
    finally:
        await client.delete(f"/api/v1/logic/graphs/{original['id']}", headers=auth_headers)
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


async def test_duplicate_graph_api_key_denied_after_source_read_grant(client, auth_headers):
    original = await _create_graph(client, auth_headers)
    created_key = await client.post(
        "/api/v1/auth/apikeys",
        json={"name": f"logic-duplicate-{uuid.uuid4().hex[:8]}"},
        headers=auth_headers,
    )
    assert created_key.status_code == 201, created_key.text
    key_id = created_key.json()["id"]
    api_key_headers = {"X-API-Key": created_key.json()["key"]}
    try:
        current = await client.get(f"/api/v1/authz/principals/api_key/{key_id}/grants", headers=auth_headers)
        replaced = await client.put(
            f"/api/v1/authz/principals/api_key/{key_id}/grants",
            json={"grants": [{"node_type": "logic_graph", "node_id": original["id"], "role": "resident"}]},
            headers={**auth_headers, "If-Match": current.headers["etag"]},
        )
        assert replaced.status_code == 200, replaced.text

        resp = await client.post(f"/api/v1/logic/graphs/{original['id']}/duplicate", headers=api_key_headers)
        assert resp.status_code == 403, resp.text
    finally:
        await client.delete(f"/api/v1/auth/apikeys/{key_id}", headers=auth_headers)
        await client.delete(f"/api/v1/logic/graphs/{original['id']}", headers=auth_headers)


# ---------------------------------------------------------------------------
# GET /logic/graphs/{id}/export
# ---------------------------------------------------------------------------


async def test_export_graph_requires_auth(client):
    resp = await client.get(f"/api/v1/logic/graphs/{_MISSING_ID}/export")
    assert resp.status_code == 401


async def test_export_graph_404(client, auth_headers):
    resp = await client.get(f"/api/v1/logic/graphs/{_MISSING_ID}/export", headers=auth_headers)
    assert resp.status_code == 404


async def test_export_graph_success(client, auth_headers):
    graph = await _create_graph(client, auth_headers, name=f"Export-{uuid.uuid4().hex[:6]}")
    resp = await client.get(f"/api/v1/logic/graphs/{graph['id']}/export", headers=auth_headers)
    assert resp.status_code == 200
    assert "content-disposition" in {k.lower() for k in resp.headers}


async def test_export_graph_body_shape(client, auth_headers):
    graph = await _create_graph(client, auth_headers, name=f"Shape-{uuid.uuid4().hex[:6]}")
    resp = await client.get(f"/api/v1/logic/graphs/{graph['id']}/export", headers=auth_headers)
    body = resp.json()
    assert body["obs_export"] == "logic_graph"
    assert body["name"] == graph["name"]
    assert "flow_data" in body
    assert "enabled" in body


# ---------------------------------------------------------------------------
# POST /logic/graphs/import
# ---------------------------------------------------------------------------


async def test_import_graph_bad_format_returns_400(client, auth_headers):
    resp = await client.post(
        "/api/v1/logic/graphs/import",
        json={
            "obs_export": "not_a_logic_graph",
            "version": 1,
            "name": "bad",
            "description": "",
            "enabled": True,
            "flow_data": _EMPTY_FLOW,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 400


async def test_import_graph_success(client, auth_headers):
    original = await _create_graph(client, auth_headers, name=f"ToImport-{uuid.uuid4().hex[:6]}")
    export_resp = await client.get(f"/api/v1/logic/graphs/{original['id']}/export", headers=auth_headers)
    export_body = export_resp.json()

    resp = await client.post("/api/v1/logic/graphs/import", json=export_body, headers=auth_headers)
    assert resp.status_code == 201
    imported = resp.json()
    assert imported["name"] == original["name"]
    assert imported["id"] != original["id"]


async def test_import_graph_invalid_datapoint_id_is_ignored(client, auth_headers):
    """A node/step referencing a malformed datapoint_id must not fail the
    import — the datapoint_name enrichment is best-effort and swallows
    ValueError/TypeError/AttributeError from uuid.UUID() parsing.
    """
    resp = await client.post(
        "/api/v1/logic/graphs/import",
        json={
            "obs_export": "logic_graph",
            "version": 1,
            "name": f"BadDpId-{uuid.uuid4().hex[:6]}",
            "description": "",
            "enabled": True,
            "flow_data": {
                "nodes": [
                    {
                        "id": "n1",
                        "type": "datapoint_read",
                        "position": {"x": 0, "y": 0},
                        "data": {"datapoint_id": "not-a-valid-uuid"},
                    },
                    {
                        "id": "n2",
                        "type": "value_sequence",
                        "position": {"x": 0, "y": 0},
                        "data": {"steps": [{"datapoint_id": "also-not-a-uuid", "value": 1}]},
                    },
                ],
                "edges": [],
            },
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    imported = resp.json()
    nodes = imported["flow_data"]["nodes"]
    n1 = next(n for n in nodes if n["id"] == "n1")
    n2 = next(n for n in nodes if n["id"] == "n2")
    assert "datapoint_name" not in n1["data"]
    assert "datapoint_name" not in n2["data"]["steps"][0]


async def test_import_graph_non_admin_forbidden(client, auth_headers):
    original = await _create_graph(client, auth_headers, name=f"ToImport-{uuid.uuid4().hex[:6]}")
    export_resp = await client.get(f"/api/v1/logic/graphs/{original['id']}/export", headers=auth_headers)
    export_body = export_resp.json()

    username = f"logic-na-{uuid.uuid4().hex[:8]}"
    user_headers = await _create_non_admin_user_and_headers(client, auth_headers, username=username, password="pw-12345678")
    try:
        resp = await client.post("/api/v1/logic/graphs/import", json=export_body, headers=user_headers)
        assert resp.status_code == 403, resp.text
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


# ---------------------------------------------------------------------------
# Cron dialect (#1567): single-sheet export version 2, import of version 1
# ---------------------------------------------------------------------------


def _cron_import_body(version: int, cron: str) -> dict:
    return {
        "obs_export": "logic_graph",
        "version": version,
        "name": f"Cron-{uuid.uuid4().hex[:6]}",
        "description": "",
        "enabled": False,
        "flow_data": {"nodes": [{"id": "t", "type": "timer_cron", "position": {"x": 0, "y": 0}, "data": {"cron": cron}}], "edges": []},
    }


async def test_export_graph_carries_version_2(client, auth_headers):
    original = await _create_graph(client, auth_headers, name=f"CronExport-{uuid.uuid4().hex[:6]}")
    export_resp = await client.get(f"/api/v1/logic/graphs/{original['id']}/export", headers=auth_headers)
    assert export_resp.json()["version"] == 2


@pytest.mark.parametrize(
    ("version", "stored"),
    [
        (1, "*/15 * * * *"),  # exported before #1567: croniter 6.2 read 59/15 as every 15 minutes
        (2, "59/15 * * * *"),  # the dialect already: minute 59
    ],
)
async def test_import_graph_migrates_cron_of_version_1(client, auth_headers, version, stored):
    resp = await client.post("/api/v1/logic/graphs/import", json=_cron_import_body(version, "59/15 * * * *"), headers=auth_headers)
    assert resp.status_code == 201, resp.text
    assert resp.json()["flow_data"]["nodes"][0]["data"]["cron"] == stored


@pytest.mark.parametrize(("version", "rejected"), [(1, True), (2, False)])
async def test_import_graph_keeps_a_trigger_croniter_rejected_off(client, auth_headers, version, rejected):
    resp = await client.post("/api/v1/logic/graphs/import", json=_cron_import_body(version, "0 7 12 * * mon"), headers=auth_headers)
    assert resp.status_code == 201, resp.text
    data = resp.json()["flow_data"]["nodes"][0]["data"]
    assert data["cron"] == "0 7 12 * * mon" and ("cron_rejected" in data) is rejected


async def test_validate_cron_route(client, auth_headers):
    resp = await client.post("/api/v1/logic/cron/validate", json={"expression": "0 7 * * *"}, headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["valid"] is True
    assert len(body["next_runs"]) == 5
    resp = await client.post("/api/v1/logic/cron/validate", json={"expression": "0 0 L * *"}, headers=auth_headers)
    assert resp.json()["error"]["code"] == "unsupported"


async def test_validate_cron_requires_login(client):
    resp = await client.post("/api/v1/logic/cron/validate", json={"expression": "0 7 * * *"})
    assert resp.status_code == 401


async def test_validate_graph_reports_invalid_cron(client, auth_headers):
    flow = _cron_import_body(2, "0 0 L * *")["flow_data"]
    resp = await client.post("/api/v1/logic/graphs/validate", json=flow, headers=auth_headers)
    assert resp.status_code == 200
    assert [w["code"] for w in resp.json()["warnings"]] == ["cron_expression_invalid"]

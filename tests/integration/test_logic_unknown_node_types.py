"""Integration tests: saving a Logic graph rejects unknown node types (#1517).

Covers create (POST), full save (PUT) and partial update (PATCH). A stored graph
that already carries an unknown type (here restored from a backup, the way a
sheet from a newer server version or with a removed block arrives) must stay
saveable; only types new to the stored graph are rejected.
"""

from __future__ import annotations

import uuid

import pytest

pytestmark = pytest.mark.integration

_CATALOGUE_HINT = "GET /api/v1/logic/node-types"


def _node(node_id: str, node_type: str, data: dict | None = None) -> dict:
    return {"id": node_id, "type": node_type, "position": {"x": 0, "y": 0}, "data": data or {}}


def _flow(*nodes: dict) -> dict:
    return {"nodes": list(nodes), "edges": []}


async def _create(client, auth_headers, flow: dict):
    return await client.post(
        "/api/v1/logic/graphs",
        json={"name": f"LG-1517-{uuid.uuid4().hex[:8]}", "enabled": False, "flow_data": flow},
        headers=auth_headers,
    )


async def _restore_graph_with_legacy_block(client, auth_headers) -> str:
    graph_id = str(uuid.uuid4())
    resp = await client.post(
        "/api/v1/config/import",
        json={
            "obs_version": "5",
            "exported_at": "2026-01-01T00:00:00",
            "datapoints": [],
            "bindings": [],
            "logic_graphs": [
                {
                    "id": graph_id,
                    "name": "LG-1517-Restore",
                    "description": "",
                    "enabled": False,
                    "flow_data": _flow(_node("old", "legacy_block"), _node("and", "and")),
                }
            ],
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["logic_graphs_created"] == 1, resp.text
    return graph_id


async def test_create_rejects_unknown_node_types(client, auth_headers):
    resp = await _create(client, auth_headers, _flow(_node("a", "and"), _node("b", "andd")))

    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert "'andd'" in detail
    assert _CATALOGUE_HINT in detail


async def test_create_accepts_known_types_and_missing_node_placeholders(client, auth_headers):
    resp = await _create(client, auth_headers, _flow(_node("a", "and"), _node("ph", "missing_node", {"original_type": "legacy_block"})))

    assert resp.status_code == 201, resp.text
    await client.delete(f"/api/v1/logic/graphs/{resp.json()['id']}", headers=auth_headers)


async def test_put_and_patch_reject_a_new_unknown_type(client, auth_headers):
    created = await _create(client, auth_headers, _flow(_node("a", "and")))
    assert created.status_code == 201, created.text
    graph_id = created.json()["id"]
    flow = _flow(_node("a", "and"), _node("b", "invented_block"))
    try:
        put = await client.put(
            f"/api/v1/logic/graphs/{graph_id}",
            json={"name": "LG-1517", "description": "", "enabled": False, "flow_data": flow},
            headers=auth_headers,
        )
        assert put.status_code == 422, put.text
        assert "'invented_block'" in put.json()["detail"]

        patch = await client.patch(f"/api/v1/logic/graphs/{graph_id}", json={"flow_data": flow}, headers=auth_headers)
        assert patch.status_code == 422, patch.text
        assert "'invented_block'" in patch.json()["detail"]

        stored = await client.get(f"/api/v1/logic/graphs/{graph_id}", headers=auth_headers)
        assert [n["type"] for n in stored.json()["flow_data"]["nodes"]] == ["and"]
    finally:
        await client.delete(f"/api/v1/logic/graphs/{graph_id}", headers=auth_headers)


async def test_a_stored_unknown_type_stays_saveable_but_no_new_one_is_added(client, auth_headers):
    graph_id = await _restore_graph_with_legacy_block(client, auth_headers)
    try:
        moved = _flow(_node("old", "legacy_block"), _node("and", "and"))
        moved["nodes"][0]["position"] = {"x": 40, "y": 80}
        put = await client.put(
            f"/api/v1/logic/graphs/{graph_id}",
            json={"name": "LG-1517-Restore", "description": "", "enabled": False, "flow_data": moved},
            headers=auth_headers,
        )
        assert put.status_code == 200, put.text

        patch = await client.patch(f"/api/v1/logic/graphs/{graph_id}", json={"flow_data": moved}, headers=auth_headers)
        assert patch.status_code == 200, patch.text

        added = _flow(_node("old", "legacy_block"), _node("and", "and"), _node("new", "another_typo"))
        rejected = await client.patch(f"/api/v1/logic/graphs/{graph_id}", json={"flow_data": added}, headers=auth_headers)
        assert rejected.status_code == 422, rejected.text
        assert "'another_typo'" in rejected.json()["detail"]
        assert "legacy_block" not in rejected.json()["detail"]
    finally:
        await client.delete(f"/api/v1/logic/graphs/{graph_id}", headers=auth_headers)


async def test_openapi_documents_the_node_type_catalogue_on_logic_node_type(client):
    resp = await client.get("/openapi.json")
    assert resp.status_code == 200, resp.text

    description = resp.json()["components"]["schemas"]["LogicNode"]["properties"]["type"]["description"]
    assert _CATALOGUE_HINT in description
    assert "missing_node" in description

"""The math_rules block keeps its rules and their order across save and reload (issue #1658)."""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.integration

URL = "/api/v1/logic/graphs"


def _flow(expressions: list[str]) -> dict:
    values = {"in1": 4, "in2": 6, "in3": 3}
    rules = [{"id": f"r{i}", "expression": e} for i, e in enumerate(expressions)]
    nodes = [{"id": "m", "type": "math_rules", "position": {"x": 0, "y": 0}, "data": {"input_count": 3, "rules": json.dumps(rules)}}]
    edges = []
    for port, value in values.items():
        nodes.append({"id": port, "type": "const_value", "position": {"x": 0, "y": 0}, "data": {"value": str(value)}})
        edges.append({"id": f"e-{port}", "source": port, "target": "m", "sourceHandle": "value", "targetHandle": port})
    return {"nodes": nodes, "edges": edges}


async def _reload_and_run(client, headers, graph_id: str) -> tuple[list[str], dict]:
    loaded = await client.get(f"{URL}/{graph_id}", headers=headers)
    assert loaded.status_code == 200, loaded.text
    block = next(n for n in loaded.json()["flow_data"]["nodes"] if n["id"] == "m")
    run = await client.post(f"{URL}/{graph_id}/run", json={}, headers=headers)
    assert run.status_code == 200, run.text
    return [r["expression"] for r in json.loads(block["data"]["rules"])], run.json()["outputs"]["m"]


async def test_rule_order_survives_save_and_reload(client, auth_headers):
    rules = ["in1 + in2", "x * in3", "x + 2"]
    created = await client.post(URL, json={"name": "math rules", "flow_data": _flow(rules)}, headers=auth_headers)
    assert created.status_code == 201, created.text
    graph_id = created.json()["id"]
    try:
        expressions, out = await _reload_and_run(client, auth_headers, graph_id)
        assert expressions == rules
        assert out["result"] == 32

        swapped = [rules[0], rules[2], rules[1]]
        saved = await client.patch(f"{URL}/{graph_id}", json={"flow_data": _flow(swapped)}, headers=auth_headers)
        assert saved.status_code == 200, saved.text
        expressions, out = await _reload_and_run(client, auth_headers, graph_id)
        assert expressions == swapped
        assert out["result"] == 36
    finally:
        await client.delete(f"{URL}/{graph_id}", headers=auth_headers)

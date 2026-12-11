"""POST /logic/graphs/{id}/run: Memory keeps its input next to a Python block (#1263)."""

from __future__ import annotations

import time

import pytest


def _flow(with_python: bool) -> dict:
    nodes = [
        {"id": "c", "type": "const_value", "position": {"x": 0, "y": 0}, "data": {"value": "7", "data_type": "number"}},
        {"id": "m", "type": "memory", "position": {"x": 200, "y": 0}, "data": {"initial_value": "0", "data_type": "number"}},
    ]
    if with_python:
        # deliberately unconnected: its mere presence moved the run into the worker path
        nodes.append({"id": "py", "type": "python_script", "position": {"x": 0, "y": 200}, "data": {"script": "result = 1"}})
    return {"nodes": nodes, "edges": [{"id": "e", "source": "c", "target": "m", "sourceHandle": "value", "targetHandle": "in"}]}


@pytest.mark.parametrize("with_python", [False, True], ids=["memory-only", "with-unconnected-python"])
async def test_memory_output_follows_its_input_across_runs(client, auth_headers, with_python):
    created = await client.post(
        "/api/v1/logic/graphs",
        json={"name": f"IT-1263-{with_python}-{time.time()}", "enabled": True, "flow_data": _flow(with_python)},
        headers=auth_headers,
    )
    assert created.status_code in (200, 201), created.text
    graph_id = created.json()["id"]
    try:
        sequence = []
        for _ in range(3):
            run = await client.post(f"/api/v1/logic/graphs/{graph_id}/run", json={}, headers=auth_headers)
            assert run.status_code == 200, run.text
            sequence.append(run.json()["outputs"]["m"]["out"])
        assert sequence == [0, 7, 7]
    finally:
        await client.delete(f"/api/v1/logic/graphs/{graph_id}", headers=auth_headers)

"""Memory commits its input when the graph runs in the executor worker (#1263).

A python_script anywhere on the sheet — or a debug subscriber — moves the
executor into a worker thread that runs on a state snapshot. The deferred
Memory commit must still reach the live state, connected or not.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from tests.unit.conftest import edge, node
from tests.unit.test_host_check import _flow, _make_manager


async def _memory_sequence(*, with_python: bool, debug_subscriber: bool = False) -> list:
    nodes = [
        node("c", "const_value", {"value": "7", "data_type": "number"}),
        node("m", "memory", {"initial_value": "0", "data_type": "number"}),
    ]
    if with_python:
        nodes.append(node("py", "python_script", {"script": "result = 1"}))
    flow = _flow(nodes, [edge("c", "m", "value", "in")])
    manager = _make_manager()
    graph_id = "g"
    manager._graphs[graph_id] = ("test", True, flow)
    manager._node_state[graph_id] = {}

    class _Ws:
        def has_logic_debug_subscribers(self, _graph_id):
            return debug_subscriber

        async def broadcast_logic_run(self, *_args, **_kwargs):
            return None

    sequence = []
    with patch("obs.api.v1.websocket.get_ws_manager", return_value=_Ws()):
        for _ in range(3):
            out = await manager._execute_graph(graph_id, "test", flow, {})
            sequence.append(out["m"]["out"])
    return sequence


@pytest.mark.asyncio
async def test_memory_without_python_commits_its_input():
    assert await _memory_sequence(with_python=False) == [0, 7, 7]


@pytest.mark.asyncio
async def test_memory_commits_its_input_next_to_an_unconnected_python_script():
    assert await _memory_sequence(with_python=True) == [0, 7, 7]


@pytest.mark.asyncio
async def test_memory_commits_its_input_while_a_debug_subscriber_watches():
    assert await _memory_sequence(with_python=False, debug_subscriber=True) == [0, 7, 7]

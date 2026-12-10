"""Memory commits its input when the graph runs in the executor worker (#1263).

A python_script anywhere on the sheet — or a debug subscriber — moves the
executor into a worker thread that runs on a state snapshot. The deferred
Memory commit must still reach the live state, connected or not — and, as it
runs after the run's async actions, must not let an older run that resumes late
overwrite a value a newer run already stored.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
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


def _memory_with_host_check(value: int):
    return _flow(
        [
            node("c", "const_value", {"value": str(value), "data_type": "number"}),
            node("m", "memory", {"initial_value": "0", "data_type": "number"}),
            node("hc", "host_check", {"host": "test.invalid", "timeout_s": 1, "count": 1}),
        ],
        [edge("c", "m", "value", "in")],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("debug_older", [True, False], ids=["debug-run", "regular-run"])
@pytest.mark.parametrize("save_between_runs", [False, True], ids=["same-version", "saved-between"])
async def test_a_slow_older_run_does_not_overwrite_a_newer_memory_value(save_between_runs, debug_older):
    """Review finding on PR #1499: the older run waits on a Host Check while newer runs commit."""
    manager = _make_manager()
    manager._graphs["g"] = ("test", True, _memory_with_host_check(2))
    ping_started = asyncio.Event()
    release_ping = asyncio.Event()

    async def ping(*_args):
        ping_started.set()
        await release_ping.wait()
        return True, 1.0

    ws = SimpleNamespace(has_logic_debug_subscribers=lambda _graph_id: False)
    older_overrides = {"m": {"in": 1}, "hc": {"trigger": True}}
    with (
        patch("obs.api.v1.websocket.get_ws_manager", return_value=ws),
        patch("obs.logic.manager._ping_host", side_effect=ping),
    ):
        run = manager.execute_graph_debug if debug_older else manager.execute_graph
        older = asyncio.create_task(run("g", older_overrides))
        try:
            await asyncio.wait_for(ping_started.wait(), 3)
            expected = 2
            if save_between_runs:
                expected = 3
                manager._db.fetchall.return_value = [
                    {
                        "id": "g",
                        "name": "test",
                        "enabled": 1,
                        "flow_data": _memory_with_host_check(expected).model_dump_json(),
                        "node_state": None,
                    }
                ]
                manager.invalidate_cache("g")
                await manager.reload()
            await manager.execute_graph("g")
            assert (await manager.execute_graph("g"))["m"]["out"] == expected
        finally:
            release_ping.set()
            await asyncio.wait_for(older, 3)
        assert (await manager.execute_graph("g"))["m"]["out"] == expected


@pytest.mark.asyncio
async def test_an_older_run_still_commits_when_no_newer_run_stored_the_memory():
    """The guard only yields to a newer commit; without one the late run's value is stored."""
    manager = _make_manager()
    manager._graphs["g"] = ("test", True, _memory_with_host_check(2))
    release_ping = asyncio.Event()
    ping_started = asyncio.Event()

    async def ping(*_args):
        ping_started.set()
        await release_ping.wait()
        return True, 1.0

    ws = SimpleNamespace(has_logic_debug_subscribers=lambda _graph_id: False)
    with (
        patch("obs.api.v1.websocket.get_ws_manager", return_value=ws),
        patch("obs.logic.manager._ping_host", side_effect=ping),
    ):
        older = asyncio.create_task(manager.execute_graph("g", {"m": {"in": 5}, "hc": {"trigger": True}}))
        await asyncio.wait_for(ping_started.wait(), 3)
        release_ping.set()
        await asyncio.wait_for(older, 3)
        assert manager._hysteresis["g"]["m"] == {"value": 5}


@pytest.mark.asyncio
async def test_memory_commit_sequences_are_dropped_with_their_graph():
    manager = _make_manager()
    manager._memory_commit_seqs.update({"kept": {"m": 1}, "gone": {"m": 2}})
    manager._db.fetchall.return_value = [
        {"id": "kept", "name": "kept", "enabled": 1, "flow_data": _memory_with_host_check(1).model_dump_json(), "node_state": None}
    ]
    await manager.reload()
    assert manager._memory_commit_seqs == {"kept": {"m": 1}}

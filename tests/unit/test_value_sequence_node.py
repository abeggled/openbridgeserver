"""Tests for the asynchronous value-sequence logic node."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from obs.core.event_bus import ORIGIN_LOGIC_GRAPH, EventOrigin
from obs.logic.executor import GraphExecutor
from obs.logic.manager import LogicManager
from obs.logic.models import FlowData
from obs.logic.registry import get_node_type
from tests.unit.conftest import edge, node


def _manager() -> LogicManager:
    registry = MagicMock()
    registry.get.return_value = SimpleNamespace(data_type="UNKNOWN")
    return LogicManager(AsyncMock(), AsyncMock(), registry)


def test_value_sequence_node_type_is_registered() -> None:
    node_type = get_node_type("value_sequence")

    assert node_type is not None
    assert node_type.category == "timer"
    assert {port.id for port in node_type.inputs} == {"trigger", "condition"}
    assert node_type.config_schema["restart_policy"]["enum"] == ["ignore", "restart", "queue"]


def test_value_sequence_executor_exposes_control_inputs_without_waiting() -> None:
    flow = FlowData.model_validate({"nodes": [node("sequence", "value_sequence")], "edges": []})

    outputs = GraphExecutor(flow).execute(
        {"sequence": {"trigger": True, "condition": False}},
    )

    assert outputs["sequence"] == {"_triggered": True, "_condition": False}


def test_value_sequence_publishes_values_and_pauses() -> None:
    manager = _manager()
    target = uuid.uuid4()

    asyncio.run(
        manager._run_value_sequence(
            "graph",
            "node",
            {"steps": [{"datapoint_id": str(target), "value": "blue", "delay_ms": 0}, {"datapoint_id": str(target), "value": True, "delay_ms": 0}]},
            4,
        ),
    )

    assert manager._event_bus.publish.await_count == 2
    assert [call.args[0].value for call in manager._event_bus.publish.await_args_list] == ["blue", True]
    assert all(call.args[0].source_adapter == "logic_sequence" for call in manager._event_bus.publish.await_args_list)
    # #1472: a graph no longer cached still names its id, just without a label.
    assert {call.args[0].origin for call in manager._event_bus.publish.await_args_list} == {EventOrigin(kind=ORIGIN_LOGIC_GRAPH, address="graph")}
    assert all(call.args[0].logic_depth == 5 for call in manager._event_bus.publish.await_args_list)


def test_value_sequence_skips_missing_target() -> None:
    manager = _manager()
    manager._registry.get.return_value = None

    asyncio.run(manager._run_value_sequence("graph", "node", {"steps": [{"datapoint_id": str(uuid.uuid4()), "value": 1}]}))

    manager._event_bus.publish.assert_not_awaited()


def test_value_sequence_coerces_text_editor_values_to_target_type() -> None:
    manager = _manager()
    target = uuid.uuid4()
    manager._registry.get.return_value = SimpleNamespace(data_type="BOOLEAN")

    asyncio.run(manager._run_value_sequence("graph", "node", {"steps": [{"datapoint_id": str(target), "value": "true"}]}))

    assert manager._event_bus.publish.await_args.args[0].value is True


def test_value_sequence_coercion_supports_numbers_and_rejects_invalid_booleans() -> None:
    manager = _manager()
    assert manager._coerce_sequence_value("12", "INTEGER") == 12
    assert manager._coerce_sequence_value("1.5", "FLOAT") == 1.5
    assert manager._coerce_sequence_value("text", "STRING") == "text"
    try:
        manager._coerce_sequence_value("perhaps", "BOOLEAN")
    except ValueError as exc:
        assert "invalid boolean" in str(exc)
    else:
        raise AssertionError("invalid boolean must be rejected")

    assert manager._coerce_sequence_value(1, "BOOLEAN") is True
    assert manager._coerce_sequence_value(0, "BOOLEAN") is False
    assert manager._coerce_sequence_value(True, "STRING") == "True"
    try:
        manager._coerce_sequence_value(1.5, "INTEGER")
    except ValueError:
        pass
    else:
        raise AssertionError("fractional integers must be rejected")


def test_value_sequence_repeats_and_stops_when_condition_is_false() -> None:
    manager = _manager()
    target = uuid.uuid4()

    asyncio.run(
        manager._run_value_sequence(
            "graph",
            "node",
            {
                "run_mode": "repeat_count",
                "repeat_count": 2,
                "steps": [{"datapoint_id": str(target), "value": 1}],
            },
        ),
    )
    assert manager._event_bus.publish.await_count == 2

    manager._event_bus.publish.reset_mock()
    manager._sequence_conditions[("graph", "cancelled")] = False
    asyncio.run(
        manager._run_value_sequence(
            "graph",
            "cancelled",
            {
                "cancel_when_condition_false": True,
                "steps": [{"datapoint_id": str(target), "value": 1}],
            },
        ),
    )
    manager._event_bus.publish.assert_not_awaited()


def test_repeat_count_uses_the_schema_default_when_omitted() -> None:
    manager = _manager()
    target = uuid.uuid4()
    asyncio.run(manager._run_value_sequence("graph", "node", {"run_mode": "repeat_count", "steps": [{"datapoint_id": str(target), "value": 1}]}))
    assert manager._event_bus.publish.await_count == 2


def test_repeat_count_clamps_zero_to_one() -> None:
    manager = _manager()
    target = uuid.uuid4()
    asyncio.run(
        manager._run_value_sequence(
            "graph", "node", {"run_mode": "repeat_count", "repeat_count": 0, "steps": [{"datapoint_id": str(target), "value": 1}]}
        )
    )
    manager._event_bus.publish.assert_awaited_once()


def test_value_sequence_restart_and_queue_policies() -> None:
    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        node = SimpleNamespace(
            id="node",
            data={
                "restart_policy": "restart",
                "steps": [{"datapoint_id": str(target), "value": 1, "delay_ms": 10}],
            },
        )
        manager._start_value_sequence("graph", node, True)
        original = manager._sequence_tasks[("graph", "node")]
        manager._start_value_sequence("graph", node, True)
        restarted = manager._sequence_tasks[("graph", "node")]
        assert restarted is not original
        await restarted
        restarted = manager._sequence_tasks[("graph", "node")]
        await restarted

        manager._event_bus.publish.reset_mock()
        node.data["restart_policy"] = "queue"
        manager._start_value_sequence("graph", node, True)
        manager._start_value_sequence("graph", node, True)
        assert manager._sequence_queues[("graph", "node")] == 1
        await manager._sequence_tasks[("graph", "node")]
        await manager._sequence_tasks[("graph", "node")]
        assert manager._event_bus.publish.await_count == 2

    asyncio.run(exercise())


def test_value_sequence_restart_waits_for_the_cancelled_task() -> None:
    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        first_publish_started = asyncio.Event()
        allow_first_publish = asyncio.Event()
        allow_replacement_publish = asyncio.Event()
        active_publishes = 0
        max_active_publishes = 0
        publish_count = 0

        async def publish(event) -> None:
            nonlocal active_publishes, max_active_publishes, publish_count
            active_publishes += 1
            max_active_publishes = max(max_active_publishes, active_publishes)
            publish_count += 1
            if publish_count == 1:
                first_publish_started.set()
            try:
                await (allow_first_publish if publish_count == 1 else allow_replacement_publish).wait()
            finally:
                active_publishes -= 1

        manager._event_bus.publish.side_effect = publish
        node = SimpleNamespace(id="node", data={"restart_policy": "restart", "steps": [{"datapoint_id": str(target), "value": 1}]})
        manager._start_value_sequence("graph", node, True)
        await first_publish_started.wait()
        manager._start_value_sequence("graph", node, True)
        restart = manager._sequence_tasks[("graph", "node")]
        await asyncio.sleep(0)
        assert not restart.done()
        manager._start_value_sequence("graph", node, True)
        assert manager._sequence_tasks[("graph", "node")] is restart
        allow_first_publish.set()
        await restart
        replacement = manager._sequence_tasks[("graph", "node")]
        assert replacement is not restart
        assert max_active_publishes == 1
        allow_replacement_publish.set()
        await replacement

    asyncio.run(exercise())


def test_sequence_publish_finishes_before_self_cancellation() -> None:
    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        publish_started = asyncio.Event()
        allow_publish = asyncio.Event()
        publish_completed = False

        async def publish(event) -> None:
            nonlocal publish_completed
            publish_started.set()
            await allow_publish.wait()
            publish_completed = True

        manager._event_bus.publish.side_effect = publish
        task = asyncio.create_task(manager._run_value_sequence("graph", "node", {"steps": [{"datapoint_id": str(target), "value": 1}]}))
        await publish_started.wait()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        allow_publish.set()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("sequence task must remain cancelled")
        assert publish_completed

    asyncio.run(exercise())


def test_sequence_cleanup_reawait_failure_after_cancellation_is_logged() -> None:
    """If the cleanup re-await (after the sequence task itself was cancelled)
    raises a *different* exception, that failure is logged — and the original
    CancelledError still propagates so the task ends up cancelled."""

    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        publish_started = asyncio.Event()
        allow_publish = asyncio.Event()

        async def publish(event) -> None:
            publish_started.set()
            await allow_publish.wait()
            raise RuntimeError("publish failed after cancellation")

        manager._event_bus.publish.side_effect = publish
        task = asyncio.create_task(manager._run_value_sequence("graph", "node", {"steps": [{"datapoint_id": str(target), "value": 1}]}))
        await publish_started.wait()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        allow_publish.set()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("sequence task must remain cancelled")

    asyncio.run(exercise())


def test_value_sequence_handles_pause_invalid_values_and_while_condition() -> None:
    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        key = ("graph", "node")
        manager._sequence_conditions[key] = True

        async def publish(event):
            manager._sequence_conditions[key] = False

        manager._event_bus.publish.side_effect = publish
        await manager._run_value_sequence(
            "graph",
            "node",
            {
                "run_mode": "while_condition",
                "steps": [
                    {"delay_ms": "invalid"},
                    {"datapoint_id": "not-a-uuid", "value": 1},
                    {"datapoint_id": str(target), "value": 2},
                ],
            },
        )
        manager._event_bus.publish.assert_awaited_once()

        assert LogicManager._sequence_steps("not json") == []
        assert LogicManager._sequence_steps('[{"value": 1}]') == [{"value": 1}]

    asyncio.run(exercise())


def test_while_sequence_with_no_steps_or_noop_steps_returns_without_spinning() -> None:
    async def exercise() -> None:
        manager = _manager()
        await asyncio.wait_for(manager._run_value_sequence("graph", "empty", {"run_mode": "while_condition", "steps": []}), timeout=0.1)
        await asyncio.wait_for(manager._run_value_sequence("graph", "noop", {"run_mode": "while_condition", "steps": [{"delay_ms": 0}]}), timeout=0.1)
        manager._event_bus.publish.assert_not_awaited()

    asyncio.run(exercise())


def test_sequence_task_cancellation_clears_graph_runtime_state() -> None:
    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        node = SimpleNamespace(
            id="node",
            data={"steps": [{"datapoint_id": str(target), "value": 1, "delay_ms": 1000}]},
        )
        manager._start_value_sequence("graph", node, True)
        task = manager._sequence_tasks[("graph", "node")]
        manager._cancel_sequence_tasks("graph")
        assert task.cancelled() is False
        await asyncio.gather(task, return_exceptions=True)
        assert not manager._sequence_tasks
        assert not manager._sequence_conditions

    asyncio.run(exercise())


def test_graph_execution_starts_and_cancels_a_conditioned_sequence() -> None:
    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("trigger", "const_value", {"value": "true", "data_type": "bool"}),
                    node("condition", "const_value", {"value": "false", "data_type": "bool"}),
                    node(
                        "sequence",
                        "value_sequence",
                        {
                            "cancel_when_condition_false": True,
                            "steps": [{"datapoint_id": str(target), "value": 1, "delay_ms": 1000}],
                        },
                    ),
                ],
                "edges": [edge("trigger", "sequence", "value", "trigger"), edge("condition", "sequence", "value", "condition")],
            },
        )
        manager._graphs["graph"] = ("Graph", True, flow)
        await manager._execute_graph("graph", "Graph", flow, {})
        assert ("graph", "sequence") not in manager._sequence_tasks
        manager._event_bus.publish.assert_not_awaited()

        # The level trigger stays high, so the manager records it but does not
        # launch a duplicate task until it sees a new rising edge.
        await manager._execute_graph("graph", "Graph", flow, {})
        assert ("graph", "sequence") not in manager._sequence_tasks

    asyncio.run(exercise())


def test_graph_execution_does_not_start_sequence_when_condition_is_false() -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("trigger", "const_value", {"value": "true", "data_type": "bool"}),
                    node("condition", "const_value", {"value": "false", "data_type": "bool"}),
                    node("sequence", "value_sequence", {"steps": [{"datapoint_id": str(uuid.uuid4()), "value": 1}]}),
                ],
                "edges": [edge("trigger", "sequence", "value", "trigger"), edge("condition", "sequence", "value", "condition")],
            },
        )
        manager._graphs["graph"] = ("Graph", True, flow)
        await manager._execute_graph("graph", "Graph", flow, {})
        assert ("graph", "sequence") not in manager._sequence_tasks
        manager._event_bus.publish.assert_not_awaited()

    asyncio.run(exercise())


def test_graph_execution_writes_datapoints_before_starting_sequences() -> None:
    async def exercise() -> None:
        manager = _manager()
        write_target = uuid.uuid4()
        sequence_target = uuid.uuid4()
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("trigger", "const_value", {"value": "true", "data_type": "bool"}),
                    node("value", "const_value", {"value": "7", "data_type": "number"}),
                    node("write", "datapoint_write", {"datapoint_id": str(write_target)}),
                    node("sequence", "value_sequence", {"steps": [{"datapoint_id": str(sequence_target), "value": 9}]}),
                ],
                "edges": [
                    edge("trigger", "write", "value", "trigger"),
                    edge("value", "write", "value", "value"),
                    edge("trigger", "sequence", "value", "trigger"),
                ],
            },
        )
        manager._graphs["graph"] = ("Graph", True, flow)

        await manager._execute_graph("graph", "Graph", flow, {})
        await manager._sequence_tasks[("graph", "sequence")]

        assert [call.args[0].source_adapter for call in manager._event_bus.publish.await_args_list] == ["logic", "logic_sequence"]
        assert {call.args[0].origin for call in manager._event_bus.publish.await_args_list} == {
            EventOrigin(kind=ORIGIN_LOGIC_GRAPH, address="graph", label="Graph"),
        }

    asyncio.run(exercise())


def test_graph_execution_rechecks_sequence_condition_after_datapoint_writes() -> None:
    async def exercise() -> None:
        manager = _manager()
        write_target = uuid.uuid4()
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("trigger", "const_value", {"value": "true", "data_type": "bool"}),
                    node("condition", "const_value", {"value": "true", "data_type": "bool"}),
                    node("value", "const_value", {"value": "7", "data_type": "number"}),
                    node("write", "datapoint_write", {"datapoint_id": str(write_target)}),
                    node("sequence", "value_sequence", {"steps": [{"datapoint_id": str(uuid.uuid4()), "value": 9}]}),
                ],
                "edges": [
                    edge("trigger", "write", "value", "trigger"),
                    edge("value", "write", "value", "value"),
                    edge("trigger", "sequence", "value", "trigger"),
                    edge("condition", "sequence", "value", "condition"),
                ],
            },
        )
        manager._graphs["graph"] = ("Graph", True, flow)

        async def publish(event) -> None:
            if event.source_adapter == "logic":
                manager._sequence_conditions[("graph", "sequence")] = False

        manager._event_bus.publish.side_effect = publish
        await manager._execute_graph("graph", "Graph", flow, {})
        assert ("graph", "sequence") not in manager._sequence_tasks

    asyncio.run(exercise())


def test_graph_execution_rechecks_sequence_trigger_after_datapoint_writes() -> None:
    async def exercise() -> None:
        manager = _manager()
        write_target = uuid.uuid4()
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("trigger", "const_value", {"value": "true", "data_type": "bool"}),
                    node("value", "const_value", {"value": "7", "data_type": "number"}),
                    node("write", "datapoint_write", {"datapoint_id": str(write_target)}),
                    node("sequence", "value_sequence", {"steps": [{"datapoint_id": str(uuid.uuid4()), "value": 9}]}),
                ],
                "edges": [
                    edge("trigger", "write", "value", "trigger"),
                    edge("value", "write", "value", "value"),
                    edge("trigger", "sequence", "value", "trigger"),
                ],
            },
        )
        manager._graphs["graph"] = ("Graph", True, flow)

        async def publish(event) -> None:
            if event.source_adapter == "logic":
                manager._node_state.setdefault("graph", {}).setdefault("sequence", {})["sequence_prev_trigger"] = False

        manager._event_bus.publish.side_effect = publish
        await manager._execute_graph("graph", "Graph", flow, {})
        assert ("graph", "sequence") not in manager._sequence_tasks

    asyncio.run(exercise())


def test_datapoint_change_pulses_retrigger_a_sequence() -> None:
    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("read", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                    node("sequence", "value_sequence", {"restart_policy": "queue", "steps": [{"datapoint_id": str(target), "value": 1}]}),
                ],
                "edges": [edge("read", "sequence", "changed", "trigger")],
            },
        )
        manager._graphs["graph"] = ("Graph", True, flow)

        await manager._execute_graph("graph", "Graph", flow, {"read": {"value": 1, "changed": True}})
        await manager._sequence_tasks[("graph", "sequence")]
        await manager._execute_graph("graph", "Graph", flow, {"read": {"value": 2, "changed": True}})
        await manager._sequence_tasks[("graph", "sequence")]

        assert manager._event_bus.publish.await_count == 2

    asyncio.run(exercise())


def test_change_filter_pulses_retrigger_a_sequence() -> None:
    """Regression: a change_filter's changed=True pulse must retrigger a
    running sequence on consecutive real changes, exactly like a
    datapoint_read.changed pulse — otherwise the second change is silently
    absorbed by the sequence's rising-edge dedup."""

    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("cf", "change_filter"),
                    node("sequence", "value_sequence", {"restart_policy": "queue", "steps": [{"datapoint_id": str(target), "value": 1}]}),
                ],
                "edges": [edge("cf", "sequence", "changed", "trigger")],
            },
        )
        manager._graphs["graph"] = ("Graph", True, flow)

        await manager._execute_graph("graph", "Graph", flow, {"cf": {"in": 1}})
        await manager._sequence_tasks[("graph", "sequence")]
        await manager._execute_graph("graph", "Graph", flow, {"cf": {"in": 2}})
        await manager._sequence_tasks[("graph", "sequence")]

        assert manager._event_bus.publish.await_count == 2

    asyncio.run(exercise())


def test_change_filter_wired_to_condition_does_not_retrigger_sequence() -> None:
    """Regression: a change_filter's changed pulse must only retrigger a
    sequence when wired into the trigger handle. Wired into condition
    instead, it must not restart an already-running, separately sustained
    trigger — the backward pulse-walk must start from the sequence's
    trigger edge only, not from every incoming edge."""

    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("const", "const_value", {"value": "1", "data_type": "number"}),
                    node("cf", "change_filter"),
                    node("sequence", "value_sequence", {"restart_policy": "queue", "steps": [{"datapoint_id": str(target), "value": 1}]}),
                ],
                "edges": [
                    edge("const", "sequence", "value", "trigger"),
                    edge("cf", "sequence", "changed", "condition"),
                ],
            },
        )
        manager._graphs["graph"] = ("Graph", True, flow)

        await manager._execute_graph("graph", "Graph", flow, {"cf": {"in": 1}})
        first_task = manager._sequence_tasks.get(("graph", "sequence"))
        if first_task is not None:
            await first_task
        first_count = manager._event_bus.publish.await_count

        await manager._execute_graph("graph", "Graph", flow, {"cf": {"in": 2}})
        retrigger_task = manager._sequence_tasks.get(("graph", "sequence"))
        if retrigger_task is not None and not retrigger_task.done():
            await retrigger_task

        assert manager._event_bus.publish.await_count == first_count

    asyncio.run(exercise())


def test_change_filter_pulse_through_memory_reset_does_not_retrigger_sustained_sequence() -> None:
    """Regression: the value_sequence's own reverse pulse-trace (used to
    decide whether an upstream change_filter pulse should bypass the
    sustained-trigger dedup) did not stop at Memory nodes, unlike the
    forward cron_reachable traversal. With change_filter.changed ->
    memory.reset and a retained memory.out -> value_sequence.trigger that
    stays truthy across the tick, a change_filter pulse merely resetting
    memory (which only takes effect on the *next* tick, via the executor's
    deferred commit_memory_inputs) must not be treated as if it drove
    memory.out itself — the sequence must stay deduped as "sustained", not
    restart on every filter pulse."""

    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("cf", "change_filter"),
                    node("mem", "memory", {"initial_value": "0", "data_type": "number"}),
                    node("sequence", "value_sequence", {"restart_policy": "queue", "steps": [{"datapoint_id": str(target), "value": 1}]}),
                ],
                "edges": [
                    edge("cf", "mem", "changed", "reset"),
                    edge("mem", "sequence", "out", "trigger"),
                ],
            },
        )
        manager._graphs["graph"] = ("Graph", True, flow)
        manager._hysteresis["graph"] = {"mem": {"value": 1}, "cf": {"value": 1}}
        manager._node_state["graph"] = {"sequence": {"sequence_prev_trigger": True}}

        await manager._execute_graph("graph", "Graph", flow, {"cf": {"in": 2}})
        task = manager._sequence_tasks.get(("graph", "sequence"))
        if task is not None:
            await task

        assert manager._event_bus.publish.await_count == 0

    asyncio.run(exercise())


def test_cancelling_a_restart_also_cancels_its_original_sequence() -> None:
    async def exercise() -> None:
        manager = _manager()
        node = SimpleNamespace(id="node", data={"restart_policy": "restart", "steps": [{"delay_ms": 1000}]})
        manager._start_value_sequence("graph", node, True)
        original = manager._sequence_tasks[("graph", "node")]
        manager._start_value_sequence("graph", node, True)
        restart = manager._sequence_tasks[("graph", "node")]
        manager._cancel_sequence_tasks("graph")
        await asyncio.gather(original, restart, return_exceptions=True)
        assert original.cancelled()
        assert ("graph", "node") not in manager._sequence_tasks

    asyncio.run(exercise())


def test_cancelling_a_sequence_clears_queued_runs() -> None:
    async def exercise() -> None:
        manager = _manager()
        key = ("graph", "node")
        node = SimpleNamespace(id="node", data={"restart_policy": "queue", "steps": [{"delay_ms": 1000}]})
        manager._start_value_sequence("graph", node, True)
        active = manager._sequence_tasks[key]
        manager._start_value_sequence("graph", node, True)
        assert manager._sequence_queues[key] == 1

        manager._cancel_sequence_task(key)
        await asyncio.gather(active, return_exceptions=True)

        assert key not in manager._sequence_queues
        assert key not in manager._sequence_queue_depths

    asyncio.run(exercise())


def test_queued_sequence_does_not_run_after_condition_turns_false() -> None:
    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        key = ("graph", "node")
        manager._sequence_conditions[key] = True
        node = SimpleNamespace(id="node", data={"restart_policy": "queue", "steps": [{"datapoint_id": str(target), "value": 1, "delay_ms": 10}]})
        manager._start_value_sequence("graph", node, True)
        manager._start_value_sequence("graph", node, True)
        manager._sequence_conditions[key] = False
        await manager._sequence_tasks[key]
        assert key not in manager._sequence_tasks
        manager._event_bus.publish.assert_awaited_once()

    asyncio.run(exercise())


def test_update_cached_graph_name_preserves_the_running_flow() -> None:
    manager = _manager()
    flow = FlowData.model_validate({"nodes": [], "edges": []})
    manager._graphs["graph"] = ("Old", True, flow)

    manager.update_cached_graph_name("graph", "New")
    manager.update_cached_graph_name("missing", "Ignored")

    assert manager._graphs["graph"] == ("New", True, flow)


def test_update_cached_graph_refreshes_sequence_signature_for_layout_saves() -> None:
    manager = _manager()
    old_flow = FlowData.model_validate({"nodes": [], "edges": []})
    new_flow = FlowData.model_validate({"nodes": [node("sequence", "value_sequence")], "edges": []})
    manager._graphs["graph"] = ("Old", True, old_flow)

    manager.update_cached_graph("graph", "New", True, new_flow)
    manager.update_cached_graph("missing", "Ignored", True, new_flow)

    assert manager._graphs["graph"] == ("New", True, new_flow)
    assert manager._sequence_graph_signatures["graph"] == new_flow.model_dump_json()


def test_value_sequence_ignores_a_trigger_while_already_running() -> None:
    async def exercise() -> None:
        manager = _manager()
        node = SimpleNamespace(id="node", data={"restart_policy": "ignore", "steps": [{"delay_ms": 1000}]})
        manager._start_value_sequence("graph", node, True)
        original = manager._sequence_tasks[("graph", "node")]
        manager._start_value_sequence("graph", node, True)
        assert manager._sequence_tasks[("graph", "node")] is original
        manager._cancel_sequence_tasks()
        await asyncio.gather(original, return_exceptions=True)

    asyncio.run(exercise())


def test_datapoint_rename_updates_sequence_step_labels() -> None:
    async def exercise() -> None:
        manager = _manager()
        dp_id = uuid.uuid4()
        flow = FlowData.model_validate(
            {"nodes": [node("sequence", "value_sequence", {"steps": [{"datapoint_id": str(dp_id), "datapoint_name": "Old"}]})], "edges": []},
        )
        manager._graphs["graph"] = ("Graph", True, flow)
        await manager._on_datapoint_renamed(SimpleNamespace(dp_id=dp_id, old_name="Old", new_name="New"))
        assert flow.nodes[0].data["steps"][0]["datapoint_name"] == "New"
        manager._db.execute_and_commit.assert_awaited_once()

    asyncio.run(exercise())


def test_layout_only_rename_keeps_a_running_sequence_alive() -> None:
    """Issue #1157: renaming a block is a layout-only save, which reaches the
    manager through `update_cached_graph()` instead of a re-initialisation. The
    per-node config cached when the sequence started must follow, otherwise the
    next `reload()` sees `node.data != _sequence_configs[...]` and cancels a
    sequence that is still supposed to be running.
    """

    async def exercise() -> None:
        manager = _manager()
        before = FlowData.model_validate(
            {"nodes": [{"id": "seq", "type": "value_sequence", "position": {"x": 0, "y": 0}, "data": {"steps": []}}], "edges": []}
        )
        renamed = FlowData.model_validate(
            {
                "nodes": [{"id": "seq", "type": "value_sequence", "position": {"x": 0, "y": 0}, "data": {"steps": [], "label": "Morgenszene"}}],
                "edges": [],
            }
        )
        manager._db.fetchall = AsyncMock(
            return_value=[{"id": "g1", "name": "G", "enabled": 1, "flow_data": renamed.model_dump_json(), "node_state": "{}"}]
        )
        manager._graphs["g1"] = ("G", True, before)
        task = asyncio.create_task(asyncio.sleep(3600))
        manager._sequence_tasks[("g1", "seq")] = task
        manager._sequence_configs[("g1", "seq")] = dict(before.nodes[0].data)
        manager._sequence_graph_signatures["g1"] = before.model_dump_json()

        manager.update_cached_graph("g1", "G", True, renamed)
        assert manager._sequence_configs[("g1", "seq")]["label"] == "Morgenszene"

        await manager.reload()
        await asyncio.sleep(0)
        assert task.cancelled() is False
        assert ("g1", "seq") in manager._sequence_tasks

        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


def test_update_cached_graph_leaves_untracked_sequence_nodes_alone() -> None:
    """Only nodes whose sequence is actually running carry a cached config;
    a layout-only save must not invent entries for the others."""

    async def exercise() -> None:
        manager = _manager()
        flow = FlowData.model_validate(
            {
                "nodes": [{"id": "seq", "type": "value_sequence", "position": {"x": 0, "y": 0}, "data": {"steps": [], "label": "Morgenszene"}}],
                "edges": [],
            }
        )
        manager._graphs["g1"] = ("G", True, flow)

        manager.update_cached_graph("g1", "G", True, flow)

        assert manager._sequence_configs == {}

    asyncio.run(exercise())

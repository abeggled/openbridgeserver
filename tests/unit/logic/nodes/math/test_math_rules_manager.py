"""``math_rules`` in a real LogicManager run: unused inputs and idle pulses (issue #1658)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from obs.adapters.message.providers.base import MessageSendResult
from obs.logic import math_rules
from obs.logic.executor import GraphExecutor
from obs.logic.graph_analysis import topology_warnings
from tests.unit.conftest import edge, make_executor, node
from tests.unit.test_host_check import _flow, _make_manager


def read(node_id):
    return node(node_id, "datapoint_read", {"datapoint_id": str(uuid.uuid4())})


def rules(*expressions, **data):
    return node("m", "math_rules", {"rules": [{"expression": e} for e in expressions], **data})


async def run_events(nodes, edges, events, **options):
    """Run one event per entry and return the values handed to the Write Object."""
    manager = _make_manager()
    nodes = [*nodes, node("w", "datapoint_write", {"datapoint_id": str(uuid.uuid4())})]
    flow = _flow(nodes, edges)
    manager._graphs["g"] = ("test", True, flow)
    manager._node_state["g"] = {}
    written = []
    for source, value in events:
        with patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")):
            out = await manager._execute_graph("g", "test", flow, {source: {"value": value, "changed": True}}, **options)
        written.append(out["w"]["_write_value"])
    return written


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "handle"), [("edge_detect", "rising"), ("change_filter", "changed")])
@pytest.mark.parametrize(("expression", "expected"), [("max(in1, in2)", 50), ("in1 + in2", None)])
async def test_idle_pulse_only_holds_back_a_result_that_depends_on_it(kind, handle, expression, expected):
    written = await run_events(
        [read("a"), read("b"), node("p", kind), rules(expression)],
        [edge("a", "p", "value"), edge("p", "m", handle, "in1"), edge("b", "m", "value", "in2"), edge("m", "w", "result", "value")],
        [("b", 50)],
    )
    assert written == [expected]


@pytest.mark.asyncio
async def test_unused_input_without_a_value_does_not_block_a_change_filter():
    written = await run_events(
        [read("a"), read("b"), rules("in1 * 2"), node("cf", "change_filter")],
        [edge("a", "m", "value", "in1"), edge("b", "m", "value", "in2"), edge("m", "cf", "result"), edge("cf", "w", "out", "value")],
        [("a", 1), ("a", 2)],
    )
    assert written == [2, 4]


@pytest.mark.parametrize("handle", ["in2", "in3"])  # unused, and left over from a higher input count
def test_failed_producer_on_an_unused_input_does_not_fail_the_block(handle):
    nodes = [
        node("a", "const_value", {"value": "10"}),
        node("bad", "math_formula", {"formula": "1/0"}),
        rules("in1 * 2"),
        node("cf", "change_filter"),
    ]
    edges = [edge("a", "m", "value", "in1"), edge("bad", "m", "result", handle), edge("m", "cf", "result")]
    assert make_executor(nodes, edges).execute()["m"] == {"result": 20}


def test_rule_helpers():
    assert math_rules.expressions({"rules": [{"expression": 0}, {}, 1]}) == ["0", "", ""]
    assert math_rules.expressions({"rules": None}) == []
    assert math_rules.used_inputs({"input_count": 3, "rules": [{"expression": "in1 +"}, {"expression": "x + in3 + in4"}]}) == {"in3"}
    assert [math_rules.input_count({"input_count": c}) for c in (float("nan"), float("inf"), 2.9, 10**400)] == [2, 20, 2, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize(("expression", "sent"), [("in1 > 10", 0), ("in1 > 10 or in2 > 99", 1)])
async def test_event_on_an_unused_input_sends_no_notification(expression, sent):
    providers = [{"provider": "telegram", "target": "alerts"}]
    flow = _flow(
        [
            node("a", "const_value", {"value": "20"}),
            read("b"),
            rules(expression),
            node("n", "notify_message", {"adapter_instance_id": "i", "providers": providers, "message": "Alarm"}),
        ],
        [edge("a", "m", "value", "in1"), edge("b", "m", "value", "in2"), edge("m", "n", "result", "trigger")],
    )
    manager = _make_manager()
    manager._graphs["g"] = ("test", True, flow)
    manager._node_state["g"] = {}
    adapter = MagicMock(adapter_type="MESSAGE")
    adapter.send_notification = AsyncMock(return_value=[MessageSendResult("telegram", "alerts", True)])
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        await manager._execute_graph("g", "test", flow, {"b": {"value": 5, "changed": True}})
    assert adapter.send_notification.await_count == sent


@pytest.mark.parametrize(("expression", "levels"), [("in1 > 10", {"d": False}), ("in1 > 10 or in2 > 99", {})])
def test_unused_input_without_a_value_leaves_the_trigger_level_known(expression, levels):
    known, unseeded = read("a"), read("b")
    flow = _flow(
        [known, unseeded, rules(expression), node("d", "timer_delay")],
        [edge("a", "m", "value", "in1"), edge("b", "m", "value", "in2"), edge("m", "d", "result", "trigger")],
    )
    manager = _make_manager()
    manager._registry.get_value.side_effect = lambda dp_id: SimpleNamespace(value=5) if str(dp_id) == known["data"]["datapoint_id"] else None
    manager._graphs["g"] = ("test", True, flow)
    assert manager._trigger_levels_now("g", flow, {"d"}) == levels


def test_a_rule_using_a_further_input_changes_the_settings_but_not_the_wiring():
    a, b = read("a"), read("b")
    edges = [edge("a", "m", "value", "in1"), edge("b", "m", "value", "in2"), edge("m", "d", "result", "trigger")]

    def signature(expression):
        return _make_manager()._timer_trigger_signature(_flow([a, b, rules(expression), node("d", "timer_delay")], edges), "d")

    before, after = signature("in1 > 10"), signature("in1 > 10 or in2 > 5")
    assert before[0] != after[0]
    assert before[1] == after[1]


async def run_with_idle_pulses(kind, handle, count, expression, config=None):
    pulses = range(1, count + 1)
    nodes = [read("a"), read("b"), *(node(f"p{i}", kind, config) for i in pulses), rules(expression, input_count=20)]
    edges = [edge("b", "m", "value", "in20"), edge("m", "w", "result", "value")]
    edges += [edge("a", f"p{i}", "value") for i in pulses] + [edge(f"p{i}", "m", handle, f"in{i}") for i in pulses]
    return await run_events(nodes, edges, [("b", 50)])


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "handle"), [("edge_detect", "rising"), ("change_filter", "changed")])
@pytest.mark.parametrize(
    ("expression", "expected"),
    [("in1 * in2 * in20", None), ("max(in1 * in2, in20)", 50)],  # only both pulses together decide the first one
)
async def test_idle_pulses_are_judged_together(kind, handle, expression, expected):
    assert await run_with_idle_pulses(kind, handle, 2, expression) == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "expected"), [(8, 50), (9, None)])
async def test_too_many_pulses_to_probe_count_as_decisive(count, expected):
    expression = f"max(in20, {', '.join(f'in{i}' for i in range(1, count + 1))})"
    assert await run_with_idle_pulses("edge_detect", "rising", count, expression) == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("statistics_first", [False, True])
async def test_a_steady_level_beside_the_pulse_is_not_probed(statistics_first):
    """Binary Statistics' total stays 2 whatever the pulse does; the wiring order must not matter."""
    from_pulse = [edge("p", "m", "rising", "in1"), edge("p", "s", "rising", "in1")]
    written = await run_events(
        [
            read("a"),
            read("b"),
            node("p", "edge_detect"),
            node("s", "binary_stats", {"input_count": 2}),
            rules("in3 if in2 > 1 else in1", input_count=3),
        ],
        [
            edge("a", "p", "value"),
            *(reversed(from_pulse) if statistics_first else from_pulse),
            edge("a", "s", "value", "in2"),
            edge("s", "m", "total", "in2"),
            edge("b", "m", "value", "in3"),
            edge("m", "w", "result", "value"),
        ],
        [("b", 50)],
    )
    assert written == [50]


@pytest.mark.asyncio
async def test_one_pulse_on_two_inputs_has_the_same_value_on_both():
    written = await run_events(
        [read("a"), read("b"), node("p", "edge_detect"), rules("in1 - in2 + in3", input_count=3)],
        [
            edge("a", "p", "value"),
            edge("p", "m", "rising", "in1"),
            edge("p", "m", "rising", "in2"),
            edge("b", "m", "value", "in3"),
            edge("m", "w", "result", "value"),
        ],
        [("b", 50)],
    )
    assert written == [50]


@pytest.mark.asyncio
async def test_the_pulse_combinations_are_probed_once_per_block():
    with patch.object(GraphExecutor, "_eval_math_rules", autospec=True, side_effect=GraphExecutor._eval_math_rules) as evaluate:
        written = await run_with_idle_pulses("edge_detect", "rising", 6, "max(in20, in1, in2, in3, in4, in5, in6)")
    assert written == [50]
    # 64 combinations in each of the two provenance passes of a run, not once per pulse edge.
    assert evaluate.call_count < 3 * 64


@pytest.mark.parametrize(
    ("expression", "fired"),
    [
        ("in1 > 0 or in2 > 0", False),  # true with and without the impulse
        ("in1 < 1", True),  # made true by the impulse
        ("1 / (1 - in1)", True),  # no result while the impulse is at rest
    ],
)
def test_an_impulse_reaches_an_alarm_only_if_it_makes_the_result_true(expression, fired):
    """The inverted impulse arrives as 0 and rests at 1."""
    nodes = [node("p", "edge_detect"), node("inv", "not"), read("b"), rules(expression), node("aa", "alarm_ack")]
    edges = [
        edge("p", "inv", "rising", "in1"),
        edge("inv", "m", "out", "in1"),
        edge("b", "m", "value", "in2"),
        edge("m", "aa", "result", "alarm"),
    ]
    outputs = {"p": {"rising": True}, "inv": {"out": False}, "b": {"value": 1}, "m": {"result": True}}
    assert make_executor(nodes, edges)._alarm_pulse_input("aa", outputs)[1] is fired


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("relay", "wiring", "expression", "expected"),
    [
        # Scaled on the way: the pulse arrives as 100, not as 1.
        (
            node("r", "math_rules", {"rules": [{"expression": "in1 * 100"}]}),
            [("p", "rising", "r", "in1"), ("r", "result", "m", "in1")],
            "max(in1, in3)",
            None,
        ),
        (node("r", "math_formula", {"formula": "a * 40"}), [("p", "rising", "r", "in1"), ("r", "result", "m", "in1")], "max(in1, in3)", 50),
        # Related pulses: rising and falling are never true together, a pulse and its NOT always differ.
        (None, [("p", "rising", "m", "in1"), ("p", "falling", "m", "in2")], "in3 + in1 * in2", 50),
        (None, [("p", "rising", "m", "in1"), ("p", "falling", "m", "in2")], "in3 + in1 + in2", None),
        (node("r", "not"), [("p", "rising", "m", "in1"), ("p", "rising", "r", "in1"), ("r", "out", "m", "in2")], "in1 + in2 + in3", 51),
        # One relay on two inputs.
        (node("r", "not"), [("p", "rising", "r", "in1"), ("r", "out", "m", "in1"), ("r", "out", "m", "in2")], "in1 - in2 + in3", 50),
        # A block with state in between: its output for another pulse is unknown.
        (node("r", "gate"), [("p", "rising", "r", "in"), ("b", "value", "r", "enable"), ("r", "out", "m", "in1")], "max(in1, in3)", None),
    ],
)
async def test_pulses_are_played_through_the_blocks_in_between(relay, wiring, expression, expected):
    written = await run_events(
        [read("a"), read("b"), node("p", "edge_detect"), *([relay] if relay else []), rules(expression, input_count=3)],
        [
            edge("a", "p", "value"),
            *(edge(source, target, out, into) for source, out, target, into in wiring),
            edge("b", "m", "value", "in3"),
            edge("m", "w", "result", "value"),
        ],
        [("b", 50)],
    )
    assert written == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(("rising", "expected"), [("10", 50), ("100", 100)])
async def test_a_fired_edge_writes_with_its_configured_value(rising, expected):
    written = await run_events(
        [read("a"), node("p", "edge_detect", {"value_rising": rising, "data_type": "number"}), rules("max(in1, in2 * 50)")],
        [edge("a", "p", "value"), edge("p", "m", "out", "in1"), edge("a", "m", "value", "in2"), edge("m", "w", "result", "value")],
        [("a", 0), ("a", 1)],
    )
    assert written[-1] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("expression", "expected"), [("max(in1, in2, in20)", 50), ("in1 + in2 + in20", None), ("in1 * in2 + in20", 50)])
async def test_an_idle_countdown_ends_or_is_aborted_but_never_both(expression, expected):
    written = await run_events(
        [read("b"), node("cd", "countdown", {"seconds": 60}), rules(expression, input_count=20)],
        [
            edge("cd", "m", "finished", "in1"),
            edge("cd", "m", "aborted", "in2"),
            edge("b", "m", "value", "in20"),
            edge("m", "w", "result", "value"),
        ],
        [("b", 50)],
    )
    assert written == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "expected"), [(8, [50, 51]), (9, [None, None])])
async def test_many_triggers_of_one_block_are_off_between_firings_and_bounded(count, expected):
    consumers = [{"id": f"t{i}", "mode": "trigger"} for i in range(1, count + 1)]
    used = ", ".join(f"in{i}" for i in range(1, count + 1))
    written = await run_events(
        [read("b"), node("h", "hems_surplus", {"consumers": consumers}), rules(f"max(in20, {used})", input_count=20)],
        [
            *(edge("h", "m", f"c_t{i}", f"in{i}") for i in range(1, count + 1)),
            edge("b", "m", "value", "in20"),
            edge("m", "w", "result", "value"),
        ],
        [("b", 50), ("b", 51)],
    )
    assert written == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("expression", "expected"), [("in1 * 0 + in2 + in3", 57), ("in1 + in2 + in3", None)])
async def test_the_value_of_a_change_filter_is_a_level_beside_its_pulse(expression, expected):
    written = await run_events(
        [read("a"), read("b"), node("cf", "change_filter"), rules(expression, input_count=3)],
        [
            edge("a", "cf", "value"),
            edge("cf", "m", "changed", "in1"),
            edge("cf", "m", "out", "in2"),
            edge("b", "m", "value", "in3"),
            edge("m", "w", "result", "value"),
        ],
        [("a", 7), ("b", 50)],
    )
    assert written[-1] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("overrides", "expected"), [({}, None), ({"m": {"in1": 0}}, 50)])
async def test_a_debug_override_replaces_the_pulse(overrides, expected):
    written = await run_events(
        [read("a"), read("b"), node("p", "edge_detect"), node("q", "edge_detect"), rules("in1 + in2 * 0 + in3", input_count=3)],
        [
            edge("a", "p", "value"),
            edge("a", "q", "value"),
            edge("p", "m", "rising", "in1"),
            edge("q", "m", "rising", "in2"),
            edge("b", "m", "value", "in3"),
            edge("m", "w", "result", "value"),
        ],
        [("b", 50)],
        debug_overrides=overrides,
    )
    assert written == [expected]


@pytest.mark.asyncio
async def test_the_value_output_of_an_edge_has_no_value_between_edges():
    written = await run_events(
        [read("a"), read("b"), node("p", "edge_detect"), rules("max(in1, in2)")],
        [edge("a", "p", "value"), edge("p", "m", "out", "in1"), edge("b", "m", "value", "in2"), edge("m", "w", "result", "value")],
        [("b", 50), ("b", 51)],
    )
    assert written == [None, None]


def test_a_failed_surplus_control_is_no_idle_trigger():
    nodes = [node("h", "hems_surplus", {"consumers": [{"id": "t", "mode": "trigger"}]}), rules("in1 + 1")]
    executor = make_executor(nodes, [edge("h", "m", "c_t", "in1")])
    with patch("obs.logic.executor.hems_surplus.evaluate", side_effect=RuntimeError("boom")):
        assert executor.execute()["m"] == {"__error__": "Rule 1: in1 has no numeric value"}


@pytest.mark.parametrize(
    ("kind", "handle"),
    [("timer_cron", "trigger"), ("timer_delay", "trigger"), ("timer_pulse", "out"), ("countdown", "finished"), ("edge_detect", "rising")],
)
def test_other_idle_triggers_send_off(kind, handle):
    executor = make_executor([node("p", kind), rules("in1 + 1")], [edge("p", "m", handle, "in1")])
    assert executor.execute()["m"] == {"result": 1}


@pytest.mark.parametrize("handle", ["notify", "acked", "text"])
def test_an_idle_alarm_report_has_no_value(handle):
    executor = make_executor([node("aa", "alarm_ack"), rules("in1 + 1")], [edge("aa", "m", handle, "in1")])
    assert executor.execute()["m"] == {"__error__": "Rule 1: in1 has no numeric value"}


@pytest.mark.asyncio
async def test_a_report_writes_only_when_it_is_sent():
    written = await run_events(
        [read("a"), node("aa", "alarm_ack"), rules("in1 * 7")],
        [edge("a", "aa", "value", "alarm"), edge("aa", "m", "notify", "in1"), edge("m", "w", "result", "value")],
        [("a", False), ("a", True), ("a", True)],
    )
    assert written == [None, 7, None]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("config", "handle", "expression", "expected"),
    [
        ({"on_falling": "off"}, "falling", "max(in1, in3) + in2", 50),  # falling is never reported
        ({"on_falling": "trigger"}, "falling", "max(in1, in3) + in2", None),
    ],
)
async def test_an_edge_that_is_switched_off_is_not_probed(config, handle, expression, expected):
    written = await run_events(
        [read("a"), read("b"), node("p", "edge_detect", config), rules(expression, input_count=3)],
        [
            edge("a", "p", "value"),
            edge("p", "m", "rising", "in1"),
            edge("p", "m", handle, "in2"),
            edge("b", "m", "value", "in3"),
            edge("m", "w", "result", "value"),
        ],
        [("b", 50)],
    )
    assert written == [expected]


@pytest.mark.asyncio
async def test_an_absent_value_uses_the_fallback_of_the_block_in_between():
    """Between edges the comparison uses its configured operand, so it is true in every state."""
    written = await run_events(
        [
            read("b"),
            read("a"),
            node("p", "edge_detect", {"value_rising": "3", "value_falling": "4", "data_type": "number"}),
            node("c", "compare", {"operator": ">", "operand": 5}),
            rules("max(in1, in2 * 50)"),
        ],
        [
            edge("a", "p", "value"),
            edge("b", "c", "value", "in1"),
            edge("p", "c", "out", "in2"),
            edge("p", "m", "rising", "in1"),
            edge("c", "m", "out", "in2"),
            edge("m", "w", "result", "value"),
        ],
        [("b", 10)],
    )
    assert written == [50]


@pytest.mark.parametrize("wired", [True, False])
def test_an_idle_surplus_trigger_is_off_in_the_alarm_check_as_well(wired):
    nodes = [
        node("p", "edge_detect"),
        node("inv", "not"),
        read("b"),
        node("h", "hems_surplus", {"consumers": [{"id": "t", "mode": "trigger"}]}),
        rules("in1 > 0 or in2 > 0 or in3 > 0" if wired else "in1 > 0 or in2 > 0", input_count=3),
        node("aa", "alarm_ack"),
    ]
    edges = [
        edge("p", "inv", "rising", "in1"),
        edge("inv", "m", "out", "in1"),
        edge("b", "m", "value", "in2"),
        edge("h", "m", "c_t", "in3"),
        edge("m", "aa", "result", "alarm"),
    ]
    outputs = {"p": {"rising": True}, "inv": {"out": False}, "b": {"value": 1}, "h": {"status": "ok"}, "m": {"result": True}}
    assert make_executor(nodes, edges)._alarm_pulse_input("aa", outputs)[1] is False


OBS_ID = str(uuid.uuid4())


def obs_value(value):
    """Current value of the object behind ``###OBS1###``."""
    return patch("obs.logic.manager.LogicManager._datapoint_value_lookup", lambda _self, _id: value)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["prices.today", "prices.###OBS1###"])
async def test_a_block_no_pulse_reaches_keeps_its_value_and_is_not_evaluated_again(path):
    variables = [{"slot": 1, "datapoint_id": OBS_ID}]
    nodes = [
        read("a"),
        read("b"),
        *(node(f"p{i}", "edge_detect") for i in (1, 2, 3)),
        node("j", "json_extractor", {"json_path": path, "variables": variables}),
        rules("max(in1, in2, in3, in4)", input_count=4),
    ]
    edges = [
        *(edge("a", f"p{i}", "value") for i in (1, 2, 3)),
        *(edge(f"p{i}", "m", "rising", f"in{i}") for i in (1, 2, 3)),
        edge("b", "j", "value", "data"),
        edge("j", "m", "value", "in4"),
        edge("m", "w", "result", "value"),
    ]
    evaluated = []
    original = GraphExecutor._eval_node

    def counting(self, block, inputs):
        evaluated.append(block.type)
        return original(self, block, inputs)

    with obs_value("today"), patch.object(GraphExecutor, "_eval_node", counting):
        written = await run_events(nodes, edges, [("b", '{"prices": {"today": 50}}')])
    assert written == [50]
    assert evaluated.count("json_extractor") == 1
    assert evaluated.count("math_rules") > 8  # the pulse combinations were probed


@pytest.mark.asyncio
@pytest.mark.parametrize(("value", "expected"), [("5", 50), ("", None)])
async def test_placeholders_of_a_block_a_pulse_reaches_are_resolved(value, expected):
    """The pulse arrives as the text "true<value>", which is replaced by 4<value>."""
    nodes = [
        read("a"),
        read("b"),
        node("p", "edge_detect"),
        node(
            "r",
            "string_replace",
            {
                "rules": [{"mode": "regex", "search": "^.*$", "replace": "4###OBS1###"}],
                "variables": [{"slot": 1, "datapoint_id": OBS_ID}],
            },
        ),
        rules("max(in1, in2)"),
    ]
    edges = [
        edge("a", "p", "value"),
        edge("p", "r", "rising", "text"),
        edge("r", "m", "result", "in1"),
        edge("b", "m", "value", "in2"),
        edge("m", "w", "result", "value"),
    ]
    with obs_value(value or None):
        assert await run_events(nodes, edges, [("b", 50)]) == [expected]


@pytest.mark.parametrize(("expression", "cyclic"), [("in1 * 2", False), ("in1 * in2", True)])
def test_a_loop_into_an_unused_input_is_no_cycle(expression, cyclic):
    nodes = [node("a", "const_value", {"value": "10"}), rules(expression), node("f", "math_formula", {"formula": "a + 1"})]
    edges = [edge("a", "m", "value", "in1"), edge("m", "f", "result", "in1"), edge("f", "m", "result", "in2")]
    outputs = make_executor(nodes, edges).execute()
    assert [warning["node_id"] for warning in topology_warnings(_flow(nodes, edges))] == (["m", "f"] if cyclic else [])
    if cyclic:
        assert outputs["m"]["__diagnostic__"] == "graph_cycle"
    else:
        assert (outputs["m"], outputs["f"]) == ({"result": 20}, {"result": 21})


@pytest.mark.asyncio
@pytest.mark.parametrize("filtered", [True, False])
async def test_a_missing_result_behind_another_block_is_held_back_only_by_a_change_filter(filtered):
    """Like behind any other block: a Limiter takes the missing value as 0. The help says so."""
    written = await run_events(
        [read("a"), rules("100 / in1"), node("n", "clamp", {"min": 0, "max": 100}), node("cf", "change_filter")],
        [
            edge("a", "m", "value", "in1"),
            edge("m", "n", "result", "value"),
            *([edge("n", "cf", "result"), edge("cf", "w", "out", "value")] if filtered else [edge("n", "w", "result", "value")]),
        ],
        [("a", 0), ("a", 4)],
    )
    assert written == [None if filtered else 0, 25]


@pytest.mark.parametrize(
    ("expressions", "fired"),
    [
        (["in1 > 50 or (in2 > 0 and in3 > 0)"], False),  # in3 stops the impulse, like a closed AND
        (["in1 > 50 or (in2 > 0 and in3 == 0)"], True),
        (["in1 > 50 or in2 > 0"], True),
        (["max(in1, in2)"], True),
        (["max(in1, in2 * in3)"], False),
        (["in1 > 50 or not in2"], False),
        (["in1 if in1 > 50 else in2"], False),  # the other branch
        (["in1 if in3 > 0 else in2"], True),
        (["(1 if in2 else 2) * in1"], True),
        (["in1 > 50 or 1 / in3 * in2 > 0"], False),  # not reached
        (["in2 * in3", "in1 > 50 or x > 0"], False),
        (["in2 * 2", "in1 > 50 or x > 0"], True),
        (["in2 * 2", "in1 > 50"], False),
        (["1 / in2", "in1 > 50 or x > 0"], True),  # no result at rest: the impulse makes it true
        (["in1 > 50"], False),
    ],
)
def test_an_impulse_gets_through_the_rules_only_if_no_part_stops_it(expressions, fired):
    nodes = [read("a"), node("p", "edge_detect"), read("c"), rules(*expressions, input_count=3), node("aa", "alarm_ack")]
    edges = [
        edge("a", "m", "value", "in1"),
        edge("p", "m", "rising", "in2"),
        edge("c", "m", "value", "in3"),
        edge("m", "aa", "result", "alarm"),
    ]
    outputs = {"a": {"value": 80}, "p": {"rising": True}, "c": {"value": 0}, "m": {"result": True}}
    assert make_executor(nodes, edges)._alarm_pulse_input("aa", outputs)[1] is fired


@pytest.mark.parametrize("inverted", [False, True])
@pytest.mark.parametrize(
    ("expressions", "fired", "fired_inverted"),
    [
        (["in1 > 50 or not in2"], False, True),
        (["in1 > 50 or not (not in2)"], True, False),
        (["not in2", "in1 > 50 or not x"], True, False),
        (["not in2", "in1 > 50 or x"], False, True),
        (["in2 + 1", "in1 > 50 or x > 5"], False, False),  # the change decides nothing
        (["in1 > 50 or (not in2 and in3 > 0)"], False, False),
        (["in1 + in2", "x > 50"], True, False),  # true beside a level, as with an OR
        (["in2", "in1", "x > 50"], False, False),  # the rule in between drops it
    ],
)
def test_an_impulse_may_arrive_as_a_falling_value(expressions, fired, fired_inverted, inverted):
    nodes = [read("a"), node("p", "edge_detect"), node("n", "not"), read("c"), rules(*expressions, input_count=3), node("aa", "alarm_ack")]
    edges = [
        edge("a", "m", "value", "in1"),
        edge("p", "n", "rising", "in1"),
        edge("n", "m", "out", "in2") if inverted else edge("p", "m", "rising", "in2"),
        edge("c", "m", "value", "in3"),
        edge("m", "aa", "result", "alarm"),
    ]
    outputs = {"a": {"value": 80}, "p": {"rising": True}, "n": {"out": False}, "c": {"value": 0}, "m": {"result": True}}
    assert make_executor(nodes, edges)._alarm_pulse_input("aa", outputs)[1] is (fired_inverted if inverted else fired)


@pytest.mark.parametrize("entry", ["x * 10", None, 5, ["x"]])
def test_an_entry_that_is_no_rule_fails_the_block_instead_of_being_skipped(entry):
    block = node("m", "math_rules", {"rules": [{"expression": "in1 + 1"}, entry, {"expression": "x + 1"}]})
    result = make_executor([node("a", "const_value", {"value": "4"}), block], [edge("a", "m", "value", "in1")]).execute()["m"]
    assert "result" not in result
    assert result["__error__"].startswith("Rule 2: ")


@pytest.mark.asyncio
@pytest.mark.parametrize(("blocks", "expected"), [(5, 50), (6, None)])
async def test_both_edges_of_several_edge_blocks_are_probed(blocks, expected):
    """Three states per block: 3**5 = 243 combinations are probed, 3**6 are not."""
    numbers = range(1, blocks + 1)
    written = await run_events(
        [
            read("a"),
            read("b"),
            *(node(f"p{i}", "edge_detect") for i in numbers),
            rules(f"max(in20, {', '.join(f'in{i}' for i in range(1, 2 * blocks + 1))})", input_count=20),
        ],
        [
            *(edge("a", f"p{i}", "value") for i in numbers),
            *(edge(f"p{i}", "m", "rising", f"in{2 * i - 1}") for i in numbers),
            *(edge(f"p{i}", "m", "falling", f"in{2 * i}") for i in numbers),
            edge("b", "m", "value", "in20"),
            edge("m", "w", "result", "value"),
        ],
        [("b", 50)],
    )
    assert written == [expected]


@pytest.mark.parametrize("compared", [True, False])
@pytest.mark.parametrize(("divisor", "active"), [(0, True), ("text", True), (50, False)])
def test_a_failed_calculation_does_not_end_an_alarm(compared, divisor, active):
    """Only a calculated false is an all-clear; 100 / 50 is one."""
    nodes = [
        read("a"),
        read("b"),
        rules("in1 / in2" if compared else "in1 / in2 > 5"),
        node("c", "compare", {"operator": ">", "operand": 5}),
        node("aa", "alarm_ack", {"clear_mode": "auto"}),
    ]
    edges = [
        edge("a", "m", "value", "in1"),
        edge("b", "m", "value", "in2"),
        *([edge("m", "c", "result", "in1"), edge("c", "aa", "out", "alarm")] if compared else [edge("m", "aa", "result", "alarm")]),
    ]
    executor = make_executor(nodes, edges)
    assert executor.execute({"a": {"value": 100}, "b": {"value": 1}})["aa"]["active"] is True
    assert executor.execute({"a": {"value": 100}, "b": {"value": divisor}})["aa"]["active"] is active


@pytest.mark.parametrize("port", ["alarm", "ack"])
@pytest.mark.parametrize(
    ("blocks", "edges", "source", "unknown"),
    [
        ([], [], ("m", "result"), True),
        ([], [], ("gone", "out"), False),
        ([], [], None, False),
        ([node("x", "memory")], [("m", "result", "x", "in")], ("x", "out"), False),  # a value of an earlier run
        ([node("x", "compare", {"operator": ">", "operand": 5})], [("m", "result", "x", "in1")], ("x", "out"), True),
        ([node("x", "not")], [("m", "result", "x", "in1")], ("x", "out"), True),
        ([node("x", "or")], [("m", "result", "x", "in1"), ("on", "value", "x", "in2")], ("x", "out"), False),
        ([node("x", "or")], [("m", "result", "x", "in1"), ("off", "value", "x", "in2")], ("x", "out"), True),
        ([node("x", "and")], [("m", "result", "x", "in1"), ("off", "value", "x", "in2")], ("x", "out"), False),
        ([node("x", "and")], [("m", "result", "x", "in1"), ("on", "value", "x", "in2")], ("x", "out"), True),
        ([node("x", "or")], [("on", "value", "x", "in1"), ("off", "value", "x", "in2")], ("x", "out"), False),
        ([node("x", "or")], [("m", "result", "x", "in1"), ("x", "out", "x", "in2")], ("x", "out"), True),  # a loop
        ([node("x", "gate")], [("m", "result", "x", "in"), ("on", "value", "x", "enable")], ("x", "out"), True),
        ([node("x", "gate")], [("m", "result", "x", "in"), ("off", "value", "x", "enable")], ("x", "out"), False),
        ([node("x", "gate")], [("on", "value", "x", "in"), ("m", "result", "x", "enable")], ("x", "out"), True),
        ([node("x", "merge")], [("m", "result", "x", "in1"), ("on", "value", "x", "in2")], ("x", "out"), False),
        # The Merge switches to the NOT, or stays with the other input.
        (
            [node("n", "not"), node("x", "merge")],
            [("m", "result", "n", "in1"), ("n", "out", "x", "in2"), ("on", "value", "x", "in1")],
            ("x", "out"),
            True,
        ),
        (
            [node("n", "not"), node("x", "merge")],
            [("m", "result", "n", "in1"), ("n", "out", "x", "in1"), ("on", "value", "x", "in2")],
            ("x", "out"),
            False,
        ),
        ([node("x", "hysteresis", {"threshold_on": 5, "threshold_off": 3})], [("m", "result", "x", "value")], ("x", "out"), True),
        ([node("x", "math_formula", {"formula": "a + 1"})], [("m", "result", "x", "in1")], ("x", "result"), True),
        # Blocks whose output comes from a state of their own.
        ([node("x", "countdown", {"seconds": 60})], [("m", "result", "x", "start")], ("x", "finished"), False),
        ([node("x", "alarm_ack")], [("m", "result", "x", "alarm")], ("x", "notify"), False),
        # An idle surplus trigger is off.
        (
            [
                node("n", "not"),
                node("h", "hems_surplus", {"consumers": [{"id": "t", "mode": "trigger"}]}),
                node("x", "math_rules", {"input_count": 3, "rules": [{"expression": "in1 or in2 or in3"}]}),
            ],
            [("m", "result", "n", "in1"), ("n", "out", "x", "in1"), ("h", "c_t", "x", "in2"), ("on", "value", "x", "in3")],
            ("x", "result"),
            False,
        ),
        (
            [node("x", "or", {"input_count": 8})],
            [*(("m", "result", "x", f"in{i}") for i in range(1, 8)), ("off", "value", "x", "in8")],
            ("x", "out"),
            True,
        ),
        # Another rules block: a yes/no input is tried, a number is not.
        (
            [node("n", "not"), node("x", "math_rules", {"rules": [{"expression": "in1 or in2"}]})],
            [("m", "result", "n", "in1"), ("n", "out", "x", "in1"), ("on", "value", "x", "in2")],
            ("x", "result"),
            False,
        ),
        (
            [node("n", "not"), node("x", "math_rules", {"rules": [{"expression": "1 / in1"}]})],
            [("m", "result", "n", "in1"), ("n", "out", "x", "in1")],
            ("x", "result"),
            True,
        ),
        (
            [node("n", "clamp", {"min": 0, "max": 9}), node("x", "math_rules", {"rules": [{"expression": "in1 * 0 + 1"}]})],
            [("m", "result", "n", "value"), ("n", "result", "x", "in1")],
            ("x", "result"),
            True,
        ),
    ],
)
def test_an_alarm_input_is_unknown_only_where_the_missing_result_decides(blocks, edges, source, unknown, port):
    nodes = [node("on", "const_value", {"value": "true", "data_type": "bool"}), node("off", "const_value", {"value": "false", "data_type": "bool"})]
    nodes += [rules("1 / in1"), *blocks, node("aa", "alarm_ack")]
    wires = [edge("off", "m", "value", "in1"), *(edge(src, target, out, into) for src, out, target, into in edges)]
    if source:
        wires.append(edge(source[0], "aa", source[1], port))
    executor = make_executor(nodes, wires)
    outputs = executor.execute()
    assert "result" not in outputs["m"]
    if ("x", "out", "x", "in2") in edges:
        outputs["x"] = {"out": False}  # a loop is not evaluated
    assert executor._alarm_input_is_unknown("aa", port, outputs) is unknown
    assert executor._alarm_input_is_unknown("aa", port, {**outputs, "m": {"result": 1}}) is False


def rules_through(kind, port, expression="in1 / in2 > 5", **config):
    nodes = [read("a"), read("b"), read("s"), rules(expression), node("x", kind), node("aa", "alarm_ack", {"clear_mode": "auto", **config})]
    edges = [edge("a", "m", "value", "in1"), edge("b", "m", "value", "in2"), edge("m", "x", "result", "in1"), edge("x", "aa", "out", port)]
    return nodes, edges


def values(**given):
    return {source: {"value": value} for source, value in given.items()}


def test_a_missing_result_behind_a_not_raises_no_alarm():
    executor = make_executor(*rules_through("not", "alarm"))
    assert executor.execute(values(a=100, b=0))["aa"]["active"] is False
    assert executor.execute(values(a=100, b=50))["aa"]["active"] is True


def test_a_missing_result_does_not_prepare_an_acknowledgement():
    nodes, edges = rules_through("or", "ack", "in1 / in2 > 0")
    executor = make_executor(nodes, [*edges, edge("s", "aa", "value", "alarm")])
    assert executor.execute(values(a=1, b=1, s=True))["aa"]["unacked"] is True
    assert executor.execute(values(a=1, b=0, s=True))["aa"]["unacked"] is True
    assert executor.execute(values(a=1, b=1, s=True))["aa"]["unacked"] is True
    executor.execute(values(a=0, b=1, s=True))  # released
    assert executor.execute(values(a=1, b=1, s=True))["aa"]["unacked"] is False


def test_a_sensor_that_is_clear_ends_the_alarm_beside_a_missing_result():
    nodes, edges = rules_through("and", "alarm")
    executor = make_executor(nodes, [*edges, edge("s", "x", "value", "in2")])
    assert executor.execute(values(a=100, b=1, s=True))["aa"]["active"] is True
    assert executor.execute(values(a=100, b=0, s=True))["aa"]["active"] is True
    assert executor.execute(values(a=100, b=0, s=False))["aa"]["active"] is False


def test_a_true_beside_a_failed_calculation_still_raises_an_alarm():
    nodes = [read("a"), read("b"), rules("in1 / 0"), node("or", "or"), node("aa", "alarm_ack", {"clear_mode": "auto"})]
    edges = [edge("a", "m", "value", "in1"), edge("m", "or", "result", "in1"), edge("b", "or", "value", "in2"), edge("or", "aa", "out", "alarm")]
    assert make_executor(nodes, edges).execute({"a": {"value": 1}, "b": {"value": True}})["aa"]["active"] is True


@pytest.mark.parametrize(
    ("overrides", "active"),
    [({}, False), ({"aa": {"alarm": True}}, True), ({"x": {"in1": False}}, True), ({"x": {"in1": True}}, False)],
)
def test_a_value_set_by_hand_counts_beside_a_missing_result(overrides, active):
    executor = make_executor(*rules_through("not", "alarm"))
    assert executor.execute(values(a=1, b=0) | overrides)["aa"]["active"] is active


@pytest.mark.asyncio
async def test_a_debug_value_raises_the_alarm_in_a_sheet_run():
    manager = _make_manager()
    nodes, edges = rules_through("not", "alarm")
    flow = _flow(nodes, edges)
    manager._graphs["g"] = ("test", True, flow)
    manager._node_state["g"] = {}
    with patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")):
        out = await manager._execute_graph("g", "test", flow, {"a": {"value": 1, "changed": True}}, debug_overrides={"aa": {"alarm": True}})
    assert out["aa"]["active"] is True

"""Definition and execution of the ``math_rules`` block (issue #1658)."""

from __future__ import annotations

import json

import pytest

from obs.logic.nodes.math.math_rules import NODE_TYPE
from obs.logic.registry import get_node_type
from tests.unit.conftest import edge, make_executor, node


def run(rules, inputs, count=None, **data):
    """Execute one block and return its outputs."""
    if rules is not None:
        data["rules"] = rules if isinstance(rules, str) else [{"expression": r} for r in rules]
    if count is not None:
        data["input_count"] = count
    return make_executor([node("m", "math_rules", data)]).execute({"m": inputs})["m"]


def numbered(*values):
    return {f"in{i}": value for i, value in enumerate(values, start=1)}


def test_definition():
    assert NODE_TYPE.category == "math"
    assert NODE_TYPE.inputs == []  # generated from input_count
    assert [p.id for p in NODE_TYPE.outputs] == ["result"]
    count = NODE_TYPE.config_schema["input_count"]
    assert (count["default"], count["min"], count["max"]) == (2, 2, 20)
    registered = get_node_type("math_rules")
    assert registered is not None
    assert registered.has_external_side_effect is False


def test_schema_default_equals_the_fallback_of_an_unset_rule_list():
    default = NODE_TYPE.config_schema["rules"]["default"]
    assert run(json.dumps(default), numbered(4, 6)) == run(None, numbered(4, 6)) == {"result": 10}


def test_sums_ten_inputs_with_one_rule():
    expression = " + ".join(f"in{i}" for i in range(1, 11))
    assert run([expression], numbered(*range(1, 11)), count=10) == {"result": 55}


def test_rules_run_in_list_order():
    values = numbered(4, 6, 3)
    assert run(["in1 + in2", "x * in3", "x + 2"], values, count=3) == {"result": 32}
    assert run(["in1 + in2", "x + 2", "x * in3"], values, count=3) == {"result": 36}


@pytest.mark.parametrize("count", [2, 20])
def test_last_input_is_available(count):
    assert run([f"in{count} * 2"], {f"in{count}": 7}, count=count) == {"result": 14}


@pytest.mark.parametrize(("count", "last"), [(1, 2), (99, 20), ("nonsense", 2), (None, 2)])
def test_input_count_is_limited(count, last):
    assert run([f"in{last}"], {f"in{last}": 5}, input_count=count) == {"result": 5}
    assert "__error__" in run([f"in{last + 1}"], {f"in{last + 1}": 5}, input_count=count)


@pytest.mark.parametrize(
    ("rules", "message"),
    [
        (["in11"], "Rule 1: not available: in11"),
        (["in1", "x + in11"], "Rule 2: not available: in11"),
        (["1 or in11"], "Rule 1: not available: in11"),
        (["in0"], "Rule 1: not available: in0"),
        (["x + in1"], "Rule 1: not available: x"),
        (["in1", "x +"], "Rule 2: Formula error"),
        ([""], "Rule 1: Formula error"),
        (["in1", "foo + 1"], "Rule 2: Formula error: name 'foo' is not defined"),
        (["in1", "x / 0"], "Rule 2: Formula error: "),
        (["in1", "inf", "min(x, 5)"], "Rule 2: the result is not a finite number"),
        (["[in1]"], "Rule 1: the result is not a finite number"),
        (["(0 - in1) ** 0.5"], "Rule 1: the result is not a finite number"),  # complex
        (["10 ** 400"], "Rule 1: "),  # beyond float range
    ],
)
def test_invalid_rule_fails_the_block_without_a_result(rules, message):
    out = run(rules, {**numbered(*[2.0] * 10), "in11": 1}, count=10)
    assert "result" not in out
    assert out["__error__"].startswith(message)


@pytest.mark.parametrize("rules", ["[]", "not json", "[1]"])
def test_empty_or_unreadable_rule_list_is_an_error(rules):
    assert run(rules, numbered(1, 2)) == {"__error__": "No calculation rule configured"}


@pytest.mark.parametrize("value", [None, "abc", float("nan"), float("inf")])
def test_referenced_input_without_number_gives_no_result(value):
    assert run(["in1", "x + in2"], {"in1": 1, "in2": value}) == {"__error__": "Rule 2: in2 has no numeric value"}


def test_unwired_referenced_input_gives_no_result_but_unused_one_may_stay_empty():
    assert run(["in1 + in2"], {"in1": 1}) == {"__error__": "Rule 1: in2 has no numeric value"}
    assert run(["in1 + 1"], {"in1": "1.5"}) == {"result": 2.5}


def test_nothing_is_carried_over_from_an_earlier_run():
    executor = make_executor([node("m", "math_rules", {"rules": [{"expression": "in1"}, {"expression": "x + 1"}]})])
    assert executor.execute({"m": {"in1": 1}})["m"] == {"result": 2}
    assert "result" not in executor.execute({"m": {}})["m"]
    assert executor.execute({"m": {"in1": 5}})["m"] == {"result": 6}


@pytest.mark.parametrize(("divisor", "written"), [("2", 5), ("0", None)])
def test_a_failed_rule_writes_nothing(divisor, written):
    nodes = [
        node("a", "const_value", {"value": "10"}),
        node("b", "const_value", {"value": divisor}),
        node("m", "math_rules", {"rules": [{"expression": "in1"}, {"expression": "x / in2"}]}),
        node("w", "datapoint_write"),
    ]
    edges = [edge("a", "m", "value", "in1"), edge("b", "m", "value", "in2"), edge("m", "w", "result", "value")]
    assert make_executor(nodes, edges).execute()["w"]["_write_value"] == written

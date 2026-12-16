"""A whole-number Logic value reaches an INTEGER object as int (#1551).

A numeric Festwert of ``42`` is evaluated as ``42.0``. Published unchanged to an
INTEGER object, the WriteRouter refused it as a type mismatch, so the value never
reached the object's bindings. A fractional value stays refused, as in the REST
API; the transformation ``round(x)`` makes it an int explicitly.
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from obs.core.write_router import WriteRouter
from obs.logic.executor import NotWholeFloat, _const_number
from obs.logic.manager import LogicManager
from obs.logic.models import FlowData
from obs.models.types import DataTypeRegistry

_SEED_TS = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _manager(data_types: dict[uuid.UUID, str], values: dict[uuid.UUID, object] | None = None) -> LogicManager:
    db = MagicMock()
    db.execute_and_commit = AsyncMock()
    event_bus = MagicMock()
    event_bus.publish = AsyncMock()
    registry = MagicMock()
    registry.get = MagicMock(side_effect=lambda dp_id: SimpleNamespace(data_type=data_types[dp_id], name="target") if dp_id in data_types else None)
    value_map = values or {}
    registry.get_value = MagicMock(side_effect=lambda dp_id: SimpleNamespace(value=value_map[dp_id], ts=_SEED_TS) if dp_id in value_map else None)
    return LogicManager(db, event_bus, registry)


def _const_write_flow(dst: uuid.UUID, const: str, write_data: dict | None = None) -> FlowData:
    return FlowData.model_validate(
        {
            "nodes": [
                {"id": "c", "type": "const_value", "position": {"x": 0, "y": 0}, "data": {"value": const, "data_type": "number"}},
                {"id": "w", "type": "datapoint_write", "position": {"x": 1, "y": 0}, "data": {"datapoint_id": str(dst), **(write_data or {})}},
            ],
            "edges": [{"id": "e", "source": "c", "target": "w", "sourceHandle": "value", "targetHandle": "value"}],
        }
    )


async def _run_const(data_type: str, const: str, write_data: dict | None = None):
    dst = uuid.uuid4()
    mgr = _manager({dst: data_type})
    mgr._graphs = {"g": ("const-write", True, _const_write_flow(dst, const, write_data))}

    await mgr.execute_graph("g")

    mgr._event_bus.publish.assert_awaited_once()
    return mgr._event_bus.publish.await_args.args[0]


async def _route(event, data_type: str) -> tuple[AsyncMock, SimpleNamespace]:
    """Pass *event* through the WriteRouter type gate; return the binding writer and registry."""
    router_registry = SimpleNamespace(
        get=lambda _dp_id: SimpleNamespace(data_type=data_type, name="target"),
        report_type_mismatch=AsyncMock(),
        clear_diagnostic=AsyncMock(),
    )
    router = WriteRouter(db=None, registry=router_registry)
    router._write_to_dest_bindings = AsyncMock()
    await router.handle_value_event(event)
    return router._write_to_dest_bindings, router_registry


@pytest.mark.asyncio
async def test_whole_number_constant_reaches_integer_bindings_as_int():
    event = await _run_const("INTEGER", "42")

    assert event.value == 42
    assert type(event.value) is int

    write_bindings, router_registry = await _route(event, "INTEGER")
    router_registry.report_type_mismatch.assert_not_awaited()
    write_bindings.assert_awaited_once()
    assert write_bindings.await_args.args[1] == 42
    assert type(write_bindings.await_args.args[1]) is int


@pytest.mark.asyncio
async def test_fractional_value_does_not_reach_integer_bindings():
    event = await _run_const("INTEGER", "42.7")

    assert event.value == 42.7

    write_bindings, router_registry = await _route(event, "INTEGER")
    write_bindings.assert_not_awaited()
    router_registry.report_type_mismatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_round_transformation_writes_the_rounded_int():
    event = await _run_const("INTEGER", "42.7", {"value_formula": "round(x)"})

    assert event.value == 43
    assert type(event.value) is int

    write_bindings, _ = await _route(event, "INTEGER")
    assert write_bindings.await_args.args[1] == 43


@pytest.mark.asyncio
@pytest.mark.parametrize("const, expected", [("42.7", 42.7), ("42", 42.0)])
async def test_float_target_keeps_float_values(const, expected):
    event = await _run_const("FLOAT", const)

    assert event.value == expected
    assert type(event.value) is float


@pytest.mark.asyncio
async def test_float_to_string_object_is_unchanged():
    event = await _run_const("STRING", "42")

    assert event.value == 42.0
    assert type(event.value) is float


@pytest.mark.asyncio
async def test_initialization_writes_whole_number_as_int():
    src, dst = uuid.uuid4(), uuid.uuid4()
    mgr = _manager({src: "FLOAT", dst: "INTEGER"}, values={src: 42.0})
    flow = FlowData.model_validate(
        {
            "nodes": [
                {"id": "r", "type": "datapoint_read", "position": {"x": 0, "y": 0}, "data": {"datapoint_id": str(src)}},
                {"id": "w", "type": "datapoint_write", "position": {"x": 1, "y": 0}, "data": {"datapoint_id": str(dst)}},
            ],
            "edges": [{"id": "e", "source": "r", "target": "w", "sourceHandle": "value", "targetHandle": "value"}],
        }
    )
    mgr._graphs = {"g": ("init-write", True, flow)}

    await mgr.initialize_graph("g")

    mgr._event_bus.publish.assert_awaited_once()
    event = mgr._event_bus.publish.await_args.args[0]
    assert event.initialization is True
    assert event.value == 42
    assert type(event.value) is int


def test_non_float_value_to_integer_object_is_unchanged():
    dst = uuid.uuid4()
    mgr = _manager({dst: "INTEGER"})
    rows = [1, 2]

    assert mgr._value_for_target(str(dst), rows) is rows


def _init_chain_flow(src: uuid.UUID, intermediate: uuid.UUID, dst: uuid.UUID) -> FlowData:
    """Read src → Write intermediate; Read intermediate → String Concat → Write dst."""
    nodes = [
        ("source", "datapoint_read", {"datapoint_id": str(src)}),
        ("write_int", "datapoint_write", {"datapoint_id": str(intermediate)}),
        ("read_int", "datapoint_read", {"datapoint_id": str(intermediate)}),
        ("text", "string_concat", {}),
        ("output", "datapoint_write", {"datapoint_id": str(dst)}),
    ]
    edges = [
        ("source", "value", "write_int", "value"),
        ("read_int", "value", "text", "in_1"),
        ("text", "result", "output", "value"),
    ]
    return FlowData.model_validate(
        {
            "nodes": [{"id": node, "type": kind, "position": {"x": 0, "y": 0}, "data": data} for node, kind, data in nodes],
            "edges": [
                {"id": str(i), "source": start, "sourceHandle": out, "target": end, "targetHandle": inp}
                for i, (start, out, end, inp) in enumerate(edges)
            ],
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("src_value", "stored_intermediate"),
    [(42.0, 7), (42, 42.0)],
    ids=["float-source", "stale-float-seed"],
)
async def test_initialization_reads_the_converted_integer_in_the_same_graph(src_value, stored_intermediate):
    """Review on PR #1553: a Read Object of the written object sees the int, not the float."""
    src, intermediate, dst = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    mgr = _manager(
        {src: "FLOAT", intermediate: "INTEGER", dst: "STRING"},
        values={src: src_value, intermediate: stored_intermediate},
    )
    mgr._graphs = {"g": ("init-chain", True, _init_chain_flow(src, intermediate, dst))}

    await mgr.initialize_graph("g")

    written = {call.args[0].datapoint_id: call.args[0].value for call in mgr._event_bus.publish.await_args_list}
    assert type(written[intermediate]) is int
    assert written[intermediate] == 42
    assert written[dst] == "42"


@pytest.mark.asyncio
@pytest.mark.parametrize("const", ["9007199254740993", "-9007199254740993", "9007199254740992"])
async def test_large_decimal_constant_does_not_write_the_wrong_integer(const):
    """Review on PR #1553: beyond 2**53 a float may already be another integer."""
    event = await _run_const("INTEGER", const)

    assert type(event.value) is float
    write_bindings, router_registry = await _route(event, "INTEGER")
    write_bindings.assert_not_awaited()
    router_registry.report_type_mismatch.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("const, expected", [("9007199254740991", 2**53 - 1), ("-9007199254740991", -(2**53 - 1))])
async def test_largest_safe_integer_is_still_written_exactly(const, expected):
    event = await _run_const("INTEGER", const)

    assert type(event.value) is int
    assert event.value == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("src_type", "src_value", "mid_type", "mid_value", "expected"),
    [
        ("FLOAT", float(2**53), "INTEGER", 2**53, "9007199254740992"),
        ("INTEGER", 1, "BOOLEAN", True, "True"),
    ],
    ids=["unsafe-float-to-integer", "int-to-boolean"],
)
async def test_rejected_value_does_not_override_valid_initial_seed(src_type, src_value, mid_type, mid_value, expected):
    """Review on PR #1553: a write the WriteRouter refuses must not seed downstream reads."""
    src, intermediate, dst = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    mgr = _manager({src: src_type, intermediate: mid_type, dst: "STRING"}, values={src: src_value, intermediate: mid_value})
    mgr._graphs = {"g": ("init-chain", True, _init_chain_flow(src, intermediate, dst))}

    await mgr.initialize_graph("g")

    written = {call.args[0].datapoint_id: call.args[0] for call in mgr._event_bus.publish.await_args_list}
    mid_writer, mid_registry = await _route(written[intermediate], mid_type)
    mid_writer.assert_not_awaited()
    mid_registry.report_type_mismatch.assert_awaited_once()
    dst_writer, _ = await _route(written[dst], "STRING")
    dst_writer.assert_awaited_once()
    assert dst_writer.await_args.args[1] == expected


@pytest.mark.parametrize("dp_id", ["not-a-uuid", None, str(uuid.uuid4())], ids=["malformed", "missing", "unknown"])
def test_target_accepts_nothing_for_an_unresolvable_object(dp_id):
    mgr = _manager({})

    assert mgr._target_accepts(dp_id, 1) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("literal", ["9007199254740990.5", "1.00000000000000001", " -1.00000000000000001 "])
async def test_fraction_lost_before_safe_integer_check_is_not_written(literal):
    """Review on PR #1553: the Festwert's own fraction decides, not its float rounding."""
    event = await _run_const("INTEGER", literal)

    assert type(event.value) is float
    writer, router_registry = await _route(event, "INTEGER")
    writer.assert_not_awaited()
    router_registry.report_type_mismatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_rounded_fraction_marker_does_not_leave_the_graph():
    event = await _run_const("FLOAT", "1.00000000000000001")

    assert event.value == 1.0
    assert type(event.value) is float


@pytest.mark.parametrize(
    ("raw", "expected", "marked"),
    [
        ("1.00000000000000001", 1.0, True),
        ("42", 42.0, False),
        ("42.0", 42.0, False),
        ("42.5", 42.5, False),
        (7, 7.0, False),
        ("abc", 0.0, True),
        ("", 0.0, True),
        ("42,7", 0.0, True),
        (None, 0.0, True),
        ("sNaN", 0.0, True),
        ("inf", math.inf, False),
    ],
)
def test_const_number_marks_only_a_value_that_is_no_whole_number(raw, expected, marked):
    value = _const_number(raw)

    assert value == expected
    assert isinstance(value, NotWholeFloat) is marked


@pytest.mark.parametrize(
    ("data_type", "value", "accepted"),
    [
        ("UNKNOWN", object(), True),
        ("INTEGER", 1, True),
        ("INTEGER", 1.0, False),
        ("FLOAT", 1, True),
        ("FLOAT", True, False),
        ("FLOAT", "1", False),
        ("BOOLEAN", 1, False),
        ("STRING", "x", True),
    ],
)
def test_data_type_accepts_what_the_write_router_propagates(data_type, value, accepted):
    assert DataTypeRegistry.get(data_type).accepts(value) is accepted


@pytest.mark.asyncio
@pytest.mark.parametrize("literal", ["42,7", "", "abc"])
async def test_unparsable_festwert_does_not_write_zero(literal):
    """Review on PR #1553: the 0.0 fallback of an unparsable Festwert is no real 0."""
    event = await _run_const("INTEGER", literal)

    writer, router_registry = await _route(event, "INTEGER")
    writer.assert_not_awaited()
    router_registry.report_type_mismatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_unparsable_festwert_still_writes_its_fallback_to_a_float_object():
    event = await _run_const("FLOAT", "abc")

    writer, _ = await _route(event, "FLOAT")
    writer.assert_awaited_once()
    assert writer.await_args.args[1] == 0.0


@pytest.mark.asyncio
async def test_valid_zero_festwert_is_written_to_an_integer_object():
    event = await _run_const("INTEGER", "0")

    writer, _ = await _route(event, "INTEGER")
    writer.assert_awaited_once()
    assert writer.await_args.args[1] == 0
    assert type(writer.await_args.args[1]) is int


@pytest.mark.asyncio
@pytest.mark.parametrize("literal", ["1.00000000000000001", "9007199254740990.5", "abc"])
async def test_identity_formula_keeps_the_not_whole_marker(literal):
    """Review on PR #1553: value_formula "x" passes the marked Festwert through unchanged."""
    event = await _run_const("INTEGER", literal, {"value_formula": "x"})

    writer, router_registry = await _route(event, "INTEGER")
    writer.assert_not_awaited()
    router_registry.report_type_mismatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_explicit_round_formula_still_writes_a_marked_festwert():
    event = await _run_const("INTEGER", "1.00000000000000001", {"value_formula": "round(x)"})

    writer, _ = await _route(event, "INTEGER")
    writer.assert_awaited_once()
    assert writer.await_args.args[1] == 1


@pytest.mark.asyncio
async def test_formula_on_a_plain_value_still_converts_it_to_a_number():
    event = await _run_const("INTEGER", "21", {"value_formula": "x * 2"})

    writer, _ = await _route(event, "INTEGER")
    writer.assert_awaited_once()
    assert writer.await_args.args[1] == 42


# ---------------------------------------------------------------------------
# The NotWholeFloat marker through a Memory block and its persisted state
# ---------------------------------------------------------------------------


def _memory_flow(dst: uuid.UUID, const: str, data_type: str) -> FlowData:
    payload = _const_write_flow(dst, const).model_dump()
    payload["nodes"].append({"id": "m", "type": "memory", "position": {"x": 0, "y": 0}, "data": {"data_type": data_type, "persist_state": True}})
    payload["edges"] = [
        {"id": "in", "source": "c", "sourceHandle": "value", "target": "m", "targetHandle": "in"},
        {"id": "out", "source": "m", "sourceHandle": "out", "target": "w", "targetHandle": "value"},
    ]
    return FlowData.model_validate(payload)


async def _run_memory(const: str, data_type: str, restart: bool):
    dst = uuid.uuid4()
    flow = _memory_flow(dst, const, data_type)
    manager = _manager({dst: "INTEGER"})
    manager._graphs["g"] = ("memory", True, flow)
    await manager.execute_graph("g")
    if restart:
        snapshot = next(call.args[1][0] for call in reversed(manager._db.execute_and_commit.await_args_list) if "SET node_state" in call.args[0])
        manager = _manager({dst: "INTEGER"})
        manager._db.fetchall = AsyncMock(
            return_value=[{"id": "g", "name": "memory", "enabled": True, "flow_data": flow.model_dump_json(), "node_state": snapshot}]
        )
        await manager._load_graphs()
    manager._event_bus.publish.reset_mock()
    await manager.execute_graph("g")
    return manager._event_bus.publish.await_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("data_type", "restart"), [("number", False), ("auto", True), ("number", True)])
async def test_memory_keeps_the_not_whole_marker(data_type, restart):
    """Review on PR #1553: Festwert abc → Memory → INTEGER object writes nothing, also after a restart."""
    event = await _run_memory("abc", data_type, restart)

    writer, router_registry = await _route(event, "INTEGER")
    writer.assert_not_awaited()
    router_registry.report_type_mismatch.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("data_type", "restart"), [("number", False), ("auto", True)])
async def test_memory_still_writes_a_valid_zero_festwert(data_type, restart):
    event = await _run_memory("0", data_type, restart)

    writer, _ = await _route(event, "INTEGER")
    writer.assert_awaited_once()
    assert writer.await_args.args[1] == 0
    assert type(writer.await_args.args[1]) is int


def test_persisted_state_round_trips_the_not_whole_marker():
    import json

    from obs.logic.manager import _decode_persisted_value, _escape_persist_collision, _persist_default

    state = {"value": NotWholeFloat(1.0), "nested": [NotWholeFloat(0.0), 2.0]}

    decoded = _decode_persisted_value(json.loads(json.dumps(_escape_persist_collision(state), default=_persist_default)))

    assert decoded == {"value": 1.0, "nested": [0.0, 2.0]}
    assert isinstance(decoded["value"], NotWholeFloat)
    assert isinstance(decoded["nested"][0], NotWholeFloat)
    assert type(decoded["nested"][1]) is float


@pytest.mark.parametrize("value", ["1", True, None])
def test_malformed_not_whole_float_tag_is_kept_as_it_is(value):
    from obs.logic.manager import _PERSIST_TYPE_TAG, _decode_persisted_value

    tag = {_PERSIST_TYPE_TAG: "not_whole_float", "value": value}

    assert _decode_persisted_value(tag) == tag

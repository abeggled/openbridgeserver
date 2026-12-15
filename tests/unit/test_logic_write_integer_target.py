"""A whole-number Logic value reaches an INTEGER object as int (#1551).

A numeric Festwert of ``42`` is evaluated as ``42.0``. Published unchanged to an
INTEGER object, the WriteRouter refused it as a type mismatch, so the value never
reached the object's bindings. A fractional value stays refused, as in the REST
API; the transformation ``round(x)`` makes it an int explicitly.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from obs.core.write_router import WriteRouter
from obs.logic.manager import LogicManager
from obs.logic.models import FlowData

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

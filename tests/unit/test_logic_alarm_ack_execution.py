"""Manager-level behaviour of the ``alarm_ack`` function block (#1588).

The engine (``obs.logic.alarm_ack``) is tested on its own in
``tests/unit/test_logic_alarm_ack_engine.py``. These tests drive the block the
way production does: real Read Objects seeded from the registry, a real
notification block behind it, runs through ``LogicManager._execute_graph`` and
the block's own scheduler ``_alarm_ack_loop``.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import uuid
from datetime import UTC, datetime, timedelta
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from obs.adapters.message.providers.base import MessageSendResult
from obs.core.event_bus import DataValueEvent
from obs.logic import alarm_ack
from obs.logic.executor import GraphExecutor
from obs.logic.manager import LogicManager, _cron_fire_overrides, _ical_payload_limit_bytes, _scoped, _ScopedState
from obs.logic.models import FlowData
from tests.unit.conftest import edge, node

GRAPH = "alarm-graph"
ALARM_DP = str(uuid.uuid4())
ACK_DP = str(uuid.uuid4())
TICK = {"aa": {"_tick": True}}


def _manager(values: dict[str, object]) -> LogicManager:
    db = AsyncMock()
    db.fetchall = AsyncMock(return_value=[])
    registry = MagicMock()
    registry.get.return_value = SimpleNamespace(data_type="UNKNOWN")
    registry.get_value.side_effect = lambda dp_id: SimpleNamespace(value=values.get(str(dp_id)), ts=None)
    return LogicManager(db, AsyncMock(), registry)


def _flow(extra_nodes: list[dict] | None = None, extra_edges: list[dict] | None = None, **alarm_data) -> FlowData:
    return FlowData.model_validate(
        {
            "nodes": [
                node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}),
                node("rq", "datapoint_read", {"datapoint_id": ACK_DP}),
                node("aa", "alarm_ack", {"message": "Leckage Keller", "interval_min": 5, **alarm_data}),
                node(
                    "notify",
                    "notify_message",
                    {"adapter_instance_id": "message-1", "providers": [{"provider": "telegram", "target": "chat"}]},
                ),
                *(extra_nodes or []),
            ],
            "edges": [
                edge("ra", "aa", "value", "alarm"),
                edge("rq", "aa", "value", "ack"),
                edge("aa", "notify", "notify", "trigger"),
                edge("aa", "notify", "text", "message"),
                *(extra_edges or []),
            ],
        }
    )


class Sheet:
    """A manager running one alarm sheet with a fake MESSAGE adapter."""

    def __init__(self, values: dict[str, object], flow: FlowData | None = None, manager: LogicManager | None = None) -> None:
        self.values = values
        self.manager = manager or _manager(values)
        self.flow = flow or _flow()
        self.manager._graphs[GRAPH] = ("Alarm", True, self.flow)
        self.adapter = MagicMock(adapter_type="MESSAGE")
        self.adapter.send_notification = AsyncMock(return_value=[MessageSendResult("telegram", "chat", True)])

    async def run(self, overrides: dict) -> dict:
        with (
            patch("obs.adapters.registry.get_instance_by_id", return_value=self.adapter),
            patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
        ):
            return await self.manager._execute_graph(GRAPH, "Alarm", self.flow, overrides)

    async def event(self, dp: str, value: object) -> dict:
        self.values[dp] = value
        read = "ra" if dp == ALARM_DP else "rq"
        return await self.run({read: {"value": value, "changed": True}})

    @property
    def sent(self) -> list[str]:
        return [call.kwargs["message"] for call in self.adapter.send_notification.await_args_list]

    @property
    def state(self) -> dict:
        return self.manager._hysteresis[GRAPH]["aa"]

    def backdate(self, minutes: float) -> None:
        """Move the last report into the past, as if that much time had gone by."""
        last = datetime.fromisoformat(self.state["last_notify"]) - timedelta(minutes=minutes)
        self.state["last_notify"] = last.isoformat()
        self.state["next_due"] = (last + timedelta(minutes=5)).isoformat()


@pytest.mark.asyncio
async def test_alarm_is_reported_repeated_and_stops_after_acknowledgement():
    sheet = Sheet({ALARM_DP: False, ACK_DP: False})
    await sheet.event(ALARM_DP, False)
    assert sheet.sent == []

    out = await sheet.event(ALARM_DP, True)
    assert sheet.sent == ["Leckage Keller"]
    assert out["aa"]["unacked"] is True and out["aa"]["count"] == 1

    # A repetition falls due; an unrelated run (no event on this block) does not send it.
    sheet.backdate(5)
    await sheet.run({})
    assert sheet.sent == ["Leckage Keller"]
    # The block's own scheduler run does.
    out = await sheet.run(TICK)
    assert sheet.sent == ["Leckage Keller", "Leckage Keller"]
    assert out["aa"]["count"] == 2

    out = await sheet.event(ACK_DP, True)
    assert out["aa"]["acked"] is True and out["aa"]["unacked"] is False
    sheet.backdate(5)
    await sheet.run(TICK)
    assert len(sheet.sent) == 2


@pytest.mark.asyncio
async def test_a_held_acknowledgement_object_does_not_swallow_the_next_alarm():
    sheet = Sheet({ALARM_DP: False, ACK_DP: False})
    await sheet.event(ALARM_DP, True)
    await sheet.event(ACK_DP, True)
    await sheet.event(ALARM_DP, False)
    # The acknowledgement object still reads true when the next alarm comes.
    out = await sheet.event(ALARM_DP, True)
    assert out["aa"]["unacked"] is True
    assert sheet.sent == ["Leckage Keller", "Leckage Keller"]


@pytest.mark.asyncio
async def test_ack_and_end_messages_go_out_through_the_same_notification():
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, _flow(ack_message="Quittiert", end_message="Wieder trocken"))
    await sheet.event(ALARM_DP, True)
    await sheet.event(ACK_DP, True)
    await sheet.event(ALARM_DP, False)
    assert sheet.sent == ["Leckage Keller", "Quittiert", "Wieder trocken"]


@pytest.mark.asyncio
async def test_a_save_does_not_send_a_new_first_report():
    sheet = Sheet({ALARM_DP: False, ACK_DP: False})
    await sheet.event(ALARM_DP, True)
    assert sheet.sent == ["Leckage Keller"]

    # Save: invalidate + reload + initialization pass, with the alarm still standing.
    sheet.manager._db.fetchall = AsyncMock(
        return_value=[{"id": GRAPH, "name": "Alarm", "enabled": 1, "flow_data": sheet.flow.model_dump_json(), "node_state": "{}"}]
    )
    with patch.object(LogicManager, "_start_cron_tasks"):
        await sheet.manager.reinitialize_graph(GRAPH)
    await sheet.run({"ra": {"value": True, "changed": True}})
    assert sheet.sent == ["Leckage Keller"]
    assert sheet.state["unacked"] is True


@pytest.mark.asyncio
async def test_an_open_alarm_survives_a_restart_without_a_new_first_report():
    first = Sheet({ALARM_DP: True, ACK_DP: False})
    await first.event(ALARM_DP, True)
    persisted = dict(first.state)

    # A new manager after the restart, its node state restored from the database.
    restarted = Sheet({ALARM_DP: True, ACK_DP: False})
    restarted.manager._hysteresis[GRAPH] = {"aa": persisted}
    await restarted.run({"ra": {"value": True, "changed": True}})
    assert restarted.sent == []
    # A repetition that fell due during the downtime goes out once, without catching up.
    restarted.backdate(30)
    await restarted.run(TICK)
    await restarted.run(TICK)
    assert restarted.sent == ["Leckage Keller"]


@pytest.mark.asyncio
async def test_a_save_publishes_nothing_derived_from_a_throwaway_state():
    """The initialization pass runs on a state copy: a write behind the block would
    publish an alarm that the real state never had, and again on the next run."""
    target = str(uuid.uuid4())
    flow = _flow([node("w", "datapoint_write", {"datapoint_id": target})], [edge("aa", "w", "active", "value")])
    sheet = Sheet({ALARM_DP: True, ACK_DP: False}, flow)
    await sheet.manager.initialize_graph(GRAPH)
    assert sheet.sent == []
    assert sheet.manager._event_bus.publish.await_count == 0
    assert "aa" not in sheet.manager._hysteresis.get(GRAPH, {})


def test_event_outputs_between_reports_are_no_failed_producer():
    """A Change Filter downstream must not see the absent event outputs as an error."""
    flow = FlowData.model_validate(
        {
            "nodes": [
                node("aa", "alarm_ack", {}),
                node("cf", "change_filter", {}),
                node("not", "not", {}),
            ],
            "edges": [edge("aa", "not", "notify", "in1"), edge("not", "cf", "out", "in")],
        }
    )
    outputs = GraphExecutor(flow, {}).execute({"aa": {"alarm": False}})
    assert "__error__" not in outputs["not"]


# ── Scheduler ────────────────────────────────────────────────────────────────


def _sleeps(limit: int) -> tuple[list[float], object]:
    """Patch asyncio.sleep in the manager to record the waits and stop after ``limit``."""
    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) >= limit:
            raise asyncio.CancelledError

    return waits, fake_sleep


async def _loop(manager: LogicManager, limit: int) -> list[float]:
    waits, fake_sleep = _sleeps(limit)
    with patch("obs.logic.manager.asyncio.sleep", fake_sleep), pytest.raises(asyncio.CancelledError):
        await manager._alarm_ack_loop(GRAPH, "aa")
    return waits


@pytest.mark.asyncio
async def test_loop_idles_without_an_open_alarm():
    manager = _manager({})
    manager._graphs[GRAPH] = ("Alarm", True, _flow())
    manager._execute_graph = AsyncMock()
    waits = await _loop(manager, 2)
    assert waits == [30.0, 30.0]
    manager._execute_graph.assert_not_awaited()


@pytest.mark.asyncio
async def test_loop_sleeps_until_the_planned_repetition():
    manager = _manager({})
    manager._graphs[GRAPH] = ("Alarm", True, _flow())
    manager._hysteresis[GRAPH] = {"aa": {"next_due": (datetime.now(UTC) + timedelta(seconds=12)).isoformat()}}
    manager._execute_graph = AsyncMock()
    waits = await _loop(manager, 1)
    assert 10 < waits[0] <= 12


@pytest.mark.asyncio
async def test_loop_runs_the_due_repetition_with_its_tick():
    manager = _manager({})
    flow = _flow()
    manager._graphs[GRAPH] = ("Alarm", True, flow)
    due = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    manager._hysteresis[GRAPH] = {"aa": {"next_due": due}}

    async def take(graph_id, name, flow_, overrides, **_kwargs):
        manager._hysteresis[GRAPH]["aa"]["next_due"] = None
        return {}

    manager._execute_graph = AsyncMock(side_effect=take)
    waits = await _loop(manager, 1)
    # Its writes limited to the alarm's own branch.
    manager._execute_graph.assert_awaited_once_with(GRAPH, "Alarm", flow, TICK, writes_from="aa")
    assert waits == [30.0]


@pytest.mark.asyncio
async def test_loop_backs_off_when_the_run_did_not_take_the_repetition():
    manager = _manager({})
    manager._graphs[GRAPH] = ("Alarm", True, _flow())
    manager._hysteresis[GRAPH] = {"aa": {"next_due": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()}}
    manager._execute_graph = AsyncMock(return_value={})
    waits = await _loop(manager, 2)
    assert manager._execute_graph.await_count == 2
    assert waits == [30.0, 30.0]


@pytest.mark.asyncio
async def test_loop_waits_while_the_sheet_is_disabled():
    manager = _manager({})
    manager._graphs[GRAPH] = ("Alarm", False, _flow())
    manager._hysteresis[GRAPH] = {"aa": {"next_due": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()}}
    manager._execute_graph = AsyncMock()
    waits = await _loop(manager, 1)
    assert waits == [30.0]
    manager._execute_graph.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_run_is_logged_once_and_the_loop_waits(caplog):
    # The run is its own task (see _alarm_ack_run): its error is logged by the
    # done callback, and the loop, finding the plan unchanged, waits idle.
    manager = _manager({})
    manager._graphs[GRAPH] = ("Alarm", True, _flow())
    manager._hysteresis[GRAPH] = {"aa": {"next_due": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()}}
    manager._execute_graph = AsyncMock(side_effect=RuntimeError("boom"))
    with caplog.at_level(logging.ERROR, logger="obs.logic.manager"):
        waits = await _loop(manager, 1)
    assert waits == [30.0]
    assert [record.getMessage() for record in caplog.records] == ["Alarm acknowledgement run error graph=alarm-gr node=aa"]
    assert manager._alarm_runs == {}


@pytest.mark.asyncio
async def test_loop_backs_off_after_an_error_outside_the_run():
    manager = _manager({})
    manager._graphs[GRAPH] = ("Alarm", True, _flow())
    manager._hysteresis = MagicMock()
    manager._hysteresis.get.side_effect = RuntimeError("boom")
    waits = await _loop(manager, 1)
    assert waits == [60]


@pytest.mark.asyncio
async def test_loop_ignores_a_state_that_is_no_dict():
    manager = _manager({})
    manager._graphs[GRAPH] = ("Alarm", True, _flow())
    manager._hysteresis[GRAPH] = {"aa": "garbage"}
    manager._execute_graph = AsyncMock()
    waits = await _loop(manager, 1)
    assert waits == [30.0]


@pytest.mark.asyncio
async def test_scheduler_is_started_once_per_block():
    manager = _manager({})
    manager._graphs[GRAPH] = ("Alarm", True, _flow())
    started: list[tuple[str, str]] = []

    async def fake_loop(graph_id: str, node_id: str) -> None:
        started.append((graph_id, node_id))
        await asyncio.Event().wait()

    manager._alarm_ack_loop = fake_loop
    manager._start_cron_tasks()
    manager._start_cron_tasks()  # already running: not started twice
    await asyncio.sleep(0)
    assert started == [(GRAPH, "aa")]
    task = manager._cron_tasks[(GRAPH, "aa")]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_change_filters_no_pulse_placeholder_does_not_end_the_alarm():
    """Issue #1090 for this block: on a run started by an unrelated event, a Change
    Filter on another branch reports changed=False because it was not re-evaluated,
    not because the alarm cleared. That placeholder must not end an auto alarm."""
    other = str(uuid.uuid4())
    flow = FlowData.model_validate(
        {
            "nodes": [
                node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}),
                node("cf", "change_filter"),
                node("aa", "alarm_ack", {"clear_mode": "auto"}),
                node("rb", "datapoint_read", {"datapoint_id": other}),
            ],
            "edges": [edge("ra", "cf", "value", "in"), edge("cf", "aa", "changed", "alarm")],
        }
    )
    sheet = Sheet({}, flow)
    await sheet.run({"ra": {"value": 1, "changed": True}})
    assert sheet.state["active"] is True and sheet.state["unacked"] is True

    await sheet.run({"rb": {"value": 9, "changed": True}})

    assert sheet.state["active"] is True and sheet.state["unacked"] is True


# ── Review of #1591 ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_run_of_another_object_does_not_use_up_the_first_report():
    """The alarm level is already in the registry, but another object's run comes first."""
    other = str(uuid.uuid4())
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, _flow([node("other", "datapoint_read", {"datapoint_id": other})]))
    await sheet.event(ALARM_DP, False)
    sheet.values[ALARM_DP] = True
    await sheet.run({"other": {"value": True, "changed": True}})
    assert sheet.sent == [] and sheet.state["unacked"] is False
    await sheet.event(ALARM_DP, True)
    assert sheet.sent == ["Leckage Keller"]


@pytest.mark.asyncio
async def test_a_cached_acknowledgement_waits_for_its_own_event():
    other = str(uuid.uuid4())
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, _flow([node("other", "datapoint_read", {"datapoint_id": other})], ack_message="Quittiert"))
    await sheet.event(ALARM_DP, True)
    sheet.values[ACK_DP] = True
    await sheet.run({"other": {"value": True, "changed": True}})
    assert sheet.state["unacked"] is True
    out = await sheet.event(ACK_DP, True)
    assert out["aa"]["acked"] is True and sheet.sent == ["Leckage Keller", "Quittiert"]


@pytest.mark.asyncio
async def test_an_acknowledgement_object_without_a_value_first_sets_its_baseline():
    sheet = Sheet({ALARM_DP: False, ACK_DP: None}, _flow(ack_message="Quittiert"))
    await sheet.event(ALARM_DP, True)
    out = await sheet.event(ACK_DP, True)
    assert out["aa"]["unacked"] is True and sheet.sent == ["Leckage Keller"]
    await sheet.event(ACK_DP, False)
    out = await sheet.event(ACK_DP, True)
    assert out["aa"]["acked"] is True and sheet.sent == ["Leckage Keller", "Quittiert"]


@pytest.mark.asyncio
async def test_a_huge_interval_input_keeps_the_first_report():
    sheet = Sheet(
        {ALARM_DP: False, ACK_DP: False},
        _flow([node("minutes", "const_value", {"value": 1e20})], [edge("minutes", "aa", "value", "interval")]),
    )
    await sheet.event(ALARM_DP, True)
    assert sheet.sent == ["Leckage Keller"]


@pytest.mark.asyncio
async def test_a_repetition_behind_a_change_filter_is_sent():
    flow = _flow(
        [node("cf", "change_filter")],
        [edge("ra", "cf", "value", "in"), edge("cf", "aa", "changed", "alarm")],
        clear_mode="auto",
        max_repeats=1,
    )
    flow.edges.pop(0)  # the alarm comes through the Change Filter only
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    await sheet.event(ALARM_DP, True)
    sheet.backdate(6)
    out = await sheet.run(TICK)
    assert out["notify"]["sent"] is True
    assert sheet.sent == ["Leckage Keller", "Leckage Keller"]


@pytest.mark.asyncio
async def test_late_acknowledgement_of_a_dropped_alarm_sends_the_end_message():
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, _flow(end_message="Ende"))
    await sheet.event(ALARM_DP, True)
    await sheet.event(ALARM_DP, False)
    out = await sheet.event(ACK_DP, True)
    assert out["aa"]["active"] is False
    assert sheet.sent == ["Leckage Keller", "Ende"]


# ── Review round 2 of #1591 ────────────────────────────────────────────────


def _restarted(before: Sheet, values: dict[str, object]) -> Sheet:
    """The same sheet after a restart: a fresh manager with the saved node state."""
    after = Sheet(values, before.flow)
    after.manager._hysteresis[GRAPH] = {"aa": copy.deepcopy(before.state)}
    return after


@pytest.mark.asyncio
async def test_auto_alarm_that_cleared_while_down_is_not_repeated_after_a_restart():
    before = Sheet({ALARM_DP: False, ACK_DP: False}, _flow(clear_mode="auto", end_message="Ende"))
    await before.event(ALARM_DP, True)
    before.backdate(6)
    after = _restarted(before, {ALARM_DP: False, ACK_DP: False})
    out = await after.run(TICK)
    assert after.sent == ["Ende"]  # its own run: the end report goes out
    assert out["aa"]["active"] is False
    assert after.state["unacked"] is False
    assert after.state["next_due"] is None


@pytest.mark.asyncio
async def test_latching_alarm_that_cleared_while_down_keeps_repeating_until_acknowledged():
    before = Sheet({ALARM_DP: False, ACK_DP: False})
    await before.event(ALARM_DP, True)
    before.backdate(6)
    after = _restarted(before, {ALARM_DP: False, ACK_DP: False})
    await after.run(TICK)
    assert after.sent == ["Leckage Keller"]
    assert after.state["unacked"] is True
    assert after.state["alarm_level"] is False


@pytest.mark.asyncio
async def test_a_cached_true_alarm_starts_no_episode_on_the_own_run():
    sheet = Sheet({ALARM_DP: False, ACK_DP: False})
    await sheet.event(ALARM_DP, False)
    sheet.values[ALARM_DP] = True  # changed without an event reaching the sheet
    sheet.state["next_due"] = datetime.now(UTC).isoformat()
    await sheet.run(TICK)
    assert sheet.sent == []
    assert sheet.state["alarm_level"] is False


@pytest.mark.asyncio
async def test_each_trigger_pulse_acknowledges_its_own_alarm():
    flow = _flow([node("cron", "timer_cron", {"cron": "0 12 * * *"})], [edge("cron", "aa", "trigger", "ack")])
    flow.edges.pop(1)  # the acknowledgement comes from the Trigger only
    sheet = Sheet({ALARM_DP: False}, flow)
    await sheet.event(ALARM_DP, False)
    pulse = {"cron": {"trigger": True}}
    for _ in range(2):
        await sheet.event(ALARM_DP, True)
        out = await sheet.run(pulse)
        assert out["aa"].get("acked") is True
        assert out["aa"]["unacked"] is False
        await sheet.event(ALARM_DP, False)


@pytest.mark.asyncio
async def test_a_held_acknowledgement_object_still_acknowledges_once():
    sheet = Sheet({ALARM_DP: False, ACK_DP: False})
    await sheet.event(ALARM_DP, False)
    await sheet.event(ALARM_DP, True)
    out = await sheet.event(ACK_DP, True)
    assert out["aa"].get("acked") is True
    await sheet.event(ALARM_DP, False)
    out = await sheet.event(ALARM_DP, True)  # the object still reads true
    assert out["aa"]["unacked"] is True
    assert "acked" not in out["aa"]


@pytest.mark.asyncio
async def test_a_reload_lets_the_repetition_in_flight_finish():
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, _flow(max_repeats=1))
    await sheet.event(ALARM_DP, True)
    sheet.backdate(6)
    entered, released = asyncio.Event(), asyncio.Event()

    async def send(**kwargs):
        entered.set()
        await released.wait()
        return [MessageSendResult("telegram", "chat", True)]

    sheet.adapter.send_notification.side_effect = send
    manager = sheet.manager
    manager._event_bus.unsubscribe = MagicMock()
    manager._db.fetchall = AsyncMock(
        return_value=[{"id": GRAPH, "name": "Alarm", "enabled": 1, "flow_data": sheet.flow.model_dump_json(), "node_state": "{}"}]
    )
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=sheet.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        loop = asyncio.create_task(manager._alarm_ack_loop(GRAPH, "aa"))
        manager._cron_tasks[(GRAPH, "aa")] = loop
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await manager.reload()
            await asyncio.gather(loop, return_exceptions=True)
            assert loop.cancelled()
            [run] = manager._alarm_runs.values()
            released.set()
            await asyncio.wait_for(run, 2)
            assert sheet.sent == ["Leckage Keller", "Leckage Keller"]  # the last repetition went out
            assert sheet.state["count"] == 2
            assert manager._alarm_runs == {}
        finally:
            released.set()
            await manager.stop()


@pytest.mark.asyncio
async def test_a_restarted_loop_waits_for_the_run_in_flight():
    manager = _manager({})
    order = []
    first_started, release_first = asyncio.Event(), asyncio.Event()

    async def execute(*_args, **_kwargs):
        order.append("start")
        if len(order) == 1:
            first_started.set()
            await release_first.wait()
        order.append("end")
        return {}

    manager._execute_graph = execute
    first = asyncio.create_task(manager._alarm_ack_run(GRAPH, "aa", "Alarm", _flow()))
    await first_started.wait()
    second = asyncio.create_task(manager._alarm_ack_run(GRAPH, "aa", "Alarm", _flow()))
    await asyncio.sleep(0)
    assert order == ["start"]
    release_first.set()
    await asyncio.wait_for(asyncio.gather(first, second), 2)
    assert order == ["start", "end", "start", "end"]


@pytest.mark.asyncio
async def test_finished_run_callback_keeps_a_newer_run_and_ignores_a_cancelled_one(caplog):
    manager = _manager({})
    loop = asyncio.get_running_loop()
    old, newer = loop.create_future(), loop.create_future()
    old.cancel()
    manager._alarm_runs[(GRAPH, "aa")] = newer
    with caplog.at_level(logging.ERROR, logger="obs.logic.manager"):
        manager._exclusive_node_run_finished(manager._alarm_runs, (GRAPH, "aa"), old, "Alarm acknowledgement")
    assert manager._alarm_runs == {(GRAPH, "aa"): newer}
    assert [record for record in caplog.records if record.name == "obs.logic.manager"] == []


@pytest.mark.asyncio
async def test_stop_waits_for_a_repetition_in_flight():
    manager = _manager({})
    manager._event_bus.unsubscribe = MagicMock()
    done = []

    async def execute(*_args, **_kwargs):
        await asyncio.sleep(0.01)
        done.append(True)
        return {}

    manager._execute_graph = execute
    loop = asyncio.create_task(manager._alarm_ack_run(GRAPH, "aa", "Alarm", _flow()))
    await asyncio.sleep(0)
    loop.cancel()
    await manager.stop()
    assert done == [True]


# ── Review round 3 of #1591 ────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("acknowledged", [False, True])
async def test_restart_ends_an_auto_alarm_without_a_repetition_due(acknowledged):
    before = Sheet({ALARM_DP: False, ACK_DP: False}, _flow(clear_mode="auto", max_repeats=1, end_message="Ende"))
    await before.event(ALARM_DP, True)
    if acknowledged:
        await before.event(ACK_DP, True)
    else:
        before.backdate(6)
        await before.run(TICK)  # the last repetition: none is planned after it
    assert before.state["active"] is True
    assert before.state["next_due"] is None
    after = _restarted(before, {ALARM_DP: False, ACK_DP: acknowledged})
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=after.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        waits = await _loop(after.manager, 1)
    assert waits == [30.0]  # one comparison at the start, then idle
    assert after.state["active"] is False
    assert after.sent == ["Ende"]


@pytest.mark.asyncio
async def test_restart_keeps_an_open_alarm_whose_input_is_still_true():
    before = Sheet({ALARM_DP: False, ACK_DP: False}, _flow(clear_mode="auto", max_repeats=1))
    await before.event(ALARM_DP, True)
    await before.event(ACK_DP, True)
    after = _restarted(before, {ALARM_DP: True, ACK_DP: True})
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=after.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        waits = await _loop(after.manager, 2)
    assert waits == [30.0, 30.0]  # compared once only
    assert after.state["active"] is True
    assert after.sent == []


def _written(sheet: Sheet, dp: str) -> list[object]:
    return [c.args[0].value for c in sheet.manager._event_bus.publish.await_args_list if str(c.args[0].datapoint_id) == dp]


def _flow_with_other_branch(own: str, unrelated: str, **alarm_data) -> FlowData:
    """The alarm's state written to *own*, and a branch of its own writing a constant to *unrelated*."""
    return _flow(
        [
            node("own", "datapoint_write", {"datapoint_id": own}),
            node("const", "const_value", {"value": "1", "data_type": "number"}),
            node("other", "datapoint_write", {"datapoint_id": unrelated}),
        ],
        [edge("aa", "own", "active", "value"), edge("const", "other", "value", "value")],
        **alarm_data,
    )


@pytest.mark.asyncio
async def test_restart_ends_an_auto_alarm_with_a_repetition_still_to_come():
    before = Sheet({ALARM_DP: False, ACK_DP: False}, _flow(clear_mode="auto", end_message="Ende"))
    await before.event(ALARM_DP, True)
    assert alarm_ack.next_due(before.state) > datetime.now(UTC)
    after = _restarted(before, {ALARM_DP: False, ACK_DP: False})
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=after.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        waits = await _loop(after.manager, 1)
    assert waits == [30.0]  # compared at the start, not only at the planned repetition
    assert after.state["active"] is False
    assert after.sent == ["Ende"]


@pytest.mark.asyncio
async def test_restart_does_not_bring_a_repetition_still_to_come_forward():
    before = Sheet({ALARM_DP: False, ACK_DP: False}, _flow(clear_mode="auto"))
    await before.event(ALARM_DP, True)
    before.backdate(4.75)  # the repetition is due in 15 s
    planned = before.state["next_due"]
    after = _restarted(before, {ALARM_DP: True, ACK_DP: False})
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=after.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        waits = await _loop(after.manager, 1)
    assert after.sent == []  # still on, and the repetition is not due yet
    assert after.state["active"] is True
    assert after.state["next_due"] == planned
    assert 0 < waits[0] < 30.0  # then sleeps until the repetition, not a whole idle period


@pytest.mark.asyncio
async def test_the_restart_comparison_writes_only_the_alarm_branch():
    own, unrelated = str(uuid.uuid4()), str(uuid.uuid4())
    before = Sheet({ALARM_DP: False, ACK_DP: False}, _flow_with_other_branch(own, unrelated, clear_mode="auto", end_message="Ende"))
    await before.event(ALARM_DP, True)
    await before.event(ACK_DP, True)
    after = _restarted(before, {ALARM_DP: False, ACK_DP: True})
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=after.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        await _loop(after.manager, 1)
    assert after.sent == ["Ende"]
    assert _written(after, own) == [False]
    assert _written(after, unrelated) == []


@pytest.mark.asyncio
async def test_a_repetition_writes_only_the_alarm_branch():
    own, unrelated = str(uuid.uuid4()), str(uuid.uuid4())
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, _flow_with_other_branch(own, unrelated))
    await sheet.event(ALARM_DP, True)
    assert _written(sheet, unrelated) == [1.0]  # an event runs the whole sheet, as before
    sheet.manager._event_bus.publish.reset_mock()
    sheet.backdate(6)
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=sheet.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        await sheet.manager._alarm_ack_run(GRAPH, "aa", "Alarm", sheet.flow)
    assert sheet.sent == ["Leckage Keller", "Leckage Keller"]
    assert _written(sheet, own) == [True]
    assert _written(sheet, unrelated) == []


def _compared_flow() -> FlowData:
    """Alarm when the sensor (ALARM_DP) is above 10: the comparison yields false without a sensor value."""
    flow = _flow(
        [node("limit", "const_value", {"value": "10", "data_type": "number"}), node("cmp", "compare", {"operator": ">"})],
        [edge("ra", "cmp", "value", "in1"), edge("limit", "cmp", "value", "in2"), edge("cmp", "aa", "out", "alarm")],
        clear_mode="auto",
        end_message="Ende",
    )
    flow.edges[:] = [e for e in flow.edges if not (e.source == "ra" and e.target == "aa")]
    return flow


@pytest.mark.asyncio
@pytest.mark.parametrize(("sensor", "active", "sent"), [(None, True, []), (5, False, ["Ende"])], ids=["no-value-yet", "below-limit"])
async def test_restart_clears_only_on_a_known_false_behind_a_comparison(sensor, active, sent):
    before = Sheet({ALARM_DP: 0, ACK_DP: False}, _compared_flow())
    await before.event(ALARM_DP, 20)
    assert before.sent == ["Leckage Keller"]
    after = _restarted(before, {ACK_DP: False} if sensor is None else {ALARM_DP: sensor, ACK_DP: False})
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=after.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        await _loop(after.manager, 1)
    assert (after.state["active"], after.sent) == (active, sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["value_sequence", "timer_pulse", "timer_delay"])
async def test_the_restart_comparison_starts_nothing_in_another_branch(kind):
    target = str(uuid.uuid4())
    const = node("const", "const_value", {"value": "true", "data_type": "boolean"})
    if kind == "value_sequence":
        nodes = [const, node("x", kind, {"steps": [{"datapoint_id": target, "value": 1}]})]
        edges = [edge("const", "x", "value", "trigger")]
    else:
        nodes = [const, node("x", kind, {"duration_s": 0, "delay_s": 0}), node("w", "datapoint_write", {"datapoint_id": target})]
        edges = [edge("const", "x", "value", "trigger"), edge("x", "w", "out" if kind == "timer_pulse" else "trigger", "value")]
    before = Sheet({ALARM_DP: False, ACK_DP: False}, _flow(nodes, edges, clear_mode="auto"))
    await before.event(ALARM_DP, True)
    await before.event(ACK_DP, True)
    after = _restarted(before, {ALARM_DP: False, ACK_DP: True})
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=after.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        await _loop(after.manager, 1)
        await asyncio.gather(*after.manager._sequence_tasks.values())
        await asyncio.sleep(0.05)  # a delay or pulse of 0 s would have ended
    assert after.state["active"] is False  # the comparison itself ran
    assert _written(after, target) == []


@pytest.mark.asyncio
async def test_an_auto_alarm_from_a_trigger_keeps_repeating_between_its_pulses():
    flow = _flow(
        [node("cron", "timer_cron", {"cron": "0 12 * * *"})],
        [edge("cron", "aa", "trigger", "alarm")],
        clear_mode="auto",
    )
    flow.edges.pop(0)  # the alarm comes from the Trigger only
    sheet = Sheet({ACK_DP: False}, flow)
    await sheet.run({"cron": {"trigger": True}})
    sheet.backdate(6)
    await sheet.run(TICK)  # the Trigger's resting false is no all-clear
    assert sheet.sent == ["Leckage Keller", "Leckage Keller"]
    assert sheet.state["active"] is True


def _level_flow(nodes: list[dict], edges: list[dict]) -> FlowData:
    return FlowData.model_validate({"nodes": [node("aa", "alarm_ack", {}), *nodes], "edges": edges})


@pytest.mark.parametrize(
    ("nodes", "edges", "level"),
    [
        # A Read Object reached twice through a comparison: still one level source.
        (
            [node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("and", "and", {})],
            [edge("ra", "and", "value", "in1"), edge("ra", "and", "value", "in2"), edge("and", "aa", "out", "alarm")],
            True,
        ),
        # A constant behind a comparison is a level as well.
        (
            [node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("c", "const_value", {"value": 30}), node("cmp", "compare", {})],
            [edge("ra", "cmp", "value", "a"), edge("c", "cmp", "value", "b"), edge("cmp", "aa", "result", "alarm")],
            True,
        ),
        # One Trigger among the sources is enough to make it a pulse.
        (
            [node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("cron", "timer_cron", {}), node("or", "or", {})],
            [edge("ra", "or", "value", "in1"), edge("cron", "or", "trigger", "in2"), edge("or", "aa", "out", "alarm")],
            False,
        ),
        # Only the alarm input counts; an unwired one has no level source.
        ([node("ra", "datapoint_read", {"datapoint_id": ACK_DP})], [edge("ra", "aa", "value", "ack")], False),
        # "Changed" of a Read Object rests at false between telegrams: a pulse (review round 4).
        ([node("ra", "datapoint_read", {"datapoint_id": ALARM_DP})], [edge("ra", "aa", "changed", "alarm")], False),
        # ... also behind other blocks.
        (
            [node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("and", "and", {})],
            [edge("ra", "and", "value", "in1"), edge("ra", "and", "changed", "in2"), edge("and", "aa", "out", "alarm")],
            False,
        ),
    ],
)
def test_the_alarm_input_is_a_level_only_behind_object_levels(nodes, edges, level):
    assert GraphExecutor(_level_flow(nodes, edges), {})._alarm_input_is_level("aa") is level


# ── Review round 4 of #1591 ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_auto_alarm_from_changed_keeps_repeating():
    flow = _flow([], [edge("ra", "aa", "changed", "alarm")], clear_mode="auto")
    flow.edges.pop(0)  # without the Value -> Alarm edge
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    await sheet.event(ALARM_DP, True)
    sheet.backdate(6)
    await sheet.run(TICK)
    assert sheet.sent == ["Leckage Keller", "Leckage Keller"]
    assert sheet.state["active"] is True


@pytest.mark.asyncio
async def test_an_alarm_already_present_at_start_waits_for_the_next_telegram():
    sheet = Sheet({ALARM_DP: True, ACK_DP: False})  # the value is already in the object
    await _loop(sheet.manager, 3)
    await sheet.event(ACK_DP, False)  # a run through another object
    assert sheet.sent == []  # documented: a stored value alone starts no alarm
    await sheet.event(ALARM_DP, True)
    assert sheet.sent == ["Leckage Keller"]


# ── Review round 7 of #1591 ────────────────────────────────────────────────


_ACTIONS = {
    "api_client": ({"url": "https://receiver.example.org/events", "method": "POST"}, "trigger"),
    "wake_on_lan": ({"mac_address": "02:00:00:00:00:01"}, "trigger"),
    "host_check": ({"host": "192.0.2.1"}, "trigger"),
    "message_archive": ({"archive_id": "log", "message": "Fremd"}, "trigger"),
    "notify_message": ({"adapter_instance_id": "message-2", "message": "Fremd"}, "trigger"),
}


def _record_actions(monkeypatch) -> list[str]:
    """Replace every network action of a Logic sheet by a record of its type."""
    done: list[str] = []

    async def post(*_args, **_kwargs):
        done.append("api_client")
        return httpx.Response(200, json={}), None

    async def resolve(_build, url):
        return [url], {}, {}

    async def ping(*_args):
        done.append("host_check")
        return True, 1.0

    async def record(*_args, **_kwargs):
        done.append("message_archive")

    monkeypatch.setattr("obs.logic.manager._send_api_client_request", post)
    monkeypatch.setattr("obs.logic.manager._resolve_api_client_targets_in_worker", resolve)
    monkeypatch.setattr("obs.logic.manager._send_wol_packet", lambda *_args: done.append("wake_on_lan"))
    monkeypatch.setattr("obs.logic.manager._ping_host", ping)
    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: SimpleNamespace(record=record))
    return done


def _flow_with_other_action(kind: str, *, own: bool = False, **alarm_data) -> FlowData:
    data, handle = _ACTIONS[kind]
    wire = edge("aa", "x", "notify", handle) if own else edge("on", "x", "value", handle)
    return _flow([node("on", "const_value", {"value": "true", "data_type": "boolean"}), node("x", kind, data)], [wire], **alarm_data)


async def _repeat(sheet: Sheet) -> None:
    sheet.backdate(6)
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=sheet.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        await _loop(sheet.manager, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(_ACTIONS))
async def test_a_repetition_starts_no_action_in_another_branch(monkeypatch, kind):
    done = _record_actions(monkeypatch)
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, _flow_with_other_action(kind))
    await sheet.event(ALARM_DP, True)
    before = list(done)
    await _repeat(sheet)
    assert sheet.sent[-2:] == ["Leckage Keller", "Leckage Keller"]  # the repetition itself went out
    assert done == before


@pytest.mark.asyncio
async def test_a_repetition_still_calls_the_api_client_behind_report(monkeypatch):
    done = _record_actions(monkeypatch)
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, _flow_with_other_action("api_client", own=True))
    await sheet.event(ALARM_DP, True)
    await _repeat(sheet)
    assert done == ["api_client", "api_client"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["api_client", "wake_on_lan", "host_check"])
async def test_the_restart_comparison_starts_no_action_in_another_branch(monkeypatch, kind):
    done = _record_actions(monkeypatch)
    before = Sheet({ALARM_DP: False, ACK_DP: False}, _flow_with_other_action(kind))
    await before.event(ALARM_DP, True)
    assert kind in done  # an event run does start the other branch
    after = _restarted(before, {ALARM_DP: True, ACK_DP: False})
    done.clear()
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=after.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        await _loop(after.manager, 1)
    assert after.state["active"] is True and after.sent == []
    assert done == []


def _cron_flow(**alarm_data) -> FlowData:
    flow = _flow([node("cron", "timer_cron", {"cron": "0 12 * * *"})], [edge("cron", "aa", "trigger", "alarm")], **alarm_data)
    flow.edges.pop(0)  # the alarm comes from the Trigger only
    return flow


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expressions", "result", "reopened"),
    [
        (["in1 + in2 - in2"], 1, False),
        (["in1 + in2", "x - in2"], 1, False),
        (["round(in1 + in2 / 10)"], 1, False),
        (["in1 + in2 / 10", "round(x)"], 1, False),
        (["round(in1 + in2 / 2)"], 2, True),
        (["round(in1 + 0.1) if in2 else round(in1)"], 1, False),
        (["round(in1 + in2) if in2 else round(in1 + 1)"], 2, False),
        (["round(in1 + 1) if not in2 else round(in1 + in2)"], 2, False),
        (["in2", "round(in1 + x) if in2 else round(in1 + 1)"], 2, False),
        (["round(in1 + 0.5) if in2 else round(in1)"], 2, True),
        (["(in1 or in2) if in1 else 0"], 1, True),
        (["math.floor(in1 + in2 / 10)"], 1, False),
        (["in1 + in2"], 2, True),
        (["in1 or in2"], 1, True),
    ],
)
async def test_cancelled_arithmetic_impulse_does_not_reopen_an_acknowledged_alarm(expressions, result, reopened):
    flow = _flow(
        [
            node("cron", "timer_cron"),
            node("rules", "math_rules", {"rules": [{"expression": expression} for expression in expressions]}),
        ],
        [
            edge("ra", "rules", "value", "in1"),
            edge("cron", "rules", "trigger", "in2"),
            edge("rules", "aa", "result", "alarm"),
        ],
    )
    flow.edges.pop(0)  # Replace the direct alarm input with the rules' result.
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)

    assert (await sheet.event(ALARM_DP, True))["aa"]["unacked"] is True
    assert (await sheet.event(ACK_DP, True))["aa"]["unacked"] is False
    output = await sheet.run({"cron": {"trigger": True}})

    assert output["rules"]["result"] == result
    assert output["aa"]["unacked"] is reopened
    assert len(sheet.sent) == (2 if reopened else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expressions", "branch_source", "fire_triggers", "reopened"),
    [
        (["(round(in1) or in3) if in2 else round(in1)"], "alarm", ["select"], False),
        (["(round(in1) or in3) if in2 else round(in1)"], "alarm", ["alarm"], False),
        (["(round(in1) or in3) if in2 else round(in1)"], "alarm", ["select", "alarm"], True),
        (["(round(in1) or in3) if in2 and pi else round(in1)"], "alarm", ["select", "alarm"], True),
        (["(round(in1) or in3) if in2 and (in2 or min(in2)) else round(in1)"], "alarm", ["select", "alarm"], True),
        (["(round(in1 + in2) or in3) if in2 else round(in1 + 1)"], "alarm", ["select"], False),
        (["(round(in1 + in2) or in3) if in2 else round(in1 + 1)"], "alarm", ["select", "alarm"], True),
        (["round(in1 + in3) if in2 else round(in1 + 1)"], "select", ["select"], False),
        (["in2", "(round(in1) or in3) if x else round(in1)"], "alarm", ["select", "alarm"], True),
        (["in3", "(round(in1) or x) if in2 else round(in1)"], "alarm", ["select", "alarm"], True),
        (["(round(in1) or not in3) if in2 else round(in1)"], "xor", ["select", "alarm"], True),
        (["in2 + 0 * in3", "(round(in1) or in3) if x else round(in1)"], "alarm", ["select", "alarm"], True),
        (["1 / (1 - in2 + in3)", "(round(in1) or in3) if x and in2 else round(in1)"], "alarm", ["select", "alarm"], False),
    ],
)
async def test_only_an_independent_pulse_reopens_an_alarm_when_the_branch_switches(expressions, branch_source, fire_triggers, reopened):
    extra_nodes, extra_edges = [], []
    selector = edge("select", "m", "trigger", "in2")
    branch = edge(branch_source, "m", "trigger", "in3")
    if branch_source == "xor":
        # The selector sees the same pulse via two wires. The branch input
        # also sees that pulse, combined with the independent alarm pulse.
        extra_nodes = [node("idle", "timer_cron"), node("or", "or", {"input_count": 3}), node("xor", "xor")]
        extra_edges = [
            edge("select", "or", "trigger", "in1"),
            edge("select", "or", "trigger", "in2"),
            edge("idle", "or", "trigger", "in3"),
            edge("select", "xor", "trigger", "in1"),
            edge("alarm", "xor", "trigger", "in2"),
        ]
        selector = edge("or", "m", "out", "in2")
        branch = edge("xor", "m", "out", "in3")
    flow = _flow(
        [
            node("select", "timer_cron"),
            node("alarm", "timer_cron"),
            node("m", "math_rules", {"input_count": 3, "rules": [{"expression": e} for e in expressions]}),
            *extra_nodes,
        ],
        [
            edge("ra", "m", "value", "in1"),
            selector,
            branch,
            edge("m", "aa", "result", "alarm"),
            *extra_edges,
        ],
    )
    flow.edges.pop(0)
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    before = await sheet.event(ALARM_DP, True)
    ack = await sheet.event(ACK_DP, True)
    assert ack["aa"]["unacked"] is False and len(sheet.sent) == 1

    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=sheet.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        out, _ = await sheet.manager.execute_graph_debug(GRAPH, fire_triggers=fire_triggers)

    assert out["m"]["result"] == before["m"]["result"]
    assert out["aa"]["unacked"] is reopened
    assert len(sheet.sent) == (2 if reopened else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(("selector", "alarm"), [("a-selector", "z-alarm"), ("z-selector", "a-alarm")])
@pytest.mark.parametrize(
    ("both_fire", "extra_count", "branch_uses_alarm", "reopened"),
    [(False, 0, True, False), (True, 0, True, True), (True, 1, True, True), (True, 8, True, True), (True, 8, False, False)],
)
async def test_redundant_selector_preserves_an_independent_alarm_pulse_regardless_of_ids(
    selector, alarm, both_fire, extra_count, branch_uses_alarm, reopened
):
    extras = [f"extra-{i}" for i in range(extra_count)]
    extra_inputs = [f"in{i}" for i in range(4, 4 + extra_count)]
    condition = " or ".join(["in2", "in3", *extra_inputs])
    if extra_count == 1:
        # The two branch pulses can rest together while the selector
        # keeps the branch open. Removing just one would close it.
        condition = "in2 and (in3 == in4)"
    neutral = " + ".join(["in2", *extra_inputs])
    active = f"round(in1 + 0 * ({neutral})) or in3" if branch_uses_alarm else f"round(in1 + 0 * ({neutral} + in3))"
    expression = f"({active}) if ({condition}) else round(in1)"
    flow = _flow(
        [
            *(node(trigger, "timer_cron") for trigger in (selector, alarm, *extras)),
            node("m", "math_rules", {"input_count": 3 + extra_count, "rules": [{"expression": expression}]}),
        ],
        [
            edge("ra", "m", "value", "in1"),
            edge(selector, "m", "trigger", "in2"),
            edge(alarm, "m", "trigger", "in3"),
            *(edge(trigger, "m", "trigger", port) for trigger, port in zip(extras, extra_inputs, strict=True)),
            edge("m", "aa", "result", "alarm"),
        ],
    )
    flow.edges.pop(0)
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    before = await sheet.event(ALARM_DP, True)
    ack = await sheet.event(ACK_DP, True)
    assert ack["aa"]["unacked"] is False and len(sheet.sent) == 1

    firing = [selector, alarm, *extras] if both_fire else [selector]
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=sheet.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        out, _ = await sheet.manager.execute_graph_debug(GRAPH, fire_triggers=firing)

    assert out["m"]["result"] == before["m"]["result"] == 1
    assert out["aa"]["unacked"] is reopened
    assert len(sheet.sent) == (2 if reopened else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("selector_ids", [("a-1", "a-2"), ("z-1", "z-2")], ids=["selectors-first", "selectors-last"])
@pytest.mark.parametrize(
    ("source_count", "selector_kind"),
    [(9, "boolean"), (10, "boolean"), (10, "arithmetic"), (10, "guarded"), (19, "boolean")],
)
@pytest.mark.parametrize(
    ("firing", "reopened"),
    [
        pytest.param(slice(2), False, id="first-selector-group-only"),
        pytest.param(slice(2, None), False, id="second-selector-group-only"),
        pytest.param(slice(None), True, id="both-selector-groups"),
    ],
)
async def test_many_pulse_sources_can_reopen_an_alarm_through_a_redundant_selector(selector_ids, source_count, selector_kind, firing, reopened):
    trigger_ids = [*selector_ids, *(f"m-{i}" for i in range(source_count - 2))]
    inputs = [f"in{i}" for i in range(2, source_count + 2)]
    first, second = inputs[:2], inputs[2:]
    expressions = []
    if selector_kind == "arithmetic":
        selector = f"min({', '.join(first)}) + min({', '.join(second)})"
    else:
        selector = f"({' and '.join(first)}) or ({' and '.join(second)})"
    fire_triggers = trigger_ids[firing]
    if selector_kind == "guarded":
        # The first group's minimal Boolean mask selects the branch but
        # leaves rule 1 undefined. Retaining in6 as well makes it usable.
        expressions.append("1 / (1 - in2 + in6)")
        if trigger_ids[4] not in fire_triggers:
            fire_triggers.append(trigger_ids[4])
    # Each group can select the same branch. With the first group held
    # active, both in4 and in5 must rest together for rounding to reveal
    # the independent alarm impulse. Mention all trigger inputs on both
    # sides of the replay without letting the others affect the result.
    neutral = " + ".join(inputs)
    expression = f"(round(in1 + 0 * ({neutral})) or round((in4 + in5) / 2 + 0.1)) if ({selector}) else round(in1)"
    expressions.append(expression)
    sheet = _sheet_without(
        [
            *(node(trigger, "timer_cron") for trigger in trigger_ids),
            node("m", "math_rules", {"input_count": source_count + 1, "rules": [{"expression": expr} for expr in expressions]}),
        ],
        [
            edge("ra", "m", "value", "in1"),
            *(edge(trigger, "m", "trigger", port) for trigger, port in zip(trigger_ids, inputs, strict=True)),
            edge("m", "aa", "result", "alarm"),
        ],
        {("ra", "aa")},
    )
    before = await sheet.event(ALARM_DP, True)
    ack = await sheet.event(ACK_DP, True)
    assert ack["aa"]["unacked"] is False and len(sheet.sent) == 1

    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=sheet.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        out, _ = await sheet.manager.execute_graph_debug(GRAPH, fire_triggers=fire_triggers)

    assert out["m"]["result"] == before["m"]["result"] == 1
    assert out["aa"]["unacked"] is reopened
    assert len(sheet.sent) == (2 if reopened else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("both_fire", [False, True])
@pytest.mark.parametrize("relay", ["or", "not"])
async def test_redundant_selector_replays_combined_and_falling_inputs(relay, both_fire):
    wires = [
        edge("ra", "m", "value", "in1"),
        edge("relay", "m", "out", "in2"),
        edge("alarm", "m", "trigger", "in3"),
        edge("m", "aa", "result", "alarm"),
    ]
    if relay == "or":
        # Two origins reach the same selector input.
        wires.extend([edge("select", "relay", "trigger", "in1"), edge("alarm", "relay", "trigger", "in2")])
        expression = "(round(in1 + 0 * in2) or in3) if in2 else round(in1)"
    else:
        # The same impulse makes one selector input fall and another rise.
        wires.extend([edge("alarm", "relay", "trigger", "in1"), edge("select", "m", "trigger", "in4")])
        expression = "(round(in1 + 0 * (in2 + in4)) or in3) if ((in2 and in4) or in3) else round(in1)"
    sheet = _sheet_without(
        [
            node("select", "timer_cron"),
            node("alarm", "timer_cron"),
            node("relay", relay),
            node("m", "math_rules", {"input_count": 4, "rules": [{"expression": expression}]}),
        ],
        wires,
        {("ra", "aa")},
    )
    before = await sheet.event(ALARM_DP, True)
    ack = await sheet.event(ACK_DP, True)
    assert ack["aa"]["unacked"] is False and len(sheet.sent) == 1

    firing = ("select", "alarm") if both_fire else ("select",)
    out = await sheet.run({trigger: {"trigger": True} for trigger in firing})
    assert out["m"]["result"] == before["m"]["result"] == 1
    assert out["aa"]["unacked"] is both_fire
    assert len(sheet.sent) == (2 if both_fire else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("selector_prefix", ["a", "z"], ids=["selectors-first", "selectors-last"])
@pytest.mark.parametrize(
    ("selector_kind", "both_fire"),
    [("single", False), ("redundant", False), ("redundant", True), ("generic", True), ("negative", True)],
)
async def test_alarm_search_with_nineteen_sources_keeps_the_event_loop_responsive(selector_prefix, selector_kind, both_fire):
    split = 2 if selector_kind in {"generic", "negative"} else 12
    level = -1 if selector_kind == "negative" else 1
    inputs = [f"in{i}" for i in range(2, 21)]
    trigger_ids = [*(f"{selector_prefix}-{i}" for i in range(split)), *(f"m-{i}" for i in range(19 - split))]
    neutral = " + ".join(inputs)
    if selector_kind == "single":
        condition = f"min({', '.join(inputs)})"
        active = f"round(in1 + 0 * ({neutral}))"
        firing = trigger_ids
    else:
        left, right = ", ".join(inputs[:split]), ", ".join(inputs[split:])
        condition = f"(min({left}) + min({right}))"
        if selector_kind == "generic":
            condition += " > 0"
        elif selector_kind == "negative":
            # min(-1, 0) stays truthy. Treating it as an AND would miss the
            # independent impulse when either selector group opens the branch.
            condition += " and min(in1, in2)"
        first_alarm, second_alarm = inputs[split : split + 2]
        active = f"(round(in1 + 0 * ({neutral})) or round(({first_alarm} + {second_alarm}) / 2 + 0.1))"
        firing = trigger_ids if both_fire else trigger_ids[:split]
    expr = f"{active} if {condition} else round(in1)"
    sheet = _sheet_without(
        [
            *(node(trigger, "timer_cron") for trigger in trigger_ids),
            node("m", "math_rules", {"input_count": 20, "rules": [{"expression": expr}]}),
        ],
        [
            edge("ra", "m", "value", "in1"),
            *(edge(trigger, "m", "trigger", port) for trigger, port in zip(trigger_ids, inputs, strict=True)),
            edge("m", "aa", "result", "alarm"),
        ],
        {("ra", "aa")},
    )
    assert (await sheet.event(ALARM_DP, level))["aa"]["unacked"] is True
    assert (await sheet.event(ACK_DP, True))["aa"]["unacked"] is False

    loop = asyncio.get_running_loop()
    responsive = []
    replay = GraphExecutor._rules_pass_on

    def check_loop(executor, *args, **kwargs):
        if not responsive:
            # Require an unrelated callback to run while the search is still
            # in flight. This also covers formulas that need general replay.
            callback_ran = Event()
            loop.call_soon_threadsafe(callback_ran.set)
            responsive.append(callback_ran.wait(timeout=1))
        return replay(executor, *args, **kwargs)

    with patch.object(GraphExecutor, "_rules_pass_on", check_loop):
        out = await asyncio.wait_for(sheet.run({trigger: {"trigger": True} for trigger in firing}), timeout=5)

    assert responsive == [True]
    assert out["m"]["result"] == level
    assert out["aa"]["unacked"] is both_fire
    assert len(sheet.sent) == (2 if both_fire else 1)


@pytest.mark.asyncio
async def test_older_worker_correction_preserves_a_new_alarm_and_its_next_acknowledgement():
    sheet = _sheet_without(
        [
            node("rb", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
            node("cf", "change_filter"),
            node("m", "math_rules", {"rules": [{"expression": "in1"}]}),
        ],
        [
            edge("ra", "cf", "value", "in"),
            edge("cf", "m", "changed", "in1"),
            edge("m", "aa", "result", "alarm"),
        ],
        {("ra", "aa")},
    )
    assert (await sheet.event(ALARM_DP, 1))["aa"]["unacked"] is True
    assert (await sheet.event(ACK_DP, True))["aa"]["acked"] is True
    await sheet.event(ACK_DP, False)

    loop = asyncio.get_running_loop()
    loop_thread = get_ident()
    pulse_run = loop.create_future()
    pulse_queued = Event()
    scheduled = Event()
    execute = GraphExecutor.execute

    async def run(overrides):
        return await sheet.manager._execute_graph(GRAPH, "Alarm", sheet.flow, overrides)

    def queue_pulse():
        sheet.values[ALARM_DP] = 2
        pulse_run.set_result(asyncio.create_task(run({"ra": {"value": 2, "changed": True}})))
        # Give the pulse run a chance to wait for the graph's lock before the
        # unrelated run finishes its first executor pass.
        loop.call_soon(pulse_queued.set)

    def overlap(executor, input_overrides=None, **kwargs):
        if "rb" in (input_overrides or {}) and not scheduled.is_set():
            scheduled.set()
            loop.call_soon_threadsafe(queue_pulse)
            if get_ident() != loop_thread:
                assert pulse_queued.wait(timeout=2)
        return execute(executor, input_overrides, **kwargs)

    with (
        patch.object(GraphExecutor, "execute", overlap),
        patch("obs.adapters.registry.get_instance_by_id", return_value=sheet.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        unrelated = asyncio.create_task(run({"rb": {"value": 9, "changed": True}}))
        pulse = await asyncio.wait_for(pulse_run, timeout=3)
        idle, alarm = await asyncio.gather(unrelated, pulse)

    assert idle["aa"]["unacked"] is False
    assert alarm["aa"]["unacked"] is True
    assert sheet.sent == ["Leckage Keller", "Leckage Keller"]
    assert sheet.state["unacked"] is True
    ack = await sheet.event(ACK_DP, True)
    assert ack["aa"]["acked"] is True
    assert ack["aa"]["unacked"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("clear_mode", ["auto", "latching"])
async def test_the_next_trigger_pulse_after_an_acknowledgement_reports_again(clear_mode):
    sheet = Sheet({ACK_DP: False}, _cron_flow(clear_mode=clear_mode, end_message="Ende"))
    await sheet.event(ACK_DP, False)
    await sheet.run({"cron": {"trigger": True}})
    acknowledged = await sheet.event(ACK_DP, True)
    # A pulse holds no level: the acknowledgement ends the episode in both modes.
    assert acknowledged["aa"]["active"] is False and sheet.sent == ["Leckage Keller", "Ende"]
    await sheet.event(ACK_DP, False)
    again = await sheet.run({"cron": {"trigger": True}})
    assert sheet.sent == ["Leckage Keller", "Ende", "Leckage Keller"]
    assert again["aa"]["unacked"] is True and again["aa"]["count"] == 1


@pytest.mark.asyncio
async def test_a_pulse_while_the_alarm_is_open_starts_no_new_episode():
    sheet = Sheet({ACK_DP: False}, _cron_flow(clear_mode="auto"))
    await sheet.run({"cron": {"trigger": True}})
    await sheet.run({"cron": {"trigger": True}})
    assert sheet.sent == ["Leckage Keller"] and sheet.state["count"] == 1


@pytest.mark.parametrize(
    ("nodes", "edges", "fired_outputs", "expected"),
    [
        # A Trigger beside a Read Object: no impulse input only, fired when it is true.
        (
            [node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("cron", "timer_cron", {}), node("or", "or", {})],
            [edge("ra", "or", "value", "in1"), edge("cron", "or", "trigger", "in2"), edge("or", "aa", "out", "alarm")],
            {"cron": {"trigger": True}, "or": {"out": True}},
            (False, True),
        ),
        # A fired Trigger that an AND stops on its way has not reached the input ...
        (
            [node("cron", "timer_cron", {}), node("and", "and", {}), node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("or", "or", {})],
            [
                edge("cron", "and", "trigger", "in1"),
                edge("and", "or", "out", "in2"),
                edge("ra", "or", "value", "in1"),
                edge("or", "aa", "out", "alarm"),
            ],
            {"cron": {"trigger": True}, "and": {"out": False}, "or": {"out": True}},
            (False, False),
        ),
        # ... one that gets through has.
        (
            [node("cron", "timer_cron", {}), node("and", "and", {}), node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("or", "or", {})],
            [
                edge("cron", "and", "trigger", "in1"),
                edge("and", "or", "out", "in2"),
                edge("ra", "or", "value", "in1"),
                edge("or", "aa", "out", "alarm"),
            ],
            {"cron": {"trigger": True}, "and": {"out": True}, "or": {"out": True}},
            (False, True),
        ),
        # Two NOTs hand a fired impulse on again (review round 10 of #1591) ...
        (
            [node("cron", "timer_cron", {}), node("n1", "not", {}), node("n2", "not", {})],
            [edge("cron", "n1", "trigger", "in1"), edge("n1", "n2", "out", "in1"), edge("n2", "aa", "out", "alarm")],
            {"cron": {"trigger": True}, "n1": {"out": False}, "n2": {"out": True}},
            (True, True),
        ),
        # ... one NOT turns it into a dip, no new alarm ...
        (
            [node("cron", "timer_cron", {}), node("n1", "not", {})],
            [edge("cron", "n1", "trigger", "in1"), edge("n1", "aa", "out", "alarm")],
            {"cron": {"trigger": True}, "n1": {"out": False}},
            (True, False),
        ),
        # ... and so do a gate's negated input and its negated output, which cancel out.
        (
            [
                node("cron", "timer_cron", {}),
                node("on", "const_value", {"value": "true", "data_type": "bool"}),
                node("and", "and", {"negate_in1": True, "negate_out": True}),
            ],
            [edge("cron", "and", "trigger", "in1"), edge("on", "and", "value", "in2"), edge("and", "aa", "out", "alarm")],
            {"cron": {"trigger": True}, "on": {"value": True}, "and": {"out": True}},
            (False, True),
        ),
        (
            [
                node("cron", "timer_cron", {}),
                node("on", "const_value", {"value": "true", "data_type": "bool"}),
                node("and", "and", {"negate_in1": True}),
            ],
            [edge("cron", "and", "trigger", "in1"), edge("on", "and", "value", "in2"), edge("and", "aa", "out", "alarm")],
            {"cron": {"trigger": True}, "on": {"value": True}, "and": {"out": False}},
            (False, False),
        ),
        # A closed AND between two NOTs stops the impulse, beside an object that is true (round 11) ...
        (
            [
                node("cron", "timer_cron", {}),
                node("n1", "not", {}),
                node("gate", "and", {}),
                node("off", "const_value", {"value": "false", "data_type": "bool"}),
                node("n2", "not", {}),
                node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}),
                node("comb", "and", {}),
            ],
            [
                edge("cron", "n1", "trigger", "in1"),
                edge("n1", "gate", "out", "in1"),
                edge("off", "gate", "value", "in2"),
                edge("gate", "n2", "out", "in1"),
                edge("n2", "comb", "out", "in1"),
                edge("ra", "comb", "value", "in2"),
                edge("comb", "aa", "out", "alarm"),
            ],
            {
                "cron": {"trigger": True},
                "n1": {"out": False},
                "off": {"value": False},
                "gate": {"out": False},
                "n2": {"out": True},
                "ra": {"value": True},
                "comb": {"out": True},
            },
            (False, False),
        ),
        # ... two XORs, each beside a true, hand it on ...
        (
            [
                node("cron", "timer_cron", {}),
                node("on", "const_value", {"value": "true", "data_type": "bool"}),
                node("x1", "xor", {}),
                node("x2", "xor", {}),
            ],
            [
                edge("cron", "x1", "trigger", "in1"),
                edge("on", "x1", "value", "in2"),
                edge("x1", "x2", "out", "in1"),
                edge("on", "x2", "value", "in2"),
                edge("x2", "aa", "out", "alarm"),
            ],
            {"cron": {"trigger": True}, "on": {"value": True}, "x1": {"out": False}, "x2": {"out": True}},
            (False, True),
        ),
        # ... a block with a state between them counts by its output being true ...
        (
            [node("cron", "timer_cron", {}), node("g", "gate", {})],
            [edge("cron", "g", "trigger", "in"), edge("g", "aa", "out", "alarm")],
            {"cron": {"trigger": True}, "g": {"out": True}},
            (True, True),
        ),
        (
            [node("cron", "timer_cron", {}), node("g", "gate", {}), node("n1", "not", {})],
            [edge("cron", "g", "trigger", "in"), edge("g", "n1", "out", "in1"), edge("n1", "aa", "out", "alarm")],
            {"cron": {"trigger": True}, "g": {"out": False}, "n1": {"out": True}},
            (True, False),
        ),
        # ... a loop ends ...
        (
            [node("cron", "timer_cron", {}), node("o1", "or", {}), node("o2", "or", {})],
            [
                edge("o2", "o1", "out", "in1"),
                edge("cron", "o1", "trigger", "in2"),
                edge("o1", "o2", "out", "in1"),
                edge("o1", "aa", "out", "alarm"),
            ],
            {"cron": {"trigger": True}, "o1": {"out": True}, "o2": {"out": True}},
            (True, True),
        ),
        # ... and an edge from a block that no longer exists carries nothing.
        ([], [edge("ghost", "aa", "out", "alarm")], {"ghost": {"out": True}}, (False, False)),
        # An alarm's acknowledgement and a countdown's end are impulses as well (review round 15).
        ([node("up", "alarm_ack", {})], [edge("up", "aa", "acked", "alarm")], {"up": {"acked": True}}, (True, True)),
        (
            [node("cd", "countdown", {}), node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("or", "or", {})],
            [edge("cd", "or", "finished", "in1"), edge("ra", "or", "value", "in2"), edge("or", "aa", "out", "alarm")],
            {"cd": {"finished": True}, "ra": {"value": True}, "or": {"out": True}},
            (False, True),
        ),
        (
            [node("cd", "countdown", {})],
            [edge("cd", "aa", "aborted", "alarm")],
            {"cd": {"aborted": True}},
            (True, True),
        ),
        # ... and an idle Trigger has not fired.
        (
            [node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("cron", "timer_cron", {}), node("or", "or", {})],
            [edge("ra", "or", "value", "in1"), edge("cron", "or", "trigger", "in2"), edge("or", "aa", "out", "alarm")],
            {"cron": {"trigger": False}},
            (False, False),
        ),
        # Impulses only, also behind another block and on two paths.
        (
            [node("ed", "edge_detect", {}), node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("or", "or", {}), node("not", "not", {})],
            [
                edge("ed", "or", "rising", "in1"),
                edge("ra", "or", "changed", "in2"),
                edge("or", "not", "out", "in"),
                edge("not", "aa", "out", "alarm"),
            ],
            None,
            (True, False),
        ),
        # A level that the port type calls a trigger, e.g. "Tagsüber", is none.
        ([node("sun", "astro_sun", {})], [edge("sun", "aa", "is_day", "alarm")], None, (False, False)),
        # A Read Object reached twice: no impulse, and the loop ends.
        (
            [node("ra", "datapoint_read", {"datapoint_id": ALARM_DP}), node("and", "and", {})],
            [edge("ra", "and", "value", "in1"), edge("ra", "and", "value", "in2"), edge("and", "aa", "out", "alarm")],
            None,
            (False, False),
        ),
        # Only the alarm input counts; an unwired one is fed by nothing.
        ([node("cron", "timer_cron", {})], [edge("cron", "aa", "trigger", "ack")], None, (False, False)),
    ],
)
def test_the_alarm_input_knows_its_impulses(nodes, edges, fired_outputs, expected):
    assert GraphExecutor(_level_flow(nodes, edges), {})._alarm_pulse_input("aa", fired_outputs) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("with_cron", [False, True])
async def test_an_object_level_beside_a_trigger_still_ends_its_auto_alarm(with_cron):
    nodes = [node("or", "or"), *([node("cron", "timer_cron", {"cron": "0 12 * * *"})] if with_cron else [])]
    edges = [edge("ra", "or", "value", "in1"), *([edge("cron", "or", "trigger", "in2")] if with_cron else []), edge("or", "aa", "out", "alarm")]
    flow = _flow(nodes, edges, clear_mode="auto", end_message="Ende")
    flow.edges.pop(0)  # the alarm comes through the OR only
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    await sheet.event(ALARM_DP, False)
    await sheet.event(ALARM_DP, True)
    cleared = await sheet.event(ALARM_DP, False)
    assert (cleared["aa"]["active"], cleared["aa"]["unacked"]) == (False, False)
    assert sheet.sent == ["Leckage Keller", "Ende"]


@pytest.mark.asyncio
async def test_a_trigger_beside_an_object_level_reports_after_each_acknowledgement():
    nodes = [node("or", "or"), node("cron", "timer_cron", {"cron": "0 12 * * *"})]
    edges = [edge("ra", "or", "value", "in1"), edge("cron", "or", "trigger", "in2"), edge("or", "aa", "out", "alarm")]
    flow = _flow(nodes, edges, clear_mode="auto")
    flow.edges.pop(0)
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    await sheet.event(ALARM_DP, False)
    await sheet.event(ACK_DP, False)
    await sheet.run({"cron": {"trigger": True}})
    acknowledged = await sheet.event(ACK_DP, True)
    assert acknowledged["aa"]["active"] is False  # the object level is false: the alarm ends
    await sheet.event(ACK_DP, False)
    await sheet.run({"cron": {"trigger": True}})
    assert sheet.sent == ["Leckage Keller", "Leckage Keller"]


@pytest.mark.asyncio
@pytest.mark.parametrize("allow_cron", [False, True])
async def test_a_trigger_pulse_stopped_by_an_and_does_not_reopen_an_acknowledged_alarm(allow_cron):
    """Only a pulse that gets through to the alarm input starts a new alarm (review round 9 of #1591)."""
    flow = _flow(
        [
            node("cron", "timer_cron", {"cron": "0 12 * * *"}),
            node("enabled", "const_value", {"value": str(allow_cron).lower(), "data_type": "boolean"}),
            node("and", "and"),
            node("or", "or"),
        ],
        [
            edge("cron", "and", "trigger", "in1"),
            edge("enabled", "and", "value", "in2"),
            edge("and", "or", "out", "in2"),
            edge("ra", "or", "value", "in1"),
            edge("or", "aa", "out", "alarm"),
        ],
    )
    flow.edges[:] = [e for e in flow.edges if not (e.source == "ra" and e.target == "aa")]
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    await sheet.event(ALARM_DP, False)
    await sheet.event(ALARM_DP, True)
    done = await sheet.event(ACK_DP, True)
    assert (done["aa"]["acked"], done["aa"]["unacked"], sheet.sent) == (True, False, ["Leckage Keller"])

    out = await sheet.run(_cron_fire_overrides(["cron"]))
    assert (out["and"]["out"], out["or"]["out"]) == (allow_cron, True)
    assert (out["aa"]["unacked"], sheet.sent) == (allow_cron, ["Leckage Keller"] * (2 if allow_cron else 1))


@pytest.mark.asyncio
@pytest.mark.parametrize("inverted", [False, True])
async def test_a_trigger_pulse_through_two_nots_reopens_an_acknowledged_alarm(inverted):
    """Two NOTs in a row hand a pulse on to the alarm input (review round 10 of #1591)."""
    flow = _flow(
        [
            node("cron", "timer_cron", {"cron": "0 12 * * *"}),
            node("or", "or"),
            *([node("inhibit", "not"), node("permitted", "not")] if inverted else []),
        ],
        [
            edge("ra", "or", "value", "in1"),
            *(
                [edge("cron", "inhibit", "trigger", "in1"), edge("inhibit", "permitted", "out", "in1"), edge("permitted", "or", "out", "in2")]
                if inverted
                else [edge("cron", "or", "trigger", "in2")]
            ),
            edge("or", "aa", "out", "alarm"),
        ],
    )
    flow.edges[:] = [e for e in flow.edges if not (e.source == "ra" and e.target == "aa")]
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    await sheet.event(ALARM_DP, False)
    pulse = _cron_fire_overrides(["cron"])
    first = await sheet.run(pulse)
    assert (first["or"]["out"], sheet.sent) == (True, ["Leckage Keller"])
    acknowledged = await sheet.event(ACK_DP, True)
    assert (acknowledged["or"]["out"], acknowledged["aa"]["acked"]) == (False, True)

    second = await sheet.run(pulse)
    assert (second["or"]["out"], second["aa"]["unacked"], sheet.sent) == (True, True, ["Leckage Keller"] * 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["blocked_and", "direct", "two_xor"])
async def test_only_an_impulse_that_gets_through_reopens_an_acknowledged_alarm(route):
    """A closed AND between two NOTs stops it, two XORs hand it on (review round 11 of #1591)."""
    on = node("on", "const_value", {"value": "true", "data_type": "bool"})
    nodes = [node("cron", "timer_cron", {"cron": "0 12 * * *"})]
    if route == "blocked_and":
        nodes += [
            node("invert", "not"),
            node("gate", "and"),
            node("restore", "not"),
            node("off", "const_value", {"value": "false", "data_type": "bool"}),
            node("combine", "and"),
        ]
        edges = [
            edge("cron", "invert", "trigger", "in1"),
            edge("invert", "gate", "out", "in1"),
            edge("off", "gate", "value", "in2"),
            edge("gate", "restore", "out", "in1"),
            edge("restore", "combine", "out", "in1"),
        ]
    elif route == "two_xor":
        nodes += [node("combine", "or"), node("x1", "xor"), node("x2", "xor"), on]
        edges = [
            edge("cron", "x1", "trigger", "in1"),
            edge("on", "x1", "value", "in2"),
            edge("x1", "x2", "out", "in1"),
            edge("on", "x2", "value", "in2"),
            edge("x2", "combine", "out", "in1"),
        ]
    else:
        nodes += [node("combine", "or")]
        edges = [edge("cron", "combine", "trigger", "in1")]
    edges += [edge("ra", "combine", "value", "in2"), edge("combine", "aa", "out", "alarm")]
    flow = _flow(nodes, edges)
    flow.edges[:] = [e for e in flow.edges if (e.source, e.target) != ("ra", "aa")]
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    await sheet.event(ALARM_DP, False)
    pulse = _cron_fire_overrides(["cron"])
    if route == "blocked_and":
        await sheet.event(ALARM_DP, True)
    else:
        await sheet.run(pulse)
    acknowledged = await sheet.event(ACK_DP, True)
    assert (acknowledged["aa"]["acked"], len(sheet.sent)) == (True, 1)

    result = await sheet.run(pulse)
    assert result["combine"]["out"] is True
    reported = route != "blocked_and"
    assert (result["aa"]["unacked"], len(sheet.sent)) == (reported, 2 if reported else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("gate_open", [False, True])
async def test_a_gate_hands_on_an_impulse_only_while_it_is_open(gate_open):
    """A closed Gate holds its value with and without the impulse (review round 12 of #1591)."""
    if gate_open:
        nodes = [
            node("cron", "timer_cron", {"cron": "0 12 * * *"}),
            node("on", "const_value", {"value": "true", "data_type": "bool"}),
            node("gate", "gate", {"closed_behavior": "retain"}),
            node("combine", "or"),
        ]
        edges = [
            edge("cron", "gate", "trigger", "in"),
            edge("on", "gate", "value", "enable"),
            edge("gate", "combine", "out", "in1"),
            edge("ra", "combine", "value", "in2"),
        ]
    else:
        nodes = [
            node("cron", "timer_cron", {"cron": "0 12 * * *"}),
            node("invert", "not"),
            node("gate", "gate", {"closed_behavior": "retain", "negate_enable": True}),
            node("combine", "and"),
        ]
        edges = [
            edge("cron", "invert", "trigger", "in1"),
            edge("invert", "gate", "out", "in"),
            edge("ra", "gate", "value", "enable"),
            edge("gate", "combine", "out", "in1"),
            edge("ra", "combine", "value", "in2"),
        ]
    flow = _flow(nodes, [*edges, edge("combine", "aa", "out", "alarm")])
    flow.edges[:] = [e for e in flow.edges if (e.source, e.target) != ("ra", "aa")]
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    await sheet.event(ALARM_DP, False)
    await sheet.event(ALARM_DP, True)
    acknowledged = await sheet.event(ACK_DP, True)
    assert (acknowledged["aa"]["acked"], len(sheet.sent)) == (True, 1)

    result = await sheet.run(_cron_fire_overrides(["cron"]))
    assert (result["gate"]["out"], result["combine"]["out"]) == (True, True)
    assert result["aa"]["unacked"] is gate_open
    if gate_open:
        assert len(sheet.sent) == 2
    else:
        # Nor does the repetition that a reopened alarm would send.
        sheet.backdate(6)
        await sheet.run(TICK)
        assert len(sheet.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("gate_open", [False, True])
async def test_a_gate_passes_on_what_its_data_input_carries_only_while_open(gate_open):
    """Closed, a Gate keeps an impulse at its data input from the alarm; open, it passes on one
    that an OR beside a true object carries (review round 13 of #1591)."""
    flow = _flow(
        [
            node("cron", "timer_cron", {"cron": "0 12 * * *"}),
            node("either", "or"),
            node("enabled", "const_value", {"value": str(gate_open).lower(), "data_type": "bool"}),
            node("gate", "gate", {"closed_behavior": "retain"}),
        ],
        [
            edge("cron", "either", "trigger", "in1"),
            edge("ra", "either", "value", "in2"),
            edge("either", "gate", "out", "in"),
            edge("enabled", "gate", "value", "enable"),
            edge("gate", "aa", "out", "alarm"),
        ],
    )
    flow.edges[:] = [e for e in flow.edges if (e.source, e.target) != ("ra", "aa")]
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    if not gate_open:
        # Let the Gate hold a true while it is still open, then close it.
        flow.nodes[[n.id for n in flow.nodes].index("enabled")].data["value"] = "true"
    await sheet.event(ALARM_DP, False)
    await sheet.event(ALARM_DP, True)
    flow.nodes[[n.id for n in flow.nodes].index("enabled")].data["value"] = str(gate_open).lower()
    acknowledged = await sheet.event(ACK_DP, True)
    assert (acknowledged["gate"]["out"], acknowledged["aa"]["acked"], len(sheet.sent)) == (True, True, 1)

    result = await sheet.run(_cron_fire_overrides(["cron"]))
    assert (result["either"]["out"], result["gate"]["out"]) == (True, True)
    assert (result["aa"]["unacked"], len(sheet.sent)) == (gate_open, 2 if gate_open else 1)


@pytest.mark.asyncio
async def test_a_closed_gate_stops_a_direct_impulse_at_its_data_input():
    """Review round 13 of #1591: Cron straight into a closed Gate that holds a true."""
    flow = _flow(
        [
            node("cron", "timer_cron", {"cron": "0 12 * * *"}),
            node("gate", "gate", {"closed_behavior": "retain", "negate_enable": True}),
            node("combine", "and"),
        ],
        [
            edge("cron", "gate", "trigger", "in"),
            edge("ra", "gate", "value", "enable"),
            edge("gate", "combine", "out", "in1"),
            edge("ra", "combine", "value", "in2"),
            edge("combine", "aa", "out", "alarm"),
        ],
    )
    flow.edges[:] = [e for e in flow.edges if (e.source, e.target) != ("ra", "aa")]
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    pulse = _cron_fire_overrides(["cron"])
    warm = await sheet.run(pulse)
    assert (warm["gate"]["out"], warm["combine"]["out"], sheet.sent) == (True, False, [])
    alarm = await sheet.event(ALARM_DP, True)
    assert (alarm["gate"]["out"], alarm["aa"]["unacked"], len(sheet.sent)) == (True, True, 1)
    acknowledged = await sheet.event(ACK_DP, True)
    assert (acknowledged["aa"]["acked"], acknowledged["aa"]["unacked"]) == (True, False)

    result = await sheet.run(pulse)
    assert (result["gate"]["out"], result["combine"]["out"], result["aa"]["unacked"]) == (True, True, False)
    sheet.backdate(6)
    await sheet.run(TICK)
    assert len(sheet.sent) == 1


# ── Review round 14 of #1591 ───────────────────────────────────────────────
# A Memory is a tick boundary, an independent impulse acknowledges beside a held
# object, an alarm's report is an impulse, and the run of an alarm's clock does
# not fetch a calendar outside its branch.


def _sheet_without(nodes, edges, removed):
    flow = _flow(nodes, edges)
    flow.edges[:] = [e for e in flow.edges if (e.source, e.target) not in removed]
    return Sheet({ALARM_DP: False, ACK_DP: False}, flow)


def _noon_cron():
    return node("cron", "timer_cron", {"cron": "0 12 * * *"})


async def _alarm_clock_run(sheet):
    with (
        patch("obs.adapters.registry.get_instance_by_id", return_value=sheet.adapter),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        await sheet.manager._alarm_ack_run(GRAPH, "aa", "Alarm", sheet.flow)


@pytest.mark.asyncio
async def test_memory_does_not_pass_an_impulse_within_the_same_run():
    sheet = _sheet_without(
        [_noon_cron(), node("inv", "not"), node("mem", "memory", {"initial_value": "true", "data_type": "bool"}), node("both", "and")],
        [
            edge("cron", "inv", "trigger", "in1"),
            edge("inv", "mem", "out", "in"),
            edge("mem", "both", "out", "in1"),
            edge("ra", "both", "value", "in2"),
            edge("both", "aa", "out", "alarm"),
        ],
        {("ra", "aa")},
    )
    await sheet.event(ALARM_DP, False)
    await sheet.event(ALARM_DP, True)
    assert (await sheet.event(ACK_DP, True))["aa"]["acked"] is True
    result = await sheet.run(_cron_fire_overrides(["cron"]))
    assert (result["inv"]["out"], result["mem"]["out"], result["both"]["out"]) == (False, True, True)
    reopened = result["aa"]["unacked"]
    if reopened:
        sheet.backdate(6)
        await _alarm_clock_run(sheet)
    assert (reopened, len(sheet.sent)) == (False, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [False, True])
async def test_an_independent_pulse_can_acknowledge_beside_a_held_object(held):
    sheet = _sheet_without(
        [_noon_cron(), node("either", "or")],
        [edge("rq", "either", "value", "in1"), edge("cron", "either", "trigger", "in2"), edge("either", "aa", "out", "ack")],
        {("rq", "aa")},
    )
    await sheet.event(ACK_DP, held)
    assert (await sheet.event(ALARM_DP, True))["aa"]["unacked"] is True
    result = await sheet.run(_cron_fire_overrides(["cron"]))
    assert result["either"]["out"] is True
    if result["aa"]["unacked"]:
        sheet.backdate(6)
        await _alarm_clock_run(sheet)
    assert (result["aa"].get("acked"), result["aa"]["unacked"], len(sheet.sent)) == (True, False, 1)


@pytest.mark.asyncio
async def test_repeated_report_pulse_reopens_a_downstream_alarm():
    sheet = _sheet_without(
        [node("relay", "alarm_ack", {"message": "Eskalation", "interval_min": 5})],
        [
            edge("aa", "relay", "notify", "alarm"),
            edge("rq", "relay", "value", "ack"),
            edge("relay", "notify", "notify", "trigger"),
            edge("relay", "notify", "text", "message"),
        ],
        {("rq", "aa"), ("aa", "notify")},
    )
    await sheet.event(ACK_DP, False)
    assert (await sheet.event(ALARM_DP, True))["relay"]["unacked"] is True
    assert sheet.sent == ["Eskalation"]
    acknowledged = await sheet.event(ACK_DP, True)
    assert (acknowledged["relay"]["acked"], acknowledged["relay"]["unacked"]) == (True, False)
    sheet.backdate(6)
    await _alarm_clock_run(sheet)
    state = sheet.manager._hysteresis[GRAPH]
    assert state["aa"]["count"] == 2
    assert (state["relay"]["unacked"], sheet.sent) == (True, ["Eskalation", "Eskalation"])


@pytest.mark.asyncio
@pytest.mark.parametrize("with_calendar", [False, True])
@pytest.mark.parametrize("with_worker", [False, True])
async def test_an_independent_calendar_cannot_block_the_alarm_scheduler(with_calendar, with_worker):
    url = "https://calendar.example/office.ics"
    calendar = {"url": url, "refresh_interval_min": 60}
    nodes = [node("calendar", "ical", calendar)] if with_calendar else []
    wires = []
    removed = set()
    if with_worker:
        nodes.append(node("m", "math_rules", {"rules": [{"expression": "in1"}]}))
        wires.extend([edge("ra", "m", "value", "in1"), edge("m", "aa", "result", "alarm")])
        removed.add(("ra", "aa"))
    sheet = _sheet_without(nodes, wires, removed)
    cache = {
        "_ical_last_attempt_url": url,
        "_ical_last_attempt_limit": _ical_payload_limit_bytes(calendar),
        "_ical_last_attempt_ts": datetime.now(UTC).timestamp(),
    }
    sheet.manager._hysteresis[GRAPH] = {"calendar": cache}
    await sheet.event(ALARM_DP, True)
    assert len(sheet.sent) == 1
    sheet.backdate(6)
    cache["_ical_last_attempt_ts"] = 0
    entered, release = asyncio.Event(), asyncio.Event()
    requests = []

    async def reply(request):
        requests.append((request.method, str(request.url)))
        entered.set()
        await release.wait()
        return httpx.Response(200, content=b"BEGIN:VCALENDAR\nEND:VCALENDAR\n")

    async def inline(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    client = httpx.AsyncClient
    with (
        patch("obs.logic.manager.httpx.AsyncClient", side_effect=lambda **kw: client(transport=httpx.MockTransport(reply), **kw)),
        patch("obs.logic.manager._build_ical_fetch_targets", return_value=([url], {}, {})),
        patch("obs.logic.manager.asyncio.to_thread", side_effect=inline),
    ):
        run = asyncio.create_task(_alarm_clock_run(sheet))
        waiting = asyncio.create_task(entered.wait())
        try:
            done, _ = await asyncio.wait({run, waiting}, timeout=2, return_when=asyncio.FIRST_COMPLETED)
            assert done
            before_release = len(sheet.sent)
        finally:
            release.set()
            waiting.cancel()
            await asyncio.gather(run, waiting, return_exceptions=True)
    assert len(sheet.sent) == 2
    assert (requests, before_release) == ([], 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [False, True])
async def test_acked_output_acknowledges_a_second_alarm(linked):
    """An alarm's "Quittiert" acknowledges the alarm after it (review round 15 of #1591)."""
    acknowledgement = edge("aa", "relay", "acked", "ack") if linked else edge("rq", "relay", "value", "ack")
    flow = _flow(
        [node("relay", "alarm_ack", {"message": "Eskalation", "interval_min": 5})],
        [
            edge("ra", "relay", "value", "alarm"),
            acknowledgement,
            edge("relay", "notify", "notify", "trigger"),
            edge("relay", "notify", "text", "message"),
        ],
    )
    flow.edges[:] = [e for e in flow.edges if (e.source, e.target) != ("aa", "notify")]
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, flow)
    await sheet.event(ACK_DP, False)
    start = await sheet.event(ALARM_DP, True)
    assert (start["aa"]["unacked"], start["relay"]["unacked"], sheet.sent) == (True, True, ["Eskalation"])

    result = await sheet.event(ACK_DP, True)
    assert (result["aa"]["acked"], result["aa"]["unacked"]) == (True, False)
    relay = result["relay"]
    if relay["unacked"]:
        state = sheet.manager._hysteresis[GRAPH]["relay"]
        last = datetime.fromisoformat(state["last_notify"]) - timedelta(minutes=6)
        state.update(last_notify=last.isoformat(), next_due=(last + timedelta(minutes=5)).isoformat())
        await sheet.run({"relay": {"_tick": True}})
    assert (relay.get("acked"), relay["unacked"], sheet.sent) == (True, False, ["Eskalation"])


# ── Review round 8 of #1591 ────────────────────────────────────────────────


def _flow_with_filter(source: str, target: str) -> FlowData:
    return _flow(
        [
            node("sensor", "datapoint_read", {"datapoint_id": source}),
            node("filter", "change_filter"),
            node("writer", "datapoint_write", {"datapoint_id": target}),
        ],
        [edge("sensor", "filter", "value", "in"), edge("filter", "writer", "changed", "trigger"), edge("filter", "writer", "out", "value")],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("repeat_first", [False, True])
async def test_a_repetition_leaves_a_change_in_another_branch_to_its_event(repeat_first):
    source, target = str(uuid.uuid4()), str(uuid.uuid4())
    sheet = Sheet({ALARM_DP: False, ACK_DP: False, source: False}, _flow_with_filter(source, target))
    await sheet.event(ALARM_DP, True)
    assert _written(sheet, target) == [False]
    sheet.manager._event_bus.publish.reset_mock()
    sheet.values[source] = True  # in the registry, its event still to come
    if repeat_first:
        await _repeat(sheet)
        assert sheet.sent == ["Leckage Keller", "Leckage Keller"] and _written(sheet, target) == []
    await sheet.manager._on_value_event(DataValueEvent(datapoint_id=uuid.UUID(source), value=True, quality="good", source_adapter="test"))
    assert _written(sheet, target) == [True]


def _host_flow(target: str, **host) -> FlowData:
    return _flow(
        [
            node("on", "const_value", {"value": "true", "data_type": "boolean"}),
            node("ping", "host_check", {"host": "192.0.2.1", **host}),
            node("and", "and"),
            node("write", "datapoint_write", {"datapoint_id": target}),
        ],
        [
            edge("on", "ping", "value", "trigger"),
            edge("ping", "and", "reachable", "in1"),
            edge("aa", "and", "active", "in2"),
            edge("and", "write", "out", "value"),
        ],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "written"),
    [
        (None, [True]),  # the last result goes on, without a new ping
        ({"count": 3}, [False]),  # it belongs to other settings: no result
        ("trigger", [False]),  # the host check is not triggered: no result either
    ],
)
async def test_a_repetition_passes_on_the_last_host_check_result(monkeypatch, change, written):
    ping = AsyncMock(return_value=(True, 1.0))
    monkeypatch.setattr("obs.logic.manager._ping_host", ping)
    target = str(uuid.uuid4())
    sheet = Sheet({ALARM_DP: False, ACK_DP: False}, _host_flow(target))
    await sheet.event(ALARM_DP, True)
    assert _written(sheet, target) == [True]
    sheet.manager._event_bus.publish.reset_mock()
    if change == "trigger":
        next(n for n in sheet.flow.nodes if n.id == "on").data["value"] = "false"
    elif change is not None:
        next(n for n in sheet.flow.nodes if n.id == "ping").data.update(change)
    await _repeat(sheet)
    assert sheet.sent == ["Leckage Keller", "Leckage Keller"]
    assert ping.await_count == 1
    assert _written(sheet, target) == written


def test_a_scoped_state_brings_over_only_what_the_run_changed():
    kept, replaced, removed, other = {"n": 1}, {"n": 2}, {"n": 3}, {"n": 4}
    live = {"kept": kept, "replaced": replaced, "removed": removed, "outside": other}
    scoped = _ScopedState(live, frozenset({"outside"}))
    scoped.view["outside"]["n"] = 99  # a block outside the scope works on a copy
    scoped.view["replaced"] = {"n": 20}
    scoped.view["added"] = {"n": 5}
    del scoped.view["removed"]
    scoped.view["kept"]["n"] = 10  # shared with the live entry
    live["kept"] = {"n": 11}  # meanwhile replaced by an overlapping run
    scoped.refresh()
    assert scoped.view["kept"] is live["kept"]
    scoped.commit()
    assert live == {"kept": {"n": 11}, "replaced": {"n": 20}, "outside": {"n": 4}, "added": {"n": 5}}
    live["replaced"] = {"n": 21}
    scoped.commit()
    assert live["replaced"] == {"n": 21}
    assert _scoped(live, frozenset()) is None

"""Engine, executor and manager tests for the Countdown block (issue #1165)."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import uuid
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from obs.core.event_bus import DataValueEvent
from obs.logic import countdown as engine
from obs.logic.countdown import CountdownState
from obs.logic.executor import GraphExecutor
from obs.logic.manager import (
    _PERSIST_STATE_VERSION,
    _PERSIST_STATE_VERSION_KEY,
    LogicManager,
    _countdown_now,
    _CountdownRun,
    _event_decides_level,
    _ical_payload_limit_bytes,
)
from obs.logic.models import FlowData
from obs.logic.validation import validate_timer_durations
from tests.unit.conftest import node


class _Clock:
    """A wall clock the tests move by hand."""

    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr("obs.logic.manager._countdown_now", fake)
    monkeypatch.setattr("obs.logic.manager._countdown_wall_offset", lambda: 0.0)
    return fake


@pytest.fixture(autouse=True)
def _no_retry_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("obs.logic.manager._TIMER_RETRY_DELAY_S", 0.0)
    monkeypatch.setattr("obs.logic.manager._TIMER_NEW_CASCADE_S", 0.0)


def _edge(source: str, target: str, source_handle: str, target_handle: str) -> dict:
    return {
        "id": f"{source}.{source_handle}-{target}.{target_handle}",
        "source": source,
        "target": target,
        "sourceHandle": source_handle,
        "targetHandle": target_handle,
    }


def _manager() -> LogicManager:
    registry = MagicMock()
    registry.get.return_value = SimpleNamespace(data_type="UNKNOWN")
    registry.get_value.return_value = None
    manager = LogicManager(AsyncMock(), AsyncMock(), registry)
    manager._event_bus.subscribe = MagicMock()
    manager._event_bus.unsubscribe = MagicMock()
    return manager


TEXT_DP = uuid.uuid4()
FINISHED_DP = uuid.uuid4()
ABORTED_DP = uuid.uuid4()


def _flow(config: dict | None = None, *, seconds: object = 2, extra_nodes: list | None = None, extra_edges: list | None = None) -> FlowData:
    """start/stop/pause Read Objects → Countdown → text, finished and aborted writes."""
    return FlowData.model_validate(
        {
            "nodes": [
                node("start", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("stop", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("pause", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("secs", "const_value", {"value": str(seconds), "data_type": "number"}),
                node("cd", "countdown", config or {}),
                node("w_text", "datapoint_write", {"datapoint_id": str(TEXT_DP)}),
                node("w_fin", "datapoint_write", {"datapoint_id": str(FINISHED_DP)}),
                node("w_abort", "datapoint_write", {"datapoint_id": str(ABORTED_DP)}),
                *(extra_nodes or []),
            ],
            "edges": [
                _edge("start", "cd", "value", "start"),
                _edge("stop", "cd", "value", "stop"),
                _edge("pause", "cd", "value", "pause"),
                _edge("secs", "cd", "value", "seconds"),
                _edge("cd", "w_text", "text", "value"),
                _edge("cd", "w_fin", "finished", "trigger"),
                _edge("cd", "w_fin", "running", "value"),
                _edge("cd", "w_abort", "aborted", "trigger"),
                _edge("cd", "w_abort", "running", "value"),
                *(extra_edges or []),
            ],
        },
    )


def _texts(manager: LogicManager) -> list[object]:
    return [call.args[0].value for call in manager._event_bus.publish.await_args_list if call.args[0].datapoint_id == TEXT_DP]


def _published_to(manager: LogicManager, datapoint: uuid.UUID) -> list[tuple[object, int]]:
    return [
        (call.args[0].value, call.args[0].logic_depth)
        for call in manager._event_bus.publish.await_args_list
        if call.args[0].datapoint_id == datapoint
    ]


def _event(read: str, value: object) -> dict[str, dict[str, object]]:
    return {read: {"value": value, "changed": True}}


async def _settle(manager: LogicManager) -> None:
    """Let every countdown task run until it sleeps or ends."""
    for _ in range(50):
        await asyncio.sleep(0)
    tasks = [task for task in manager._countdown_tasks.values() if not task.done()]
    for _ in range(20):
        if all(task.done() or getattr(task, "_fut_waiter", None) is not None for task in tasks):
            break
        await asyncio.sleep(0)


async def _stop_tasks(manager: LogicManager) -> None:
    tasks = [*manager._countdown_tasks.values(), *(run for runs in manager._countdown_runs.values() for run in runs)]
    manager._cancel_countdown_tasks()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


# ── Engine ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("hours", "minutes", "seconds", "expected"),
    [
        (0, 0, 0, 0),
        (None, None, None, 0),
        (1, 2, 3, 3723),
        ("0", "1.5", "0", 90),
        (0, 0, 0.4, 0),
        (0, 0, -5, 0),
        (True, 0, 0, 0),
        ("x", float("nan"), 10, 10),
        (10**400, 0, 0, 0),
        (float("inf"), 0, 0, 0),
        (10**9, 0, 0, engine.MAX_DURATION_S),
        (1e300, 1e300, 0, engine.MAX_DURATION_S),
    ],
)
def test_duration_counts_unwired_and_unusable_inputs_as_zero(hours: object, minutes: object, seconds: object, expected: int) -> None:
    assert engine.duration_s(hours, minutes, seconds) == expected


def test_duration_is_zero_when_the_sum_overflows() -> None:
    assert engine.duration_s(1.7e308, 1.7e308, 0) == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 1.0), ("", 1.0), (True, 1.0), ("bad", 1.0), (float("inf"), 1.0), (10**400, 1.0), (0.1, 0.5), ("60", 60.0), (2, 2.0)],
)
def test_interval_defaults_and_minimum(raw: object, expected: float) -> None:
    assert engine.interval_s(raw) == expected


def test_restart_policy_falls_back_to_restart() -> None:
    assert engine.restart_policy("extend") == "extend"
    assert engine.restart_policy("bogus") == "restart"
    assert engine.restart_policy(None) == "restart"


def test_start_from_idle_counts_down_from_the_target() -> None:
    state = CountdownState()
    engine.start(state, 600, "restart", 100.0)
    assert (state.total_s, state.target, state.paused_left) == (600, 700.0, None)
    assert engine.remaining(state, 102.5) == 597.5
    assert engine.remaining(state, 800.0) == 0.0  # never negative
    assert engine.view(state, 100.4) == {"remaining_s": 600, "total_s": 600, "running": True}


def test_start_with_zero_duration_finishes_at_once() -> None:
    state = CountdownState()
    engine.start(state, 0, "restart", 0.0)
    assert state.pulses == [("finished", 0)] and not state.active


def test_start_while_paused_level_is_high_starts_paused() -> None:
    state = CountdownState(paused=True)
    engine.start(state, 30, "restart", 0.0)
    assert (state.target, state.paused_left) == (None, 30.0)
    assert engine.view(state, 999.0)["remaining_s"] == 30


@pytest.mark.parametrize(
    ("policy", "duration", "expected_left", "expected_total"),
    [
        ("restart", 100, 100, 100),
        ("restart", 20, 20, 20),
        ("ignore", 100, 50, 60),
        ("extend", 100, 150, 160),
        ("extend", 0, 50, 60),
        ("restart_if_longer", 100, 100, 100),
        ("restart_if_longer", 20, 50, 60),
        ("restart_if_longer", 50, 50, 60),
    ],
)
def test_retrigger_policies(policy: str, duration: int, expected_left: int, expected_total: int) -> None:
    state = CountdownState()
    engine.start(state, 60, "restart", 0.0)
    engine.start(state, duration, policy, 10.0)  # 50 s left
    assert engine.remaining(state, 10.0) == expected_left
    assert state.total_s == expected_total
    assert not state.pulses


def test_retrigger_policies_keep_a_paused_countdown_paused() -> None:
    state = CountdownState()
    engine.start(state, 60, "restart", 0.0)
    engine.set_pause(state, True, 10.0)
    engine.start(state, 30, "extend", 20.0)
    assert (state.target, state.paused_left) == (None, 80.0)


def test_restart_with_zero_duration_ends_the_countdown() -> None:
    state = CountdownState()
    engine.start(state, 60, "restart", 0.0)
    engine.start(state, 0, "restart", 1.0)
    assert state.pulses == [("finished", 0)] and not state.active and state.total_s == 0


def test_stop_aborts_only_an_active_countdown() -> None:
    state = CountdownState()
    engine.stop(state)
    assert not state.pulses
    engine.start(state, 60, "restart", 0.0)
    engine.stop(state)
    assert state.pulses == [("aborted", 0)] and not state.active and state.total_s == 0
    paused = CountdownState(paused=True)
    engine.start(paused, 60, "restart", 0.0)
    engine.stop(paused)
    assert paused.pulses == [("aborted", 0)] and paused.paused_left is None


def test_pause_freezes_and_resumes_without_loss() -> None:
    state = CountdownState()
    engine.start(state, 60, "restart", 0.0)
    engine.set_pause(state, True, 10.0)
    assert (state.target, state.paused_left, state.paused) == (None, 50.0, True)
    engine.set_pause(state, True, 30.0)  # a repeated level changes nothing
    assert state.paused_left == 50.0
    engine.set_pause(state, False, 100.0)
    assert (state.target, state.paused_left, state.paused) == (150.0, None, False)
    engine.set_pause(state, False, 120.0)
    assert state.target == 150.0


def test_pause_while_idle_only_records_the_level() -> None:
    state = CountdownState()
    engine.set_pause(state, True, 0.0)
    assert state.paused and not state.active and not state.idle
    engine.set_pause(state, False, 0.0)
    assert state.idle


def test_due_and_finish() -> None:
    state = CountdownState()
    assert not engine.due(state, 0.0)
    engine.start(state, 5, "restart", 0.0)
    assert not engine.due(state, 4.9)
    assert engine.due(state, 5.0)
    engine.finish(state)
    assert state.pulses == [("finished", 0)] and not state.active


def test_clamp_target_limits_a_clock_set_back() -> None:
    state = CountdownState()
    engine.clamp_target(state, 0.0)
    assert state.target is None
    engine.start(state, 60, "restart", 1000.0)
    engine.clamp_target(state, 1000.0)
    assert state.target == 1060.0
    engine.clamp_target(state, 500.0)  # the clock went back 500 s
    assert state.target == 560.0


def test_ticks_fall_on_whole_intervals_before_the_target() -> None:
    assert engine.next_tick(10.0, 0.0, 1.0) == 1.0
    assert engine.next_tick(10.0, 0.2, 1.0) == 1.0
    assert engine.next_tick(10.0, 1.0, 1.0) == 2.0
    assert engine.next_tick(10.0, 9.5, 1.0) == 10.0
    assert engine.next_tick(10.0, 0.0, 3.0) == 1.0  # 9 s left: 9, 6, 3, end
    assert engine.next_tick(10.0, 11.0, 1.0) == 11.0  # overdue: at once


@pytest.mark.parametrize(
    ("seconds", "fmt", "expected"),
    [
        (3723, "hh:mm:ss", "01:02:03"),
        (598, "hh:mm:ss", "00:09:58"),
        (598, "mm:ss", "09:58"),
        (7265, "mm:ss", "121:05"),
        (598, "auto", "09:58"),
        (3723, "auto", "01:02:03"),
        (360000, "hh:mm:ss", "100:00:00"),
        (5, None, "00:00:05"),
        (-3, "hh:mm:ss", "00:00:00"),
    ],
)
def test_format_text(seconds: int, fmt: object, expected: str) -> None:
    assert engine.format_text(seconds, fmt) == expected


def test_outputs_while_running() -> None:
    result = engine.outputs({"remaining_s": 3723, "total_s": 7200, "running": True}, {"text_format": "auto"}, "ignored")
    assert result == {
        "hours": 1,
        "minutes": 2,
        "seconds": 3,
        "text": "01:02:03",
        "remaining_s": 3723,
        "percent": 48.3,
        "running": True,
        "finished": False,
        "aborted": False,
    }
    assert engine.outputs({"remaining_s": 0, "total_s": 0, "running": True}, {}, None)["percent"] == 0
    assert engine.outputs({"remaining_s": 10, "total_s": 10, "running": True}, {}, None)["text"] == "00:00:10"


@pytest.mark.parametrize(
    ("snapshot", "config", "default_text", "text"),
    [
        (None, {}, None, "00:00:00"),
        ({"running": False}, {"idle_text": "--:--"}, None, "--:--"),
        ({"running": False}, {"idle_text": None}, None, ""),
        ({"running": False}, {"idle_text": "--:--"}, "Aus", "Aus"),
        ({"running": False}, {}, 0, "0"),
    ],
)
def test_outputs_while_idle(snapshot: dict | None, config: dict, default_text: object, text: str) -> None:
    result = engine.outputs(snapshot, config, default_text)
    assert result == {
        "hours": 0,
        "minutes": 0,
        "seconds": 0,
        "text": text,
        "remaining_s": 0,
        "percent": 0,
        "running": False,
        "finished": False,
        "aborted": False,
    }


def test_outputs_carry_the_pulses() -> None:
    assert engine.outputs({"running": False, "finished": True}, {}, None)["finished"] is True
    assert engine.outputs({"running": False, "aborted": True}, {}, None)["aborted"] is True


def test_persisted_round_trip() -> None:
    state = CountdownState(total_s=60, target=123.5, prev_start=True, prev_stop=True, paused=False, pulses=[("finished", 0), ("aborted", 0)])
    saved = json.loads(json.dumps(engine.to_persisted(state)))
    assert engine.from_persisted(saved) == state


def test_from_persisted_repairs_unusable_fields() -> None:
    assert engine.from_persisted({}) == CountdownState()
    broken = engine.from_persisted({"cd_total_s": "x", "cd_target": "soon", "cd_paused_left": float("nan"), "cd_prev_start": 1})
    assert broken == CountdownState()
    assert engine.from_persisted({"cd_total_s": float("inf")}).total_s == 0
    assert engine.from_persisted({"cd_total_s": 5 * engine.MAX_DURATION_S}).total_s == engine.MAX_DURATION_S
    assert engine.from_persisted({"cd_target": True}).target is None
    # A paused remainder is held within the duration and wins over a target.
    paused = engine.from_persisted({"cd_total_s": 30, "cd_paused_left": 99, "cd_target": 5.0, "cd_paused": True})
    assert (paused.paused_left, paused.target) == (30.0, None)
    assert engine.from_persisted({"cd_total_s": 30, "cd_paused_left": -4}).paused_left == 0.0
    assert engine.from_persisted({"cd_pulses": "finished"}).pulses == []
    assert engine.from_persisted({"cd_pulses": ["finished", {}, "x", "aborted"]}).pulses == [("finished", 0), ("aborted", 0)]
    # Active without a duration: nothing to resume.
    assert not engine.from_persisted({"cd_total_s": 0, "cd_target": 5.0}).active


# ── Executor ─────────────────────────────────────────────────────────────


def test_executor_shows_the_snapshot_and_exposes_the_control_inputs() -> None:
    flow = FlowData.model_validate({"nodes": [node("cd", "countdown", {"text_format": "mm:ss"})], "edges": []})
    idle = GraphExecutor(flow).execute({"cd": {"start": True, "stop": False, "pause": None, "hours": 1, "minutes": 2, "seconds": 3}})["cd"]
    assert idle["running"] is False and idle["text"] == "00:00:00"
    assert (idle["_start"], idle["_stop"], idle["_pause"], idle["_hours"], idle["_minutes"], idle["_seconds"]) == (True, False, None, 1, 2, 3)

    executor = GraphExecutor(flow)
    executor.countdowns = {"cd": {"remaining_s": 65, "total_s": 100, "running": True, "finished": False}}
    running = executor.execute()["cd"]
    assert (running["text"], running["minutes"], running["seconds"], running["percent"], running["running"]) == ("01:05", 1, 5, 35.0, True)


def test_executor_idle_text_follows_the_default_text_input() -> None:
    flow = FlowData.model_validate({"nodes": [node("cd", "countdown", {"idle_text": "--"})], "edges": []})
    assert GraphExecutor(flow).execute()["cd"]["text"] == "--"
    assert GraphExecutor(flow).execute({"cd": {"default_text": "Bereit"}})["cd"]["text"] == "Bereit"


def test_validation_rejects_an_interval_below_half_a_second() -> None:
    validate_timer_durations(FlowData.model_validate({"nodes": [node("cd", "countdown", {"output_interval_s": 0.5})], "edges": []}))
    with pytest.raises(ValueError, match="output_interval_s"):
        validate_timer_durations(FlowData.model_validate({"nodes": [node("cd", "countdown", {"output_interval_s": 0.2})], "edges": []}))


def test_a_step_of_the_wall_clock_leaves_a_running_countdown_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    wall, mono = 5_000.0, 100.0
    monkeypatch.setattr("obs.logic.manager.monotonic", lambda: mono)
    monkeypatch.setattr("obs.logic.manager.wall_time", lambda: wall)
    manager = _manager()
    manager._graphs["g"] = ("G", True, _flow())
    manager._countdowns["g"] = {"cd": CountdownState(total_s=600, target=_countdown_now() + 600)}
    assert manager._countdown_states_to_persist("g", None)["cd"]["cd_target"] == 5_600.0
    wall += 3600  # NTP
    state = manager._countdowns["g"]["cd"]
    assert engine.remaining(state, _countdown_now()) == 600
    saved = manager._countdown_states_to_persist("g", None)["cd"]
    assert saved["cd_target"] == 9_200.0
    # A restart 40 s later: the monotonic clock begins anew, the wall clock tells the rest.
    wall, mono = wall + 40, 7.0
    restarted = _manager()
    restarted._boot_id = "another"
    _restored(restarted, {}, saved)
    restarted._adopt_persisted_countdowns()
    assert engine.remaining(restarted._countdowns["g"]["cd"], _countdown_now()) == 560


# ── Manager: start, ticks and the end ────────────────────────────────────


def test_start_shows_the_countdown_and_finish_fires_once_in_real_time() -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow({"output_interval_s": 0.5})
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True), logic_depth=2)
        await asyncio.sleep(2.4)
        assert _texts(manager) == ["00:00:00", "00:00:02", "00:00:01", "00:00:00"]
        # The start is shown one cascade step after the run that saw it; the
        # ticks and the end start a new cascade.
        assert [depth for _value, depth in _published_to(manager, TEXT_DP)] == [3, 4, 1, 1]
        assert _published_to(manager, FINISHED_DP) == [(False, 1)]
        assert _published_to(manager, ABORTED_DP) == []
        assert not manager._countdown_tasks
        assert manager._countdowns["g"]["cd"] == CountdownState(prev_start=True)

    asyncio.run(exercise())


def test_a_tick_runs_the_sheet_only_when_the_shown_value_changed(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow({"output_interval_s": 0.5}, seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert _texts(manager) == ["00:00:00", "00:01:00"]
        state = manager._countdowns["g"]["cd"]
        clock.now += 0.5  # half a second: still shows 60 s
        manager._countdown_wakes[("g", "cd")].set()
        await _settle(manager)
        assert _texts(manager) == ["00:00:00", "00:01:00"]
        clock.now += 0.6
        manager._countdown_wakes[("g", "cd")].set()
        await _settle(manager)
        assert _texts(manager)[-1] == "00:00:59"
        clock.now = state.target  # the end
        manager._countdown_wakes[("g", "cd")].set()
        await _settle(manager)
        assert _texts(manager)[-1] == "00:00:00"
        assert _published_to(manager, FINISHED_DP) == [(False, 1)]
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_held_start_level_is_no_new_edge_but_a_repeated_telegram_is(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        clock.now += 20
        # Another sheet event: the start input still reads True, but no telegram arrived for it.
        await manager._execute_graph("g", "G", flow, {"pause": {"value": False, "changed": True}, "start": {"value": True, "changed": False}})
        await _settle(manager)
        assert manager._countdowns["g"]["cd"].target == clock.now + 40
        # The push button sends "1" again: restart.
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert manager._countdowns["g"]["cd"].target == clock.now + 60
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_discrete_pulse_restarts_even_while_the_level_stays_high(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        extra = [node("cf", "change_filter")]
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("src", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                    *extra,
                    node("secs", "const_value", {"value": "60", "data_type": "number"}),
                    node("cd", "countdown"),
                ],
                "edges": [
                    _edge("src", "cf", "value", "in"),
                    _edge("cf", "cd", "changed", "start"),
                    _edge("secs", "cd", "value", "seconds"),
                ],
            }
        )
        manager._graphs["g"] = ("G", True, flow)
        state = CountdownState(prev_start=True)
        manager._countdowns["g"] = {"cd": state}
        await manager._execute_graph("g", "G", flow, _event("src", 1))
        await manager._execute_graph("g", "G", flow, _event("src", 2))
        await _settle(manager)
        assert manager._countdowns["g"]["cd"].target == clock.now + 60
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_stop_before_the_end_fires_aborted_not_finished(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        clock.now += 10
        await manager._execute_graph("g", "G", flow, _event("stop", True))
        await _settle(manager)
        assert _published_to(manager, ABORTED_DP) == [(False, 2)]
        assert _published_to(manager, FINISHED_DP) == []
        assert _texts(manager)[-1] == "00:00:00"
        # A stop while idle aborts nothing.
        await manager._execute_graph("g", "G", flow, {"stop": {"value": False, "changed": True}})
        await manager._execute_graph("g", "G", flow, _event("stop", True))
        await _settle(manager)
        assert len(_published_to(manager, ABORTED_DP)) == 1
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_stop_wins_over_a_start_in_the_same_run(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, {"start": {"value": True, "changed": True}, "stop": {"value": True, "changed": True}})
        await _settle(manager)
        assert not manager._countdowns["g"]["cd"].active
        await _stop_tasks(manager)

    asyncio.run(exercise())


def _pulse_flow() -> tuple[FlowData, dict[str, uuid.UUID]]:
    """finished / aborted / running wired straight to values, finished also through a NOT and to a sequence."""
    targets = {name: uuid.uuid4() for name in ("finished", "aborted", "running", "inverted")}
    flow = _flow(
        seconds=2,
        extra_nodes=[
            *(node(f"p_{name}", "datapoint_write", {"datapoint_id": str(target)}) for name, target in targets.items()),
            node("inv", "not"),
            node("seq", "value_sequence", {"steps": "[]"}),
        ],
        extra_edges=[
            _edge("cd", "p_finished", "finished", "value"),
            _edge("cd", "p_aborted", "aborted", "value"),
            _edge("cd", "p_running", "running", "value"),
            _edge("cd", "inv", "finished", "in1"),
            _edge("inv", "p_inverted", "out", "value"),
            _edge("cd", "seq", "finished", "trigger"),
        ],
    )
    return flow, targets


async def _tick(manager: LogicManager, clock: _Clock, seconds: float) -> None:
    clock.now += seconds
    manager._countdown_wakes[("g", "cd")].set()
    await _settle(manager)


def test_finished_and_aborted_are_pulses_not_levels(clock: _Clock) -> None:
    """A write wired to a pulse output sees only its firing, not False on every tick."""

    async def exercise() -> None:
        manager = _manager()
        manager._start_value_sequence = MagicMock()
        flow, targets = _pulse_flow()
        manager._graphs["g"] = ("G", True, flow)

        def values(name: str) -> list[object]:
            return [value for value, _depth in _published_to(manager, targets[name])]

        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        await _tick(manager, clock, 1)
        assert values("running") == [False, True, True]  # a level: written by every run
        assert values("finished") == values("aborted") == values("inverted") == []
        await _tick(manager, clock, 1)
        assert values("finished") == [True]
        assert values("inverted") == [False]
        assert values("aborted") == []
        manager._start_value_sequence.assert_called_once()

        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        await manager._execute_graph("g", "G", flow, _event("stop", True))
        await _settle(manager)
        assert values("aborted") == [True]
        assert values("finished") == [True]
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("handle", "expected"),
    [
        ("finished", 1),  # the pulse is news exactly once
        ("running", 2),  # start and tick; the start telegram itself is no news downstream
    ],
)
def test_an_event_passes_a_countdown_only_in_its_own_run(clock: _Clock, handle: str, expected: int) -> None:
    """A message block fed by the countdown counts only what the countdown itself reported."""

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            seconds=2,
            extra_nodes=[node("msg", "notify_message", {"message": "x", "trigger_mode": "event"})],
            extra_edges=[_edge("cd", "msg", handle, "trigger")],
        )
        manager._graphs["g"] = ("G", True, flow)
        fired: list[bool] = []
        manager_execute = manager._execute_graph

        async def record(*args: object, **kwargs: object) -> dict:
            outputs = await manager_execute(*args, **kwargs)
            fired.append(GraphExecutor._to_bool(outputs.get("msg", {}).get("_trigger")))
            return outputs

        manager._execute_graph = record  # type: ignore[method-assign]
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        await _tick(manager, clock, 1)
        await _tick(manager, clock, 1)
        assert sum(fired) == expected
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_pause_freezes_the_shown_time_and_resumes_it(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        clock.now += 10
        await manager._execute_graph("g", "G", flow, _event("pause", True))
        await _settle(manager)
        assert _texts(manager)[-1] == "00:00:50"  # also between two ticks
        assert ("g", "cd") not in manager._countdown_tasks  # nothing ticks while paused
        clock.now += 1000
        await manager._execute_graph("g", "G", flow, _event("pause", False))
        await _settle(manager)
        assert manager._countdowns["g"]["cd"].target == clock.now + 50
        # It ticks again, down to the end.
        clock.now += 1
        manager._countdown_wakes[("g", "cd")].set()
        await _settle(manager)
        assert _texts(manager)[-1] == "00:00:49"
        assert ("g", "cd") in manager._countdown_tasks
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_start_with_zero_duration_fires_finished_and_leaves_no_task(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=0)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert _published_to(manager, FINISHED_DP) == [(False, 2)]
        assert not manager._countdown_tasks
        # The level falls: nothing left to keep.
        await manager._execute_graph("g", "G", flow, _event("start", False))
        assert "g" not in manager._countdowns

    asyncio.run(exercise())


def test_unchanged_inputs_request_no_run_and_none_is_no_level(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, {"stop": {"value": False, "changed": True}})
        assert not manager._countdown_pending and "g" not in manager._countdowns
        node_ = flow.nodes[4]
        manager._apply_countdown_inputs("g", node_, {"_start": None, "_stop": None, "_pause": None}, 0, lambda handle: False, 1)
        manager._apply_countdown_inputs("g", node_, {"__error__": "boom", "_start": True}, 0, lambda handle: True, 1)
        assert "g" not in manager._countdowns

    asyncio.run(exercise())


def test_a_disabled_or_saved_away_sheet_takes_no_inputs(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", False, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))  # a manual run of a disabled sheet
        assert "g" not in manager._countdowns
        manager._graphs["g"] = ("G", True, FlowData.model_validate({"nodes": [], "edges": []}))
        manager._apply_countdown_inputs("g", flow.nodes[4], {"_start": True, "_seconds": 5}, 0, lambda handle: False, 1)
        assert "g" not in manager._countdowns

    asyncio.run(exercise())


# ── Manager: the run a task starts ───────────────────────────────────────


def test_a_run_at_the_cascade_limit_waits_and_starts_a_new_cascade(clock: _Clock, caplog: pytest.LogCaptureFixture) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        with caplog.at_level(logging.WARNING):
            await manager._execute_graph("g", "G", flow, _event("start", True), logic_depth=9)
            await _settle(manager)
        assert "countdown" in caplog.text
        assert _published_to(manager, TEXT_DP)[-1] == ("00:01:00", 1)
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_run_made_obsolete_is_retried_with_its_pulses(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow()
        manager._graphs["g"] = ("G", True, flow)
        state = CountdownState(pulses=[("finished", 0)])
        manager._countdowns["g"] = {"cd": state}
        calls: list[dict] = []

        async def run(*args: object, obsolete_report: dict, **_kwargs: object) -> dict:
            calls.append(dict(args[3]["cd"]))
            if len(calls) == 1:
                obsolete_report.update(obsolete=True, acted=False)
                return {}
            return {"ok": True}

        manager._execute_graph = AsyncMock(side_effect=run)
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        assert [call["_finished"] for call in calls] == [True, True]
        assert not state.pulses

    asyncio.run(exercise())


def test_a_failed_run_is_not_repeated(clock: _Clock, caplog: pytest.LogCaptureFixture) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow()
        manager._graphs["g"] = ("G", True, flow)
        manager._countdowns["g"] = {"cd": CountdownState(pulses=[("aborted", 0)])}
        manager._execute_graph = AsyncMock(side_effect=RuntimeError("boom"))
        with caplog.at_level(logging.ERROR):
            manager._ensure_countdown_task("g", "cd")
            await _settle(manager)
        assert manager._execute_graph.await_count == 1
        assert "Countdown run failed" in caplog.text
        assert "g" not in manager._countdowns  # the pulse is used up and nothing is left

    asyncio.run(exercise())


def test_a_cancelled_run_keeps_its_pulses_unless_it_acted(clock: _Clock) -> None:
    async def exercise(acted: bool) -> CountdownState:
        manager = _manager()
        flow = _flow()
        manager._graphs["g"] = ("G", True, flow)
        state = CountdownState(pulses=[("finished", 0)])
        manager._countdowns["g"] = {"cd": state}
        started = asyncio.Event()

        async def run(*_args: object, obsolete_report: dict, **_kwargs: object) -> dict:
            obsolete_report["acted"] = acted
            started.set()
            await asyncio.sleep(10)
            return {}

        manager._execute_graph = AsyncMock(side_effect=run)
        manager._ensure_countdown_task("g", "cd")
        await started.wait()
        await _stop_tasks(manager)
        return state

    assert asyncio.run(exercise(False)).pulses == [("finished", 0)]
    assert asyncio.run(exercise(True)).pulses == []


def test_the_task_waits_while_a_save_unloads_the_sheet(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow()
        manager._countdowns["g"] = {"cd": CountdownState(pulses=[("finished", 0)])}
        manager._execute_graph = AsyncMock(return_value={"ok": True})
        manager._ensure_countdown_task("g", "cd")
        for _ in range(5):
            await asyncio.sleep(0)
        assert manager._execute_graph.await_count == 0
        manager._graphs["g"] = ("G", True, flow)
        await _settle(manager)
        assert manager._execute_graph.await_count == 1
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_the_task_ends_for_a_disabled_sheet_or_a_removed_block(clock: _Clock) -> None:
    async def exercise(entry: tuple) -> LogicManager:
        manager = _manager()
        manager._graphs["g"] = entry
        manager._countdowns["g"] = {"cd": CountdownState(pulses=[("finished", 0)])}
        manager._execute_graph = AsyncMock(return_value={"ok": True})
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        return manager

    disabled = asyncio.run(exercise(("G", False, _flow())))
    assert disabled._execute_graph.await_count == 0 and not disabled._countdown_tasks
    removed = asyncio.run(exercise(("G", True, FlowData.model_validate({"nodes": [], "edges": []}))))
    assert removed._execute_graph.await_count == 0


def test_the_task_ends_once_its_state_is_gone(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        assert not manager._countdown_tasks

    asyncio.run(exercise())


def test_no_task_starts_while_the_manager_stops(clock: _Clock) -> None:
    manager = _manager()
    manager._timers_stopping = True
    manager._ensure_countdown_task("g", "cd")
    assert not manager._countdown_tasks


# ── Manager: persistence, restart, save and delete ───────────────────────


def _restored(manager: LogicManager, config: dict, saved: dict) -> None:
    manager._graphs["g"] = ("G", True, _flow(config))
    manager._hysteresis["g"] = {"cd": saved}


def test_state_is_persisted_with_the_node_state(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        saved = json.loads(manager._db.execute_and_commit.await_args.args[1][0])["state"]
        assert saved["cd"]["cd_target"] == clock.now + 60
        assert saved["cd"]["cd_total_s"] == 60
        # Also while a save briefly unloads the sheet.
        manager._graphs.pop("g")
        manager._timer_dirty.add("g")
        await manager._persist_node_state("g")
        saved = json.loads(manager._db.execute_and_commit.await_args.args[1][0])["state"]
        assert saved["cd"]["cd_target"] == clock.now + 60
        # Not with persist_state off.
        manager._graphs["g"] = ("G", True, _flow({"persist_state": False}))
        manager._timer_dirty.add("g")
        await manager._persist_node_state("g")
        saved = json.loads(manager._db.execute_and_commit.await_args.args[1][0])["state"]
        assert "cd" not in saved
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_restart_resumes_with_the_right_remaining_time(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        _restored(manager, {}, engine.to_persisted(CountdownState(total_s=60, target=clock.now + 40, prev_start=True)))
        manager._adopt_persisted_countdowns()
        manager._resume_countdowns()
        await _settle(manager)
        assert _texts(manager) == ["00:00:40"]
        assert manager._countdowns["g"]["cd"].prev_start is True
        assert "cd" not in manager._hysteresis["g"]
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_restart_fires_finished_once_for_an_end_that_passed_meanwhile(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        _restored(manager, {}, engine.to_persisted(CountdownState(total_s=60, target=clock.now - 5)))
        manager._adopt_persisted_countdowns()
        manager._resume_countdowns()
        await _settle(manager)
        assert _published_to(manager, FINISHED_DP) == [(False, 1)]
        assert "g" not in manager._countdowns
        # A second adoption (a later reload) takes nothing over.
        manager._hysteresis["g"] = {"cd": engine.to_persisted(CountdownState(total_s=60, target=clock.now + 5))}
        manager._adopt_persisted_countdowns()
        assert "g" not in manager._countdowns and "cd" not in manager._hysteresis["g"]

    asyncio.run(exercise())


def test_restart_with_cancel_starts_idle_without_a_pulse(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        _restored(
            manager, {"on_server_restart": "cancel"}, engine.to_persisted(CountdownState(total_s=60, target=clock.now - 5, pulses=[("finished", 0)]))
        )
        manager._adopt_persisted_countdowns()
        assert "g" in manager._timer_dirty
        manager._resume_countdowns()
        await manager._show_idle_countdowns()
        await _settle(manager)
        assert _texts(manager) == ["00:00:00"]  # the idle state, once
        assert _published_to(manager, FINISHED_DP) == _published_to(manager, ABORTED_DP) == []
        assert "g" not in manager._countdowns

    asyncio.run(exercise())


def test_restart_with_cancel_keeps_the_input_levels(clock: _Clock) -> None:
    manager = _manager()
    _restored(manager, {"on_server_restart": "cancel"}, engine.to_persisted(CountdownState(total_s=60, target=clock.now + 5, prev_start=True)))
    manager._adopt_persisted_countdowns()
    assert manager._countdowns["g"]["cd"] == CountdownState(prev_start=True)
    assert manager._countdowns_to_show_idle == {"g": {"cd"}}
    assert not manager._countdown_pending


def test_restart_with_persist_state_off_drops_a_stale_row(clock: _Clock) -> None:
    manager = _manager()
    _restored(manager, {"persist_state": False}, engine.to_persisted(CountdownState(total_s=60, target=clock.now + 5)))
    manager._adopt_persisted_countdowns()
    assert "g" not in manager._countdowns
    assert "g" in manager._timer_dirty


def test_restart_keeps_a_paused_countdown_paused(clock: _Clock) -> None:
    manager = _manager()
    _restored(manager, {}, engine.to_persisted(CountdownState(total_s=60, paused_left=25.0, paused=True)))
    manager._adopt_persisted_countdowns()
    assert manager._countdowns["g"]["cd"].paused_left == 25.0
    assert manager._countdown_pending[("g", "cd")] == 0


def test_adoption_skips_sheets_without_node_state(clock: _Clock) -> None:
    manager = _manager()
    manager._graphs["g"] = ("G", True, _flow())
    manager._adopt_persisted_countdowns()
    assert "g" in manager._countdowns_adopted and not manager._countdowns


def test_resume_drops_countdowns_of_disabled_sheets_and_removed_blocks(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["off"] = ("Off", False, _flow())
        manager._graphs["gone"] = ("Gone", True, FlowData.model_validate({"nodes": [], "edges": []}))
        manager._countdowns = {
            "off": {"cd": CountdownState(total_s=60, target=clock.now + 30)},
            "gone": {"cd": CountdownState(total_s=60, target=clock.now + 30)},
            "deleted": {"cd": CountdownState(total_s=60, target=clock.now + 30)},
        }
        manager._countdown_pending[("off", "cd")] = 0
        manager._countdown_pending[("stale", "cd")] = 0
        sleeper = asyncio.create_task(asyncio.sleep(10))
        manager._countdown_tasks[("off", "cd")] = sleeper
        manager._resume_countdowns()
        await asyncio.sleep(0)
        assert manager._countdowns == {}
        assert manager._countdown_pending == {}
        assert sleeper.cancelled()
        assert {"off", "gone", "deleted"} <= manager._timer_dirty

    asyncio.run(exercise())


def test_resume_restarts_ticking(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        state = CountdownState(total_s=60, target=clock.now + 60)
        idle_levels = CountdownState(prev_start=True)
        manager._countdowns = {"g": {"cd": state}}
        manager._resume_countdowns()
        assert ("g", "cd") in manager._countdown_tasks
        await _stop_tasks(manager)
        manager._countdowns = {"g": {"cd": idle_levels}}
        manager._resume_countdowns()
        assert ("g", "cd") not in manager._countdown_tasks

    asyncio.run(exercise())


def test_remove_graph_forgets_its_countdowns(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        manager._countdowns = {"g": {"cd": CountdownState(total_s=60, target=clock.now + 30)}, "h": {"cd": CountdownState(prev_start=True)}}
        manager._countdowns_adopted = {"g", "h"}
        manager._ensure_countdown_task("g", "cd")
        task = manager._countdown_tasks[("g", "cd")]
        manager._countdown_shown[("h", "cd")] = {}
        manager.remove_graph("g")
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
        assert "g" not in manager._countdowns and "h" in manager._countdowns
        assert manager._countdowns_adopted == {"h"}
        assert ("h", "cd") in manager._countdown_shown

    asyncio.run(exercise())


def test_start_stop_and_reload_wire_the_countdowns(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._db.fetchall = AsyncMock(return_value=[])
        manager._adopt_persisted_countdowns = MagicMock(wraps=manager._adopt_persisted_countdowns)
        manager._resume_countdowns = MagicMock(wraps=manager._resume_countdowns)
        await manager.start()
        await manager.reload()
        assert manager._adopt_persisted_countdowns.call_count == 2
        assert manager._resume_countdowns.call_count == 2
        sleeper = asyncio.create_task(asyncio.sleep(10))
        manager._countdown_tasks[("g", "cd")] = sleeper
        await manager.stop()
        assert sleeper.cancelled() and not manager._countdown_tasks

    asyncio.run(exercise())


def test_drop_countdown_runtime_leaves_the_current_task_running() -> None:
    async def exercise() -> None:
        manager = _manager()
        key = ("g", "cd")

        async def self_drop() -> bool:
            manager._countdown_tasks[key] = asyncio.current_task()  # type: ignore[assignment]
            manager._drop_countdown_runtime(key)
            await asyncio.sleep(0)
            return True

        assert await asyncio.create_task(self_drop()) is True

    asyncio.run(exercise())


def test_drop_idle_countdown_keeps_a_replaced_state() -> None:
    manager = _manager()
    newer = CountdownState(prev_start=True)
    manager._countdowns = {"g": {"cd": newer, "other": CountdownState(prev_stop=True)}}
    manager._drop_idle_countdown("g", "cd", CountdownState())
    assert manager._countdowns["g"]["cd"] is newer
    manager._drop_idle_countdown("g", "cd", newer)
    assert "cd" not in manager._countdowns["g"] and "other" in manager._countdowns["g"]


def test_views_skip_sheets_and_blocks_without_state(clock: _Clock) -> None:
    manager = _manager()
    flow = _flow()
    assert manager._countdown_views("g", flow, {}) == {}
    manager._countdowns["g"] = {"other": CountdownState(prev_start=True)}
    assert manager._countdown_views("g", flow, {}) == {}


# ── Review findings on #1596 ─────────────────────────────────────────────


@pytest.mark.parametrize("control", ["stop", "pause", "start"])
def test_input_cannot_erase_expired_countdown(clock, control):
    async def exercise():
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        clock.now += 60.01
        await manager._execute_graph("g", "G", flow, _event(control, True))
        await _settle(manager)
        try:
            state = manager._countdowns["g"]["cd"]
            observed = (len(_published_to(manager, FINISHED_DP)), len(_published_to(manager, ABORTED_DP)))
            assert observed == (1, 0), f"{observed=}, {state.target=}, {state.paused_left=}"
        finally:
            await _stop_tasks(manager)

    asyncio.run(exercise())


def test_unwiring_pause_resumes_countdown(clock):
    async def exercise():
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        await manager._execute_graph("g", "G", flow, _event("pause", True))
        assert manager._countdowns["g"]["cd"].paused_left == 60
        edited = flow.model_copy(update={"edges": [edge for edge in flow.edges if edge.targetHandle != "pause"]})

        async def load():
            manager._graphs["g"] = ("G", True, edited)

        manager._load_graphs = load
        await manager.reinitialize_graph("g")
        await manager._execute_graph("g", "G", edited, {})
        await _settle(manager)
        try:
            assert manager._countdowns["g"]["cd"].target == clock.now + 60
        finally:
            await _stop_tasks(manager)

    asyncio.run(exercise())


def test_cancel_on_server_restart_publishes_idle(clock):
    async def exercise():
        manager = _manager()
        flow = _flow({"on_server_restart": "cancel"}, seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert _texts(manager)[-1] == "00:01:00"
        await manager.stop()
        saved = json.loads(manager._db.execute_and_commit.await_args.args[1][0])["state"]
        replacement = _manager()

        async def load():
            replacement._graphs["g"] = ("G", True, flow)
            replacement._hysteresis["g"] = saved

        replacement._load_graphs = load
        await replacement.start()
        await _settle(replacement)
        try:
            assert _texts(replacement) == ["00:00:00"]
            assert not _published_to(replacement, ABORTED_DP)
        finally:
            await replacement.stop()

    asyncio.run(exercise())


def test_repeated_zero_starts_each_emit_a_pulse(clock):
    async def exercise():
        manager = _manager()
        flow = _flow(seconds=0)
        manager._graphs["g"] = ("G", True, flow)
        entered = asyncio.Event()
        release = asyncio.Event()
        seen = []

        async def publish(event):
            if event.datapoint_id == FINISHED_DP:
                seen.append(event)
                if len(seen) == 1:
                    entered.set()
                    await release.wait()

        manager._event_bus.publish.side_effect = publish
        try:
            await manager._execute_graph("g", "G", flow, _event("start", True))
            await asyncio.wait_for(entered.wait(), 2)
            for _ in range(2):
                await manager._execute_graph("g", "G", flow, _event("start", True))
            release.set()
            await _settle(manager)
            assert len(seen) == 3
        finally:
            release.set()
            await _stop_tasks(manager)

    asyncio.run(exercise())


def test_pending_pulses_are_bounded() -> None:
    state = CountdownState()
    for _ in range(engine.MAX_PENDING_PULSES + 5):
        engine.start(state, 0, "restart", 0.0)
    assert len(state.pulses) == engine.MAX_PENDING_PULSES


def test_each_pulse_runs_at_its_own_cascade_depth_in_order(clock: _Clock) -> None:
    """A later, deeper pulse must not inherit a shallow depth and evade the cascade limit."""

    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        manager._countdowns["g"] = {"cd": CountdownState(pulses=[("finished", 2), ("aborted", 5)])}
        calls: list[tuple[bool, bool, int]] = []

        async def execute(_id: str, _name: str, _flow: FlowData, overrides: dict, *, logic_depth: int, obsolete_report: dict) -> dict:
            calls.append((overrides["cd"]["_finished"], overrides["cd"]["_aborted"], logic_depth))
            return {"cd": {}}

        manager._execute_graph = execute  # type: ignore[method-assign]
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        assert calls == [(True, False, 2), (False, True, 5)]

    asyncio.run(exercise())


def test_a_start_after_the_end_passed_finishes_and_starts_anew(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow({"restart_policy": "ignore"}, seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        clock.now += 60.01
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert len(_published_to(manager, FINISHED_DP)) == 1
        assert manager._countdowns["g"]["cd"].target == clock.now + 60
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_an_unwired_input_is_low_and_a_wired_one_without_value_keeps_its_level(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        cd = next(item for item in flow.nodes if item.id == "cd")
        manager._graphs["g"] = ("G", True, flow)
        held = CountdownState(total_s=60, paused_left=30.0, paused=True, prev_start=True)
        manager._countdowns["g"] = {"cd": held}
        manager._apply_countdown_inputs("g", cd, {}, 0, lambda _handle: False, 1)
        assert (held.paused, held.prev_start) == (True, True)
        manager._graphs["g"] = ("G", True, flow.model_copy(update={"edges": []}))
        manager._apply_countdown_inputs("g", cd, {}, 0, lambda _handle: False, 1)
        assert (held.paused, held.prev_start, held.target) == (False, False, clock.now + 30)
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize(("restart", "shown"), [(True, ["00:00:00"]), (False, [])])
def test_a_restart_shows_a_block_that_saves_no_state_idle(clock: _Clock, restart: bool, shown: list[str]) -> None:
    """Its data points may still show the run the restart ended; a save is no restart."""

    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow({"persist_state": False}))
        manager._adopt_persisted_countdowns(restart=restart)
        manager._resume_countdowns()
        await manager._show_idle_countdowns()
        await _settle(manager)
        assert _texts(manager) == shown
        assert not manager._countdown_tasks
        assert not any(state.active for state in manager._countdowns.get("g", {}).values())

    asyncio.run(exercise())


def test_a_run_ending_while_a_save_unloads_the_sheet_keeps_the_pause(clock: _Clock) -> None:
    """Without the sheet the wiring is unknown, not absent."""
    manager = _manager()
    cd = next(item for item in _flow().nodes if item.id == "cd")
    held = CountdownState(total_s=60, paused_left=30.0, paused=True, prev_start=True)
    manager._countdowns["g"] = {"cd": held}
    manager._apply_countdown_inputs("g", cd, {}, 0, lambda _handle: False, 1)
    assert (held.paused, held.prev_start, held.paused_left) == (True, True, 30.0)


def test_an_idle_block_leaves_the_state_of_its_neighbour(clock: _Clock) -> None:
    manager = _manager()
    flow = _flow()
    manager._graphs["g"] = ("G", True, flow)
    other = CountdownState(total_s=60, target=clock.now + 60)
    manager._countdowns["g"] = {"other": other}
    cd = next(item for item in flow.nodes if item.id == "cd")
    manager._apply_countdown_inputs("g", cd, {}, 0, lambda _handle: False, 1)
    assert manager._countdowns["g"] == {"other": other}


@pytest.mark.parametrize(
    ("saved", "state", "pending"),
    [
        (CountdownState(pulses=[("aborted", 3)]), CountdownState(pulses=[("aborted", 0)]), True),  # owed at the stop
        (CountdownState(prev_start=True), CountdownState(prev_start=True), False),  # only a level to remember
        (CountdownState(), None, False),
    ],
)
def test_restart_adopts_what_an_inactive_countdown_left(clock: _Clock, saved: CountdownState, state: CountdownState | None, pending: bool) -> None:
    manager = _manager()
    _restored(manager, {}, engine.to_persisted(saved))
    manager._adopt_persisted_countdowns(restart=True)
    assert manager._countdowns.get("g", {}).get("cd") == state
    assert (("g", "cd") in manager._countdown_pending) is pending


@pytest.mark.parametrize("level", [True, False])
def test_a_start_still_true_after_a_restart_starts_nothing_without_saved_state(clock: _Clock, level: bool) -> None:
    """The idle run after the restart reads the levels; only a new telegram starts."""

    async def exercise() -> None:
        manager = _manager()
        flow = _flow({"persist_state": False}, seconds=60)
        start_dp = next(item for item in flow.nodes if item.id == "start").data["datapoint_id"]
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=level, quality="good") if str(dp) == start_dp else None

        async def load() -> None:
            manager._graphs["g"] = ("G", True, flow)

        manager._load_graphs = load  # type: ignore[method-assign]
        await manager.start()
        await _settle(manager)
        assert _texts(manager) == ["00:00:00"]
        held = manager._countdowns.get("g", {}).get("cd", CountdownState())
        assert held == CountdownState(prev_start=level)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert _texts(manager)[-1] == "00:01:00"
        await manager.stop()

    asyncio.run(exercise())


async def send(manager, flow, handle, value):
    read_node = next(item for item in flow.nodes if item.id == handle)
    await manager._on_value_event(
        DataValueEvent(datapoint_id=uuid.UUID(read_node.data["datapoint_id"]), value=value, quality="good", source_adapter="mqtt")
    )


def test_delivered_pulses_are_removed_from_restart_checkpoint(clock):
    async def exercise():
        manager = _manager()
        flow = _flow(seconds=0)
        manager._graphs["g"] = ("G", True, flow)
        entered = asyncio.Event()
        release = asyncio.Event()
        finished = 0

        async def publish(event):
            nonlocal finished
            if event.datapoint_id == FINISHED_DP:
                finished += 1
                if finished == 1:
                    entered.set()
                    await release.wait()

        manager._event_bus.publish.side_effect = publish
        try:
            await send(manager, flow, "start", True)
            await asyncio.wait_for(entered.wait(), 2)
            await send(manager, flow, "start", True)
            release.set()
            await _settle(manager)
            assert finished == 2
            await manager.stop()
            saved = json.loads(manager._db.execute_and_commit.await_args.args[1][0])["state"]
            replacement = _manager()

            async def load():
                replacement._graphs["g"] = ("G", True, flow)
                replacement._hysteresis["g"] = deepcopy(saved)

            replacement._load_graphs = load
            await replacement.start()
            try:
                await _settle(replacement)
                assert not _published_to(replacement, FINISHED_DP), saved
            finally:
                await replacement.stop()
        finally:
            release.set()
            await _stop_tasks(manager)

    asyncio.run(exercise())


def test_idle_restart_only_publishes_countdown_outputs(clock):
    async def exercise():
        manager = _manager()
        unrelated = uuid.uuid4()
        flow = _flow(
            {"persist_state": False},
            extra_nodes=[
                node("constant", "const_value", {"value": "1", "data_type": "number"}),
                node("unrelated", "datapoint_write", {"datapoint_id": str(unrelated)}),
            ],
            extra_edges=[_edge("constant", "unrelated", "value", "value")],
        )

        async def load():
            manager._graphs["g"] = ("G", True, flow)

        manager._load_graphs = load
        await manager.start()
        try:
            await _settle(manager)
            assert _texts(manager) == ["00:00:00"]
            assert not _published_to(manager, unrelated)
        finally:
            await manager.stop()

    asyncio.run(exercise())


def test_new_pause_telegram_supersedes_a_slow_older_run(clock):
    async def exercise():
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        entered = asyncio.Event()
        release = asyncio.Event()

        async def publish(event):
            if event.datapoint_id == TEXT_DP and not entered.is_set():
                entered.set()
                await release.wait()

        manager._event_bus.publish.side_effect = publish
        older = asyncio.create_task(send(manager, flow, "pause", True))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await send(manager, flow, "pause", False)
            release.set()
            await older
            state = manager._countdowns["g"]["cd"]
            assert state.target == clock.now + 60 and state.paused_left is None
        finally:
            release.set()
            await older
            await _stop_tasks(manager)

    asyncio.run(exercise())


def _overtaken(flow: FlowData, first: str, then: str) -> LogicManager:
    """A run with *first* high waits for its writes while one with *then* high completes."""
    manager = _manager()
    manager._graphs["g"] = ("G", True, flow)

    async def exercise() -> None:
        entered, release = asyncio.Event(), asyncio.Event()

        async def publish(event: DataValueEvent) -> None:
            if event.datapoint_id == TEXT_DP and not entered.is_set():
                entered.set()
                await release.wait()

        if first == "stop":
            await send(manager, flow, "start", True)
            await _settle(manager)
        manager._event_bus.publish.side_effect = publish
        older = asyncio.create_task(send(manager, flow, first, True))
        await asyncio.wait_for(entered.wait(), 2)
        await send(manager, flow, then, True)
        release.set()
        await older
        await _settle(manager)
        await _stop_tasks(manager)

    asyncio.run(exercise())
    return manager


def test_a_start_overtaken_by_a_stop_does_not_start(clock: _Clock) -> None:
    manager = _overtaken(_flow(seconds=60), "start", "stop")
    assert not manager._countdown_active("g", "cd")


def test_a_stop_overtaken_by_a_start_aborts_and_starts_again(clock: _Clock) -> None:
    manager = _overtaken(_flow(seconds=60), "stop", "start")
    assert manager._countdown_active("g", "cd")
    assert len(_published_to(manager, ABORTED_DP)) == 1  # the stop came first


def _idle_after_restart(flow: FlowData, values: dict[str, object] | None = None, before_show: object = None) -> LogicManager:
    """Restart into *flow*; *values* are the registry values by Read Object id."""
    manager = _manager()
    by_dp = {item.data["datapoint_id"]: (values or {}).get(item.id) for item in flow.nodes if item.type == "datapoint_read"}
    manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=by_dp.get(str(dp)), quality="good", ts=None)

    async def exercise() -> None:
        manager._graphs["g"] = ("G", True, flow)
        manager._adopt_persisted_countdowns(restart=True)
        manager._resume_countdowns()
        if before_show is not None:
            before_show(manager)  # type: ignore[operator]
        await manager._show_idle_countdowns()
        await _settle(manager)
        await _stop_tasks(manager)

    asyncio.run(exercise())
    return manager


def test_the_idle_state_reaches_levels_but_fires_no_pulse(clock: _Clock) -> None:
    pulse, running, copy = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    flow = _flow(
        {"persist_state": False},
        extra_nodes=[
            node("p", "datapoint_write", {"datapoint_id": str(pulse)}),
            node("inv", "not"),
            node("r", "datapoint_write", {"datapoint_id": str(running)}),
            node("again", "datapoint_read", {"datapoint_id": str(running)}),
            node("w_copy", "datapoint_write", {"datapoint_id": str(copy)}),
        ],
        extra_edges=[
            _edge("cd", "inv", "finished", "in1"),
            _edge("inv", "p", "out", "value"),
            _edge("cd", "r", "running", "value"),
            _edge("again", "w_copy", "value", "value"),
        ],
    )
    manager = _idle_after_restart(flow, {"again": True})
    assert _published_to(manager, running) == [(False, 1)]
    assert _published_to(manager, copy) == [(False, 1)]  # through the data point it feeds
    assert _published_to(manager, pulse) == []
    assert all(call.args[0].initialization for call in manager._event_bus.publish.await_args_list)


@pytest.mark.parametrize(("value", "shown"), [("Bereit", "Bereit"), (None, "00:00:00")])
def test_the_idle_text_after_a_restart_follows_its_input(clock: _Clock, value: str | None, shown: str) -> None:
    flow = _flow(
        {"persist_state": False},
        extra_nodes=[node("txt", "datapoint_read", {"datapoint_id": str(uuid.uuid4())})],
        extra_edges=[_edge("txt", "cd", "value", "default_text")],
    )
    assert _texts(_idle_after_restart(flow, {"txt": value})) == [shown]


def test_a_level_the_restart_pass_cannot_evaluate_counts_as_high(clock: _Clock) -> None:
    flow = _flow(
        {"persist_state": False},
        extra_nodes=[node("mem", "memory", {})],
        extra_edges=[_edge("mem", "cd", "out", "stop")],
    )
    manager = _idle_after_restart(flow, {"start": False})
    assert manager._countdowns["g"]["cd"] == CountdownState(prev_stop=True, unread={"stop"})


def test_a_level_behind_a_failing_block_counts_as_high_until_a_run_reads_it(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    execute = GraphExecutor.execute

    def failing(self: GraphExecutor, *args: object, **kwargs: object) -> dict:
        return execute(self, *args, **kwargs) | {"start": {"__error__": "boom"}}  # type: ignore[arg-type]

    monkeypatch.setattr(GraphExecutor, "execute", failing)
    manager = _manager()
    flow = _flow()
    manager._graphs["g"] = ("G", True, flow)
    manager._show_countdown_idle("g", "cd", flow)
    assert manager._countdowns["g"]["cd"] == CountdownState(prev_start=True, unread={"start"})


def test_a_countdown_started_before_the_idle_pass_is_not_shown_idle(clock: _Clock) -> None:
    def start(manager: LogicManager) -> None:
        manager._countdowns["g"] = {"cd": CountdownState(total_s=60, paused_left=60.0, paused=True)}

    assert _texts(_idle_after_restart(_flow({"persist_state": False}), before_show=start)) == []


def test_a_countdown_started_during_the_idle_writes_stops_them(clock: _Clock) -> None:
    running = uuid.uuid4()
    flow = _flow(
        {"persist_state": False},
        extra_nodes=[node("r", "datapoint_write", {"datapoint_id": str(running)})],
        extra_edges=[_edge("cd", "r", "running", "value")],
    )

    def start_on_first_write(manager: LogicManager) -> None:
        async def publish(_event: DataValueEvent) -> None:
            manager._countdowns["g"] = {"cd": CountdownState(total_s=60, paused_left=60.0, paused=True)}

        manager._event_bus.publish.side_effect = publish

    manager = _idle_after_restart(flow, before_show=start_on_first_write)
    assert _texts(manager) == ["00:00:00"]
    assert _published_to(manager, running) == []


def test_one_start_telegram_overtaken_by_another_event_counts_once(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow({"restart_policy": "extend"}, seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        start_dp = next(item for item in flow.nodes if item.id == "start").data["datapoint_id"]
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=True, quality="good", ts=None) if str(dp) == start_dp else None
        entered, release = asyncio.Event(), asyncio.Event()

        async def publish(event: DataValueEvent) -> None:
            if event.datapoint_id == TEXT_DP and not entered.is_set():
                entered.set()
                await release.wait()

        manager._event_bus.publish.side_effect = publish
        older = asyncio.create_task(send(manager, flow, "start", True))
        await asyncio.wait_for(entered.wait(), 2)
        await send(manager, flow, "pause", False)
        release.set()
        await older
        await _settle(manager)
        assert manager._countdowns["g"]["cd"].total_s == 60
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_newer_restart_keeps_its_duration(clock):
    async def exercise():
        manager = _manager()
        duration_dp = uuid.uuid4()
        flow = _flow(
            extra_nodes=[node("duration", "datapoint_read", {"datapoint_id": str(duration_dp)})],
            extra_edges=[_edge("duration", "cd", "value", "seconds")],
        )
        manager._graphs["g"] = ("G", True, flow)
        duration = 60
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=duration, quality="good") if str(dp) == str(duration_dp) else None
        entered = asyncio.Event()
        release = asyncio.Event()

        async def publish(event):
            if event.datapoint_id == TEXT_DP and not entered.is_set():
                entered.set()
                await release.wait()

        manager._event_bus.publish.side_effect = publish
        older = asyncio.create_task(send(manager, flow, "start", True))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            duration = 5
            await send(manager, flow, "start", True)
            assert manager._countdowns["g"]["cd"].total_s == 5
            release.set()
            await older
            await _settle(manager)
            assert manager._countdowns["g"]["cd"].total_s == 5
        finally:
            release.set()
            await older
            await _stop_tasks(manager)

    asyncio.run(exercise())


def test_two_repeated_starts_survive_unrelated_run_overtaking_both(clock):
    async def exercise():
        manager = _manager()
        flow = _flow(seconds=0)
        manager._graphs["g"] = ("G", True, flow)
        start_dp = next(item for item in flow.nodes if item.id == "start").data["datapoint_id"]
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=True, quality="good") if str(dp) == start_dp else None
        entered = asyncio.Event()
        release = asyncio.Event()
        blocked = 0

        async def publish(event):
            nonlocal blocked
            if event.datapoint_id == TEXT_DP and blocked < 2:
                blocked += 1
                if blocked == 2:
                    entered.set()
                await release.wait()

        manager._event_bus.publish.side_effect = publish
        starts = [asyncio.create_task(send(manager, flow, "start", True)) for _ in range(2)]
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await send(manager, flow, "pause", False)
            release.set()
            await asyncio.gather(*starts)
            await _settle(manager)
            assert len(_published_to(manager, FINISHED_DP)) == 2
        finally:
            release.set()
            await asyncio.gather(*starts)
            await _stop_tasks(manager)

    asyncio.run(exercise())


def test_restart_resets_outputs_with_unavailable_idle_text_source(clock):
    async def exercise():
        manager = _manager()
        running = uuid.uuid4()
        flow = _flow(
            {"persist_state": False, "idle_text": "Bereit"},
            extra_nodes=[
                node("memo", "memory"),
                node("r", "datapoint_write", {"datapoint_id": str(running)}),
            ],
            extra_edges=[
                _edge("memo", "cd", "out", "default_text"),
                _edge("cd", "r", "running", "value"),
            ],
        )

        async def load():
            manager._graphs["g"] = ("G", True, flow)

        manager._load_graphs = load
        await manager.start()
        try:
            await _settle(manager)
            assert (_texts(manager), _published_to(manager, running)) == (["Bereit"], [(False, 1)])
        finally:
            await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("handle", ["value", "changed"])
@pytest.mark.parametrize("through_text", [False, True])
def test_an_idle_text_without_a_known_source_falls_back_to_the_configured_one(clock: _Clock, handle: str, through_text: bool) -> None:
    """The source has no value (value) or only reports an event (changed)."""
    source = [_edge("txt", "cd", handle, "default_text")]
    if through_text:
        source = [_edge("txt", "join", handle, "in1"), _edge("join", "cd", "out", "default_text")]
    flow = _flow(
        {"persist_state": False, "idle_text": "Bereit"},
        extra_nodes=[node("txt", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}), node("join", "not", {})],
        extra_edges=source,
    )
    assert _texts(_idle_after_restart(flow, {"txt": None if handle == "value" else "x"})) == ["Bereit"]


def _slow_flow(policy: str, duration_dp: uuid.UUID) -> FlowData:
    """A sheet whose runs wait for a ping before they read the inputs."""
    return _flow(
        {"restart_policy": policy},
        extra_nodes=[
            node("duration", "datapoint_read", {"datapoint_id": str(duration_dp)}),
            node("ping_now", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
            node("ping", "host_check", {"host": "192.0.2.1"}),
        ],
        extra_edges=[_edge("duration", "cd", "value", "seconds"), _edge("ping_now", "ping", "value", "trigger")],
    )


@pytest.mark.parametrize(
    ("policy", "total"),
    [("restart", 5), ("ignore", 60), ("extend", 65), ("restart_if_longer", 60)],
)
def test_a_start_that_waited_for_a_ping_counts_in_its_place(clock: _Clock, monkeypatch: pytest.MonkeyPatch, policy: str, total: int) -> None:
    async def exercise() -> None:
        manager = _manager()
        duration_dp = uuid.uuid4()
        flow = _slow_flow(policy, duration_dp)
        manager._graphs["g"] = ("G", True, flow)
        duration = 60
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=duration, quality="good") if dp == duration_dp else None
        entered, release = asyncio.Event(), asyncio.Event()

        async def ping(*_args: object) -> tuple[bool, float]:
            entered.set()
            await release.wait()
            return True, 1.0

        monkeypatch.setattr("obs.logic.manager._ping_host", ping)
        both = {**_event("start", True), "ping_now": {"value": True, "changed": True}}
        older = asyncio.create_task(manager._execute_graph("g", "G", flow, both))
        await asyncio.wait_for(entered.wait(), 2)
        duration = 5
        await send(manager, flow, "start", True)
        assert manager._countdowns["g"]["cd"].total_s == 5
        assert manager._countdown_histories
        release.set()
        await older
        await _settle(manager)
        assert manager._countdowns["g"]["cd"].total_s == total
        assert not manager._countdown_histories and not manager._countdown_open_runs
        await _stop_tasks(manager)

    asyncio.run(exercise())


def _open_runs(manager: LogicManager, flow: FlowData, *runs: int, source: str = "start") -> None:
    manager._countdown_open_runs["g"] = {run: _CountdownRun(_countdown_now(), flow, frozenset({source})) for run in runs}


def _run_inputs(manager: LogicManager, flow: FlowData, run: int, output: dict[str, object], fresh: bool = False) -> None:
    cd = next(item for item in flow.nodes if item.id == "cd")
    manager._apply_countdown_inputs(
        "g", cd, {"_start": False, "_stop": False, "_pause": False, "_seconds": 0, **output}, 0, lambda _handle: fresh, run
    )


def test_a_pulse_sent_before_an_older_run_arrives_is_not_sent_twice(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow()
        manager._graphs["g"] = ("G", True, flow)
        _open_runs(manager, flow, 1, 2)
        _run_inputs(manager, flow, 3, {"_start": True})  # a high level read back: 0 s, done at once
        await manager._run_countdown_graph("g", "cd", manager._countdowns["g"]["cd"], 0)
        assert len(_published_to(manager, FINISHED_DP)) == 1
        for run in (1, 2):  # the two telegrams behind it
            manager._close_countdown_run("g", run)
            _run_inputs(manager, flow, run, {"_start": True}, fresh=True)
        assert [pulse for pulse, _depth in manager._countdowns["g"]["cd"].pulses] == ["finished"]
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_pulse_taken_back_is_owed_after_a_replay_too(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        _open_runs(manager, flow, 1)
        state = CountdownState(pulses=[("aborted", 1)])
        manager._countdowns["g"] = {"cd": state}
        _run_inputs(manager, flow, 2, {})
        manager._execute_graph = AsyncMock(side_effect=asyncio.CancelledError)  # type: ignore[method-assign]
        with pytest.raises(asyncio.CancelledError):
            await manager._run_countdown_graph("g", "cd", state, 0)
        _run_inputs(manager, flow, 1, {})
        assert state.pulses == [("aborted", 1)]
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_removing_the_pause_wire_outlives_an_older_run(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        _open_runs(manager, flow, 1)
        _run_inputs(manager, flow, 2, {"_start": True, "_seconds": 60, "_pause": True})
        manager._graphs["g"] = ("G", True, flow.model_copy(update={"edges": [e for e in flow.edges if e.targetHandle != "pause"]}))
        manager._resume_countdowns()
        assert not manager._countdown_histories
        assert manager._countdowns["g"]["cd"].target == clock.now + 60
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("saved_away", [False, True])
def test_a_run_that_wrote_outdated_values_has_the_state_shown_again(clock: _Clock, saved_away: bool) -> None:
    """The countdown ends while an unrelated run is still writing it as running."""

    async def exercise() -> None:
        manager = _manager()
        running = uuid.uuid4()
        flow = _flow(
            seconds=60,
            extra_nodes=[node("r", "datapoint_write", {"datapoint_id": str(running)})],
            extra_edges=[_edge("cd", "r", "running", "value")],
        )
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await send(manager, flow, "start", False)
        await _settle(manager)
        entered, release = asyncio.Event(), asyncio.Event()

        async def publish(event: DataValueEvent) -> None:
            if event.datapoint_id == TEXT_DP and not entered.is_set():
                entered.set()
                await release.wait()

        manager._event_bus.publish.side_effect = publish
        slow = asyncio.create_task(send(manager, flow, "pause", False))
        await asyncio.wait_for(entered.wait(), 2)
        clock.now += 60
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        assert "g" not in manager._countdowns
        if saved_away:
            manager._graphs["g"] = ("G", True, flow.model_copy(update={"nodes": [n for n in flow.nodes if n.id != "cd"]}))
        release.set()
        await slow
        await _settle(manager)
        assert _published_to(manager, running)[-1][0] is False
        assert "g" not in manager._countdowns
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("policy", engine.RESTART_POLICIES)
def test_any_order_of_completion_gives_the_result_of_the_order_of_arrival(policy: str) -> None:
    rng = random.Random(1165)
    for _ in range(400):
        levels = (None, False, True, True)
        runs = [
            engine.Inputs(
                start=rng.choice(levels),
                stop=rng.choice(levels[:3]) if rng.random() < 0.3 else False,
                pause=rng.choice(levels[:3]),
                start_event=rng.random() < 0.5,
                stop_event=rng.random() < 0.5,
                duration=rng.choice((0, 5, 60)),
                policy=policy,
            )
            for _ in range(5)
        ]
        first = CountdownState(prev_start=rng.random() < 0.5)
        expected, state = deepcopy(first), deepcopy(first)
        for inputs in runs:
            engine.apply(expected, inputs, 1000.0)
        history = engine.History(state)
        waiting = set(range(5))
        for run in rng.sample(range(5), 5):
            history.add(state, run, runs[run], 1000.0)
            waiting.discard(run)
            history.forget_before(min(waiting, default=5))
        assert state == expected


def test_a_replayed_countdown_that_is_over_by_now_has_finished() -> None:
    state = CountdownState()
    history = engine.History(state)
    history.add(state, 2, engine.Inputs(), 1000.0)
    history.add(state, 1, engine.Inputs(start=True, duration=5), 1010.0)
    assert state == CountdownState(prev_start=True, pulses=[("finished", 0)])


def test_a_sheet_deleted_while_a_run_writes_leaves_nothing_behind(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        entered, release = asyncio.Event(), asyncio.Event()

        async def publish(_event: DataValueEvent) -> None:
            entered.set()
            await release.wait()

        manager._event_bus.publish.side_effect = publish
        slow = asyncio.create_task(send(manager, flow, "start", True))
        await asyncio.wait_for(entered.wait(), 2)
        manager.remove_graph("g")
        release.set()
        await slow
        assert (manager._countdowns, manager._countdown_tasks, manager._countdown_pending) == ({}, {}, {})
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_late_level_over_a_removed_wire_is_low(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        without_pause = flow.model_copy(update={"edges": [e for e in flow.edges if e.targetHandle != "pause"]})
        manager._graphs["g"] = ("G", True, without_pause)
        _run_inputs(manager, flow, 1, {"_start": True, "_seconds": 60, "_pause": True})
        assert manager._countdowns["g"]["cd"].target == clock.now + 60
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_the_history_ends_with_the_last_overtaken_run(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        _open_runs(manager, flow, 1, 3)
        _run_inputs(manager, flow, 2, {"_start": True, "_seconds": 60})
        _open_runs(manager, flow, 3)  # a newer run is still on its way
        _run_inputs(manager, flow, 1, {})
        assert not manager._countdown_histories
        assert manager._countdowns["g"]["cd"].total_s == 60
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_pulse_taken_back_after_it_was_noted_as_sent_is_owed_again() -> None:
    state = CountdownState()
    history = engine.History(state)
    history.add(state, 2, engine.Inputs(start=True), 1000.0)
    history.sent("finished")
    history.unsent("finished", 0)
    history.add(state, 1, engine.Inputs(), 1000.0)
    assert state.pulses == [("finished", 0)]


def test_restoring_a_configuration_drops_the_countdowns_of_the_old_sheet(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow(seconds=60))
        manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 60)}
        manager._resume_countdowns()
        await manager.reset_node_state("g")
        assert (manager._countdowns, manager._countdown_tasks) == ({}, {})
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_pulse_taken_along_before_the_history_began_is_owed_again() -> None:
    state = CountdownState()
    history = engine.History(state)
    history.add(state, 2, engine.Inputs(), 1000.0)
    history.unsent("aborted", 1)
    history.add(state, 1, engine.Inputs(), 1000.0)
    assert state.pulses == [("aborted", 1)]


def test_stop_overtaken_by_expiry_emits_only_aborted(clock, monkeypatch):
    async def exercise():
        manager = _manager()
        flow = _flow(
            seconds=5,
            extra_nodes=[node("ping", "host_check", {"host": "192.0.2.1"})],
            extra_edges=[_edge("stop", "ping", "value", "trigger")],
        )
        manager._graphs["g"] = ("G", True, flow)
        entered, release = asyncio.Event(), asyncio.Event()

        async def ping(*_args):
            entered.set()
            await release.wait()
            return True, 1.0

        monkeypatch.setattr("obs.logic.manager._ping_host", ping)
        await send(manager, flow, "start", True)
        await _settle(manager)
        clock.now += 1
        stopped = asyncio.create_task(send(manager, flow, "stop", True))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            clock.now += 1
            await send(manager, flow, "pause", False)
            clock.now += 3
            manager._countdown_wakes[("g", "cd")].set()
            await _settle(manager)
            release.set()
            await stopped
            await _settle(manager)
            counts = (len(_published_to(manager, ABORTED_DP)), len(_published_to(manager, FINISHED_DP)))
            assert counts == (1, 0)
        finally:
            release.set()
            await stopped
            await _stop_tasks(manager)

    asyncio.run(exercise())


def test_countdown_expires_while_unrelated_write_is_still_pending():
    async def exercise():
        manager = _manager()
        unrelated = uuid.uuid4()
        flow = _flow(
            seconds=1,
            extra_nodes=[
                node("number", "const_value", {"value": "1", "data_type": "number"}),
                node("write", "datapoint_write", {"datapoint_id": str(unrelated)}),
            ],
            extra_edges=[_edge("number", "write", "value", "value")],
        )
        manager._graphs["g"] = ("G", True, flow)
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def publish(event):
            if event.datapoint_id == unrelated and not entered.is_set():
                entered.set()
                await release.wait()
            if event.datapoint_id == FINISHED_DP:
                finished.set()

        manager._event_bus.publish.side_effect = publish
        started = asyncio.create_task(send(manager, flow, "start", True))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await asyncio.sleep(1.3)
            delivered_before_write_returned = finished.is_set()
            release.set()
            await started
            await asyncio.wait_for(finished.wait(), 3)
            assert delivered_before_write_returned
        finally:
            release.set()
            await started
            await _stop_tasks(manager)

    asyncio.run(exercise())


def test_late_write_cannot_restore_an_old_remaining_time(clock):
    async def exercise():
        manager = _manager()
        wait_dp = uuid.uuid4()
        flow = _flow(
            {"output_interval_s": 30},
            seconds=60,
            extra_nodes=[
                node("num", "const_value", {"value": "0", "data_type": "number"}),
                node("wait", "datapoint_write", {"datapoint_id": str(wait_dp)}),
            ],
            extra_edges=[_edge("num", "wait", "value", "value")],
        )
        flow.nodes.sort(key=lambda item: item.id != "wait")
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        entered, release = asyncio.Event(), asyncio.Event()

        async def publish(event):
            if event.datapoint_id == wait_dp and not entered.is_set():
                entered.set()
                await release.wait()

        manager._event_bus.publish.side_effect = publish
        older = asyncio.create_task(send(manager, flow, "pause", False))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            clock.now += 30
            manager._countdown_wakes[("g", "cd")].set()
            await _settle(manager)
            assert _texts(manager)[-1] == "00:00:30"
            release.set()
            await older
            await _settle(manager)
            assert _texts(manager)[-1] == "00:00:30"
        finally:
            release.set()
            await older
            await _stop_tasks(manager)

    asyncio.run(exercise())


class _Gate:
    """Blocks the first call until it is opened."""

    def __init__(self) -> None:
        self.entered, self.release = asyncio.Event(), asyncio.Event()

    async def __call__(self, *_args: object) -> tuple[bool, float]:
        if not self.entered.is_set():
            self.entered.set()
            await self.release.wait()
        return True, 1.0


def _with_ping(source: str, *, policy: str = "restart", seconds: float = 5) -> FlowData:
    """A sheet in which an event on *source* makes the run wait for a ping."""
    nodes = [node("ping", "host_check", {"host": "192.0.2.1"})]
    if source == "other":
        nodes.append(node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}))
    return _flow({"restart_policy": policy}, seconds=seconds, extra_nodes=nodes, extra_edges=[_edge(source, "ping", "value", "trigger")])


def _wait_past_the_end(monkeypatch: pytest.MonkeyPatch, clock: _Clock, source: str, overrides: dict | None = None, seconds: float = 5) -> tuple:
    """An event on *source* arrives after 1 s, its run reads the inputs after the end; pulses before and after that."""
    manager = _manager()

    async def exercise() -> tuple:
        flow = _with_ping(source, seconds=seconds)
        manager._graphs["g"] = ("G", True, flow)
        gate = _Gate()
        monkeypatch.setattr("obs.logic.manager._ping_host", gate)
        await send(manager, flow, "start", True)
        await _settle(manager)

        def counts() -> tuple[int, int]:
            return len(_published_to(manager, ABORTED_DP)), len(_published_to(manager, FINISHED_DP))

        clock.now += 1
        waiting = asyncio.create_task(manager._execute_graph("g", "G", flow, _event(source, True) if overrides is None else overrides))
        await asyncio.wait_for(gate.entered.wait(), 2)
        clock.now += 4.5
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        before = counts()
        gate.release.set()
        await waiting
        await _settle(manager)
        left = manager._countdowns.get("g", {}).get("cd", CountdownState()).paused_left
        await _stop_tasks(manager)
        return before, counts(), left

    return asyncio.run(exercise())


def test_a_stop_counts_from_its_arrival(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _wait_past_the_end(monkeypatch, clock, "stop") == ((0, 0), (1, 0), None)


def test_a_pause_counts_from_its_arrival(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _wait_past_the_end(monkeypatch, clock, "pause") == ((0, 0), (0, 0), 4.0)


def test_a_run_that_cannot_reach_the_inputs_does_not_hold_the_end(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _wait_past_the_end(monkeypatch, clock, "other") == ((0, 1), (0, 1), None)


def test_only_runs_already_on_their_way_hold_a_pulse(clock: _Clock) -> None:
    """A steady flow of newer events must not hold it for ever; a running countdown ticks on."""

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 60, pulses=[("aborted", 0)])}
        _open_runs(manager, flow, 1000)
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        assert _texts(manager)[-1] == "00:01:00" and _published_to(manager, ABORTED_DP) == []
        assert manager._countdowns_held == {("g", "cd")}
        _open_runs(manager, flow, 1000, 2000)
        manager._countdown_open_runs["other"] = {5: manager._countdown_open_runs["g"][1000]}
        manager._close_countdown_run("other", 5)  # another sheet's run wakes nothing here
        assert not manager._countdown_wakes[("g", "cd")].is_set()
        manager._close_countdown_run("g", 1000)
        await _settle(manager)
        assert len(_published_to(manager, ABORTED_DP)) == 1
        assert not manager._countdowns_held
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_run_of_the_whole_sheet_may_feed_every_countdown() -> None:
    assert _CountdownRun(0.0, _flow(), frozenset()).may_feed("cd")
    assert not _CountdownRun(0.0, _flow(), frozenset()).may_feed("secs")


@pytest.mark.parametrize(
    ("output", "through", "written"),
    [
        ("running", None, False),  # a level the newer run replaced
        ("running", "not", False),
        ("running", "or", True),  # joined with the pulse
        ("running", "change_filter", True),  # reports an event of this run
        ("running", "edge_detect", True),
        ("finished", None, True),  # a pulse no other run repeats
        ("total", None, True),  # unchanged by the newer run
    ],
)
@pytest.mark.parametrize("as_trigger", [False, True])
def test_an_older_run_drops_only_levels_a_newer_one_replaced(
    clock: _Clock, output: str, through: str | None, written: bool, as_trigger: bool
) -> None:
    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        source = ("cd", output) if output != "total" else ("secs", "value")
        nodes = [node("w_t", "datapoint_write", {"datapoint_id": str(target)})]
        edges = []
        if through:
            nodes.append(node("mid", through, {}))
            edges.append(_edge(*source[:1], "mid", source[1], "in" if through in ("change_filter", "edge_detect") else "in1"))
            if through == "or":
                edges.append(_edge("cd", "mid", "finished", "in2"))
            source = ("mid", {"change_filter": "changed", "edge_detect": "rising"}.get(through, "out"))
        edges.append(_edge(source[0], "w_t", source[1], "trigger" if as_trigger else "value"))
        if as_trigger:
            edges.append(_edge("secs", "w_t", "value", "value"))
        flow = _flow(seconds=60, extra_nodes=nodes, extra_edges=edges)
        manager._graphs["g"] = ("G", True, flow)
        clock_view = {"remaining_s": 30, "total_s": 60, "running": through != "not", "finished": True}
        manager._countdown_views = lambda *_args: {"cd": clock_view}  # type: ignore[method-assign]
        manager._hysteresis["g"] = {"mid": {"value": False}} if through in ("change_filter", "edge_detect") else {}
        newer = {handle: None for handle in ("running", "text")}
        manager._note_countdown_writes("g", "cd", (10**6, 10**6), newer)
        await manager._execute_graph("g", "G", flow, _event("pause", False))
        assert bool(_published_to(manager, target)) is written
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("removed", [False, True])
def test_a_write_under_way_when_a_newer_run_wrote_is_repeated(clock: _Clock, removed: bool) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        gate = _Gate()

        async def publish(event: DataValueEvent) -> None:
            if event.datapoint_id == TEXT_DP:
                await gate()

        manager._event_bus.publish.side_effect = publish
        older = asyncio.create_task(send(manager, flow, "pause", False))
        await asyncio.wait_for(gate.entered.wait(), 2)
        await send(manager, flow, "start", True)
        await _settle(manager)
        shown = len(_texts(manager))
        if removed:
            manager._graphs["g"] = ("G", True, flow.model_copy(update={"nodes": [n for n in flow.nodes if n.id != "cd"]}))
        gate.release.set()
        await older
        await _settle(manager)
        assert _texts(manager)[shown:] == ([] if removed else ["00:01:00"])
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_failed_run_replaces_no_level() -> None:
    manager = _manager()
    manager._note_countdown_writes("g", "cd", (2, 2), {"__error__": "boom"})
    assert manager._countdown_written == {}
    manager._note_countdown_writes("g", "cd", (2, 2), {"running": True})
    manager._note_countdown_writes("g", "cd", (1, 1), {"running": False})
    assert manager._countdown_stale_handles("g", "cd", (1, 1), {"running": False}) == {"running"}


@pytest.mark.parametrize(("block", "handle"), [("change_filter", "changed"), ("edge_detect", "rising")])
@pytest.mark.parametrize("idle_text", [False, True])
def test_a_filter_behind_a_level_fires_while_an_input_never_had_a_value(clock: _Clock, block: str, handle: str, idle_text: bool) -> None:
    """The stop object (and the idle text) was never written; "running" does not depend on it."""

    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        nodes = [node("mid", block, {}), node("w_t", "datapoint_write", {"datapoint_id": str(target)})]
        edges = [_edge("cd", "mid", "running", "in"), _edge("mid", "w_t", handle, "trigger"), _edge("secs", "w_t", "value", "value")]
        if idle_text:
            nodes.append(node("txt", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}))
            edges.append(_edge("txt", "cd", "value", "default_text"))
        flow = _flow(seconds=60, extra_nodes=nodes, extra_edges=edges)
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "pause", False)
        await _settle(manager)
        idle = len(_published_to(manager, target))
        await send(manager, flow, "start", True)
        await _settle(manager)
        assert len(_published_to(manager, target)) == idle + 1
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_filter_behind_the_idle_text_waits_for_the_ping_that_sets_it(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        flow = _flow(
            extra_nodes=[
                node("ping", "host_check", {"host": "192.0.2.1"}),
                node("mid", "change_filter", {}),
                node("w_t", "datapoint_write", {"datapoint_id": str(target)}),
            ],
            extra_edges=[
                _edge("pause", "ping", "value", "trigger"),
                _edge("ping", "cd", "latency_ms", "default_text"),
                _edge("cd", "mid", "text", "in"),
                _edge("mid", "w_t", "changed", "trigger"),
                _edge("mid", "w_t", "out", "value"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        monkeypatch.setattr("obs.logic.manager._ping_host", AsyncMock(return_value=(True, 7.0)))
        await send(manager, flow, "pause", True)
        await _settle(manager)
        assert [value for value, _depth in _published_to(manager, target)] == ["7.0"]
        await _stop_tasks(manager)

    asyncio.run(exercise())


def _pulsed_flow(kind: str, *, through: str | None, target: str = "start", config: dict | None = None) -> tuple[FlowData, list[dict]]:
    """A pulse source (*through* a relay block) → *target* of a 600 s countdown, and the events of one pulse."""
    source, pulse_handle, events = {
        "cron": (node("src", "timer_cron", {"cron": "0 0 1 1 *"}), "trigger", [{"src": {"trigger": True}}]),
        "filter": (node("src", "change_filter"), "changed", []),
        "edge": (node("src", "edge_detect"), "rising", [_event("read", False), _event("read", True)]),
        "telegram": (node("src", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}), "changed", [_event("src", True)]),
    }[kind]
    last = ("relay", "out") if through else ("src", pulse_handle)
    flow = FlowData.model_validate(
        {
            "nodes": [
                source,
                node("read", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                *([node("relay", through)] if through else []),
                node("secs", "const_value", {"value": "600", "data_type": "number"}),
                node("cd", "countdown", {"output_interval_s": 3600, **(config or {})}),
                node("w_run", "datapoint_write", {"datapoint_id": str(TEXT_DP)}),
            ],
            "edges": [
                *([_edge("read", "src", "value", "in")] if kind in ("filter", "edge") else []),
                *([_edge("src", "relay", pulse_handle, "in1")] if through else []),
                _edge(last[0], "cd", last[1], target),
                _edge("secs", "cd", "value", "seconds"),
                _edge("cd", "w_run", "running", "value"),
            ],
        }
    )
    return flow, events


@pytest.mark.parametrize("through", [None, "or"])
@pytest.mark.parametrize("kind", ["cron", "filter", "edge", "telegram"])
def test_every_pulse_starts_even_without_a_run_in_between(clock: _Clock, kind: str, through: str | None) -> None:
    """A start that changes nothing shows nothing, so no run lowers the input before the next pulse."""

    async def exercise() -> None:
        manager = _manager()
        flow, events = _pulsed_flow(kind, through=through, config={"restart_policy": "restart_if_longer"})
        manager._graphs["g"] = ("G", True, flow)
        begin = clock.now
        for number, seconds in enumerate((0, 0, 10)):
            clock.now += seconds
            for event in events or [_event("read", number + 1)]:
                await manager._execute_graph("g", "G", flow, event)
            await _settle(manager)
        assert manager._countdowns["g"]["cd"].target == begin + 610
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_every_pulse_of_a_burst_counts_while_a_write_is_pending(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow, events = _pulsed_flow("cron", through="or", config={"restart_policy": "extend"})
        manager._graphs["g"] = ("G", True, flow)
        release = asyncio.Event()

        async def publish(_event: object) -> None:
            await release.wait()

        manager._event_bus.publish.side_effect = publish
        runs = []
        for _ in range(3):
            runs.append(asyncio.create_task(manager._execute_graph("g", "G", flow, events[0])))
            await _settle(manager)
        release.set()
        await asyncio.gather(*runs)
        await _settle(manager)
        assert manager._countdowns["g"]["cd"].total_s == 1800
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("target", ["start", "stop"])
@pytest.mark.parametrize("kind", ["filter", "edge", "cron", "telegram"])
def test_a_pulse_that_did_not_fire_is_no_level_behind_a_not(clock: _Clock, kind: str, target: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow, _events = _pulsed_flow(kind, through="not", target=target)
        manager._graphs["g"] = ("G", True, flow)
        if target == "stop":
            manager._countdowns["g"] = {"cd": CountdownState(total_s=600, target=clock.now + 600)}
        await manager._execute_graph("g", "G", flow, _event("other", 1))
        await _settle(manager)
        assert manager._countdown_active("g", "cd") is (target == "stop")
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("kind", ["cron", "filter"])
def test_a_pulse_on_start_is_no_event_for_a_held_stop(clock: _Clock, kind: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow, events = _pulsed_flow(kind, through=None)
        data = flow.model_dump()
        data["edges"].append(_edge("other", "cd", "value", "stop"))
        flow = FlowData.model_validate(data)
        manager._graphs["g"] = ("G", True, flow)
        manager._countdowns["g"] = {"cd": CountdownState(prev_stop=True)}
        event = events[0] if events else _event("read", 1)
        await manager._execute_graph("g", "G", flow, {**event, "other": {"value": True, "changed": False}})
        await _settle(manager)
        assert manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_held_value_behind_a_pulsed_filter_is_no_event(clock: _Clock) -> None:
    """A pulse reaches the second filter, but its "out" is a level: held true, it starts once."""

    async def exercise() -> None:
        manager = _manager()
        flow = FlowData.model_validate(
            {
                "nodes": [
                    node("read", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                    node("first", "change_filter"),
                    node("second", "change_filter"),
                    node("secs", "const_value", {"value": "600", "data_type": "number"}),
                    node("cd", "countdown", {"output_interval_s": 3600}),
                ],
                "edges": [
                    _edge("read", "first", "value", "in"),
                    _edge("first", "second", "changed", "in"),
                    _edge("second", "cd", "out", "start"),
                    _edge("secs", "cd", "value", "seconds"),
                ],
            }
        )
        manager._graphs["g"] = ("G", True, flow)
        begin = clock.now
        for number in range(2):
            await manager._execute_graph("g", "G", flow, _event("read", number))
            await _settle(manager)
            clock.now += 10
        assert manager._countdowns["g"]["cd"].target == begin + 600
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_relayed_level_keeps_newer_remaining_time(clock):
    async def exercise():
        manager = _manager()
        wait_dp = uuid.uuid4()
        flow = _flow(
            {"output_interval_s": 30},
            seconds=60,
            extra_nodes=[
                node("filter", "change_filter"),
                node("num", "const_value", {"value": "0", "data_type": "number"}),
                node("wait", "datapoint_write", {"datapoint_id": str(wait_dp)}),
            ],
            extra_edges=[_edge("num", "wait", "value", "value"), _edge("cd", "filter", "text", "in"), _edge("filter", "w_text", "out", "value")],
        )
        flow.nodes.sort(key=lambda item: item.id != "wait")
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        entered, release = asyncio.Event(), asyncio.Event()

        async def publish(event):
            if event.datapoint_id == wait_dp and not entered.is_set():
                entered.set()
                await release.wait()

        manager._event_bus.publish.side_effect = publish
        older = asyncio.create_task(send(manager, flow, "pause", False))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            clock.now += 30
            manager._countdown_wakes[("g", "cd")].set()
            await _settle(manager)
            assert _texts(manager)[-1] == "00:00:30"
            release.set()
            await older
            await _settle(manager)
            assert _texts(manager)[-1] == "00:00:30"
        finally:
            release.set()
            await older
            await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("target", ["start", "stop"])
def test_inactive_cron_does_not_act_through_not(clock, target):
    async def exercise():
        manager = _manager()
        flow, _events = _pulsed_flow("cron", through="not", target=target)
        manager._graphs["g"] = ("G", True, flow)
        if target == "stop":
            manager._countdowns["g"] = {"cd": CountdownState(total_s=600, target=clock.now + 600)}
        try:
            await send(manager, flow, "other", 1)
            await _settle(manager)
            assert manager._countdown_active("g", "cd") is (target == "stop")
        finally:
            await _stop_tasks(manager)

    asyncio.run(exercise())


def _guarded_flow(kind: str) -> tuple[FlowData, list[dict]]:
    """AND(NOT pulse, other) → start: the pulse only keeps a start away while it fires."""
    flow, events = _pulsed_flow(kind, through="not")
    data = flow.model_dump()
    data["nodes"] += [node("both", "and"), node("third", "datapoint_read", {"datapoint_id": str(uuid.uuid4())})]
    data["edges"] = [edge for edge in data["edges"] if edge["targetHandle"] != "start"] + [
        _edge("relay", "both", "out", "in1"),
        _edge("other", "both", "value", "in2"),
        _edge("both", "cd", "out", "start"),
    ]
    return FlowData.model_validate(data), events or [_event("read", 1)]


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("kind", ["cron", "filter", "edge", "telegram"])
def test_a_rise_of_the_resting_level_starts_once(clock: _Clock, kind: str, known: bool) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow, pulse = _guarded_flow(kind)
        manager._graphs["g"] = ("G", True, flow)
        begin = clock.now
        other = uuid.UUID(next(item for item in flow.nodes if item.id == "other").data["datapoint_id"])
        if known:
            await manager._execute_graph("g", "G", flow, _event("other", False))
        # Every later run reads the object as it stands.
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=True, ts=None, quality="good") if dp == other else None
        await manager._execute_graph("g", "G", flow, _event("other", True))
        await _settle(manager)
        assert manager._countdowns["g"]["cd"].target == begin + 600
        # Neither an unrelated event nor the end of a pulse is a new rise.
        for event in (_event("third", 1), *pulse, _event("third", 2)):
            clock.now += 10
            await manager._execute_graph("g", "G", flow, event)
            await _settle(manager)
        assert manager._countdowns["g"]["cd"].target == begin + 600
        # It falls and rises once more, now without an event of its own.
        for value in (False, True):
            manager._registry.get_value.side_effect = lambda dp, value=value: (
                SimpleNamespace(value=value, ts=None, quality="good") if dp == other else None
            )
            clock.now += 10
            await manager._execute_graph("g", "G", flow, _event("third", 3))
            await _settle(manager)
        assert manager._countdowns["g"]["cd"].target == clock.now + 600
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_save_forgets_the_resting_levels(clock: _Clock) -> None:
    """Rewired to a NOT, the input rests at true: that is no rise from what it was before."""

    async def exercise() -> None:
        manager = _manager()
        flow, _events = _guarded_flow("cron")
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("other", False))
        rewired, _events = _pulsed_flow("cron", through="not")
        manager._graphs["g"] = ("G", True, rewired)
        manager._resume_countdowns()
        await manager._execute_graph("g", "G", rewired, _event("other", 1))
        await _settle(manager)
        assert not manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("block", ["timer_delay", "countdown"])
def test_a_change_event_behind_an_outdated_level_is_kept(clock: _Clock, block: str) -> None:
    """The filter's "changed" of an older run is an event no other run repeats; its "out" is only a level."""

    async def exercise() -> None:
        manager = _manager()
        wait_dp, event_dp = uuid.uuid4(), uuid.uuid4()
        flow = _flow(
            {"output_interval_s": 30},
            seconds=60,
            extra_nodes=[
                node("filter", "change_filter"),
                node("num", "const_value", {"value": "7", "data_type": "number"}),
                node("wait", "datapoint_write", {"datapoint_id": str(wait_dp)}),
                node("event", "datapoint_write", {"datapoint_id": str(event_dp)}),
                node("next", block, {"delay_s": 600}),
            ],
            extra_edges=[
                _edge("cd", "wait", "remaining_s", "value"),
                _edge("cd", "filter", "text", "in"),
                _edge("filter", "event", "changed", "trigger"),
                _edge("num", "event", "value", "value"),
                _edge("filter", "next", "changed", "trigger" if block == "timer_delay" else "start"),
                *([_edge("secs", "next", "value", "seconds")] if block == "countdown" else []),
            ],
        )
        flow.nodes.sort(key=lambda item: item.id != "wait")
        manager._graphs["g"] = ("G", True, flow)
        entered, release = asyncio.Event(), asyncio.Event()

        async def publish(event: DataValueEvent) -> None:
            if event.datapoint_id == wait_dp and event.logic_depth == 2 and not entered.is_set():
                entered.set()
                await release.wait()

        manager._event_bus.publish.side_effect = publish
        await send(manager, flow, "start", True)  # its own run then shows 00:01:00 and hangs in "wait"
        await asyncio.wait_for(entered.wait(), 2)
        await send(manager, flow, "stop", True)  # shows 00:00:00 meanwhile, in the run with "aborted"
        async with asyncio.timeout(2):
            while _texts(manager)[-1:] != ["00:00:00"] or manager._countdown_pending:
                await asyncio.sleep(0)
        before = len(_published_to(manager, event_dp))
        release.set()
        await _settle(manager)
        assert len(_published_to(manager, event_dp)) == before + 1
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


def test_a_missing_value_leaves_the_resting_level_alone() -> None:
    """A block feeding the input that fails once and recovers is no rise."""
    state = CountdownState()
    for level in (True, None, True):
        engine.apply(state, engine.Inputs(start=level, start_rest="rests", duration=60), 0.0)
        assert not state.active and not state.prev_start
    assert state.rest == {"start": True}


@pytest.mark.parametrize("kind", ["filter", "edge"])
def test_a_telegram_that_fires_no_pulse_is_no_start_behind_a_not(clock: _Clock, kind: str) -> None:
    """Not even as the first event the sheet sees."""

    async def exercise() -> None:
        manager = _manager()
        flow, _events = _pulsed_flow(kind, through="not")
        manager._graphs["g"] = ("G", True, flow)
        if kind == "filter":
            manager._hysteresis["g"] = {"src": {"value": 1}}
        await manager._execute_graph("g", "G", flow, _event("read", kind == "filter"))
        await _settle(manager)
        assert not manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_the_end_of_a_pulse_behind_a_hysteresis_is_no_start(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow, events = _pulsed_flow("cron", through="not")
        data = flow.model_dump()
        data["nodes"].append(node("hyst", "hysteresis", {"threshold_on": 1, "threshold_off": 0}))
        data["edges"] = [edge for edge in data["edges"] if edge["targetHandle"] != "start"] + [
            _edge("relay", "hyst", "out", "value"),
            _edge("hyst", "cd", "out", "start"),
        ]
        flow = FlowData.model_validate(data)
        manager._graphs["g"] = ("G", True, flow)
        for event in (events[0], _event("other", 1)):
            await manager._execute_graph("g", "G", flow, event)
            await _settle(manager)
        assert not manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_repeated_level_is_no_start_after_a_pulse(clock: _Clock) -> None:
    """The object's "changed" feeds another block: its value stays a level for the countdown."""

    async def exercise() -> None:
        manager = _manager()
        flow, pulse = _guarded_flow("cron")
        data = flow.model_dump()
        data["edges"].append(_edge("other", "w_run", "changed", "trigger"))
        flow = FlowData.model_validate(data)
        manager._graphs["g"] = ("G", True, flow)
        manager._registry.get_value.side_effect = lambda _dp: SimpleNamespace(value=True, ts=None, quality="good")
        begin = clock.now
        for event in (_event("other", True), *pulse, _event("other", True)):
            await manager._execute_graph("g", "G", flow, event)
            clock.now += 10
        assert manager._countdowns["g"]["cd"].target == begin + 600
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("policy", ["extend", "restart_if_longer"])
def test_a_rise_right_after_a_pulse_starts_too(clock: _Clock, policy: str) -> None:
    """OR(pulse, motion): the pulse changed nothing, so no run lowered the input before the motion."""

    async def exercise() -> None:
        manager = _manager()
        flow, pulse = _pulsed_flow("cron", through="or", config={"restart_policy": policy})
        data = flow.model_dump()
        data["edges"].append(_edge("other", "relay", "value", "in2"))
        flow = FlowData.model_validate(data)
        manager._graphs["g"] = ("G", True, flow)
        manager._ensure_countdown_task = MagicMock()  # no run in between
        begin = clock.now
        await manager._execute_graph("g", "G", flow, _event("other", False))
        await manager._execute_graph("g", "G", flow, pulse[0])
        clock.now += 10
        for _ in range(2):  # the repeated level is no second start
            await manager._execute_graph("g", "G", flow, _event("other", True))
        assert manager._countdowns["g"]["cd"].target == (begin + 1200 if policy == "extend" else begin + 610)

    asyncio.run(exercise())


def test_a_level_that_rose_together_with_a_pulse_starts_once(clock: _Clock) -> None:
    """OR(filter.changed, filter.in): one telegram, one start."""

    async def exercise() -> None:
        manager = _manager()
        flow, _events = _pulsed_flow("filter", through="or", config={"restart_policy": "extend"})
        data = flow.model_dump()
        data["edges"].append(_edge("read", "relay", "value", "in2"))
        flow = FlowData.model_validate(data)
        manager._graphs["g"] = ("G", True, flow)
        manager._ensure_countdown_task = MagicMock()
        read = {"read": {"value": True, "changed": False}}
        for _ in range(2):  # the filter's first value is a pulse, then the input rests at false
            await manager._execute_graph("g", "G", flow, {"read": {"value": False, "changed": False}, **_event("other", 1)})
        state = manager._countdowns["g"]["cd"]
        before = state.total_s
        await manager._execute_graph("g", "G", flow, _event("read", True))
        await manager._execute_graph("g", "G", flow, _event("read", True))  # unchanged: the filter does not fire
        await manager._execute_graph("g", "G", flow, {**read, **_event("other", 2)})
        assert manager._countdowns["g"]["cd"].total_s == before + 600

    asyncio.run(exercise())


def test_a_waiting_run_notes_the_resting_level_in_its_place(clock: _Clock) -> None:
    """The motion rose before it fell, whichever run finishes first."""
    motion = {level: engine.Inputs(start=level, start_rest="reached", duration=60) for level in (False, True)}
    state = CountdownState(rest={"start": False})
    history = engine.History(state)
    history.add(state, 2, motion[False], 0.0)
    history.add(state, 1, motion[True], 0.0)
    assert state.total_s == 60 and state.rest == {"start": False}
    assert not history.forget_before(3)
    history.forget_rest()
    assert not history._base.rest


def test_a_level_a_pulse_left_behind_starts_once(clock: _Clock) -> None:
    """A Gate the pulse opened for one run keeps the value: no second start."""

    async def exercise() -> None:
        manager = _manager()
        flow, pulse = _pulsed_flow("cron", through="gate", config={"restart_policy": "extend"})
        data = flow.model_dump()
        for edge in data["edges"]:
            if edge["target"] == "relay":
                edge["targetHandle"] = "enable"
        data["edges"].append(_edge("other", "relay", "value", "in"))
        data["nodes"].append(node("third", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}))
        flow = FlowData.model_validate(data)
        manager._graphs["g"] = ("G", True, flow)
        manager._registry.get_value.side_effect = lambda _dp: SimpleNamespace(value=True, ts=None, quality="good")
        for event in (_event("third", 1), pulse[0], _event("third", 2), _event("third", 3)):
            await manager._execute_graph("g", "G", flow, event)
            await _settle(manager)
        assert manager._countdowns["g"]["cd"].total_s == 600
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize(("rest", "counts"), [("reached", True), ("rests", False)])
def test_only_an_event_raises_an_input_still_high_from_a_pulse(rest: str, counts: bool) -> None:
    state = CountdownState(prev_start=True, prev_stop=True, rest={"start": False, "stop": False})
    engine.apply(state, engine.Inputs(start=True, start_rest=rest, duration=60), 0.0)
    assert state.active is counts
    running = CountdownState(total_s=60, target=60.0, prev_stop=True, rest={"stop": False})
    engine.apply(running, engine.Inputs(stop=True, stop_rest=rest), 0.0)
    assert running.active is not counts


def test_a_save_forgets_the_resting_level_a_replay_begins_with(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow(seconds=60))
        state = CountdownState(rest={"start": False})
        manager._countdowns["g"] = {"cd": state}
        manager._countdown_histories[("g", "cd")] = history = engine.History(state)
        manager._resume_countdowns()
        assert not state.rest and not history._base.rest
        await _stop_tasks(manager)

    asyncio.run(exercise())


def _masked_flow(kind: str, mask: str, target: str = "start") -> tuple[FlowData, list[dict]]:
    """A NOT of a pulse holds *target* high, whatever "other" brings."""
    flow, events = _pulsed_flow(kind, through="not", target=target)
    data = flow.model_dump()
    held, other = ("relay", "out"), ("other", "value")
    edges = [edge for edge in data["edges"] if edge["targetHandle"] != target]
    if mask == "or":
        data["nodes"].append(node("last", "or"))
        edges += [_edge(*held[:1], "last", held[1], "in1"), _edge(other[0], "last", other[1], "in2")]
    elif mask == "nested":  # AND(NOT pulse, OR(other, NOT other))
        data["nodes"] += [node("inv", "not"), node("any", "or"), node("last", "and")]
        edges += [
            _edge(other[0], "inv", other[1], "in1"),
            _edge(other[0], "any", other[1], "in1"),
            _edge("inv", "any", "out", "in2"),
            _edge("any", "last", "out", "in1"),
            _edge(held[0], "last", held[1], "in2"),
        ]
    else:  # OR(NOT pulse, closed Gate)
        data["nodes"] += [node("gate", "gate"), node("off", "const_value", {"value": "false", "data_type": "bool"}), node("last", "or")]
        edges += [
            _edge(other[0], "gate", other[1], "in"),
            _edge("off", "gate", "value", "enable"),
            _edge("gate", "last", "out", "in1"),
            _edge(held[0], "last", held[1], "in2"),
        ]
    data["edges"] = [*edges, _edge("last", "cd", "out", target)]
    return FlowData.model_validate(data), events or [_event("read", 1)]


@pytest.mark.parametrize("value", [False, True])
@pytest.mark.parametrize("mask", ["or", "nested", "gate"])
@pytest.mark.parametrize("kind", ["cron", "filter", "edge"])
def test_a_telegram_that_cannot_change_the_level_is_no_start(clock: _Clock, kind: str, mask: str, value: bool) -> None:
    """OR(NOT pulse, motion) is high before the first telegram and stays so."""

    async def exercise() -> None:
        manager = _manager()
        flow, pulse = _masked_flow(kind, mask)
        manager._graphs["g"] = ("G", True, flow)
        for event in (_event("other", value), _event("other", not value), *pulse, _event("other", value)):
            await manager._execute_graph("g", "G", flow, event)
            await _settle(manager)
            assert not manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_telegram_that_cannot_change_the_level_is_no_stop(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow, _pulse = _masked_flow("cron", "or", target="stop")
        manager._graphs["g"] = ("G", True, flow)
        manager._countdowns["g"] = {"cd": CountdownState(total_s=600, target=clock.now + 600)}
        await manager._execute_graph("g", "G", flow, _event("other", True))
        assert manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_an_event_with_too_many_values_to_try_decides_the_level() -> None:
    reads = [node(f"r{i}", "datapoint_read") for i in range(9)]
    flow = FlowData.model_validate(
        {
            "nodes": [
                *reads,
                node("one", "const_value", {"value": "true", "data_type": "bool"}),
                node("any", "or", {"input_count": 10}),
                node("cd", "countdown"),
            ],
            "edges": [
                *(_edge(f"r{i}", "any", "value", f"in{i + 1}") for i in range(9)),
                _edge("one", "any", "value", "in10"),
                _edge("any", "cd", "out", "start"),
                _edge("gone", "any", "out", "in11"),
            ],
        }
    )
    outs = {"one": {"value": True}, "any": {"out": True}}

    def decides(count: int) -> bool:
        fresh = {"any": {f"in{i + 1}" for i in range(count)}, "cd": {"start"}}
        return _event_decides_level(flow, flow.edges, outs, {}, fresh, "cd", "start")

    assert decides(9) and not decides(8)


@pytest.mark.parametrize("masked", [False, True])
def test_a_value_set_by_hand_decides_the_level_like_an_event(masked: bool) -> None:
    flow, _pulse = _masked_flow("cron", "or") if masked else _guarded_flow("cron")
    last = "last" if masked else "both"
    outs = {"relay": {"out": True}, "last": {"out": True}, "both": {"out": True}}
    pinned = {last: {"in2": True}}
    fresh = {last: set(pinned[last]), "cd": {"start"}}
    assert _event_decides_level(flow, flow.edges, outs, pinned, fresh, "cd", "start") is not masked
    assert _event_decides_level(flow, flow.edges, outs, {"cd": {"start": True}}, {"cd": {"start"}}, "cd", "start")


@pytest.mark.parametrize(
    ("config", "enable", "decides"),
    [
        ({}, True, True),
        ({}, False, False),  # closed: it keeps a value from before
        ({}, None, False),
        ({"negate_enable": True}, False, True),
        ({"negate_enable": True}, True, False),
        ({"closed_behavior": "default", "default_value": "1"}, False, False),
    ],
)
def test_only_an_open_gate_lets_an_event_decide_the_level(config: dict, enable: bool | None, decides: bool) -> None:
    flow = FlowData.model_validate(
        {
            "nodes": [
                node("motion", "datapoint_read"),
                node("on", "const_value"),
                node("gate", "gate", config),
                node("cd", "countdown"),
            ],
            "edges": [
                _edge("motion", "gate", "value", "in"),
                *([] if enable is None else [_edge("on", "gate", "value", "enable")]),
                _edge("gate", "cd", "out", "start"),
            ],
        }
    )
    outs = {"motion": {"value": True}, "on": {"value": enable}, "gate": {"out": True}}
    fresh = {"gate": {"in"}, "cd": {"start"}}
    assert _event_decides_level(flow, flow.edges, outs, {}, fresh, "cd", "start") is decides


@pytest.mark.parametrize(
    ("config", "enable", "level_in", "by_hand", "decides"),
    [
        ({"negate_enable": True}, False, True, False, True),  # it opened the Gate
        ({}, True, True, True, True),
        ({}, False, True, True, False),  # closing keeps the value
        ({"closed_behavior": "default", "default_value": "1"}, False, False, False, True),
    ],
)
def test_an_event_at_the_enable_input_decides_the_level_by_opening(config: dict, enable: bool, level_in: bool, by_hand: bool, decides: bool) -> None:
    flow = FlowData.model_validate(
        {
            "nodes": [node("motion", "datapoint_read"), node("on", "const_value"), node("gate", "gate", config), node("cd", "countdown")],
            "edges": [
                _edge("on", "gate", "value", "in"),
                _edge("motion", "gate", "value", "enable"),
                _edge("gate", "cd", "out", "start"),
            ],
        }
    )
    outs = {"motion": {"value": not enable if by_hand else enable}, "on": {"value": level_in}, "gate": {"out": True}}
    pinned = {"gate": {"enable": enable}} if by_hand else {}
    assert _event_decides_level(flow, flow.edges, outs, pinned, {"gate": {"enable"}, "cd": {"start"}}, "cd", "start") is decides


# ── Runs in flight, restarts and saves around them ───────────────────────


def _with_blocked_runs(manager: LogicManager, blocks: list[dict | None]) -> list[tuple[dict, dict, asyncio.Event]]:
    """Replace the runs: each waits for its event, unless *blocks* has a result (and a report) for it."""
    calls: list[tuple[dict, dict, asyncio.Event]] = []

    async def run(*args: object, obsolete_report: dict, **_kwargs: object) -> dict:
        number, release = len(calls), asyncio.Event()
        calls.append((dict(args[3]["cd"]), obsolete_report, release))
        if number < len(blocks) and blocks[number] is not None:
            obsolete_report.update(blocks[number])
            return {}
        await release.wait()
        return {"ok": True}

    manager._execute_graph = run  # type: ignore[method-assign]
    return calls


@pytest.mark.parametrize("too_slow", [False, True])
def test_stop_lets_the_run_with_the_pulse_finish_within_a_bound(clock: _Clock, monkeypatch: pytest.MonkeyPatch, too_slow: bool) -> None:
    async def exercise() -> None:
        monkeypatch.setattr("obs.logic.manager._HEMS_STOP_TIMEOUT_S", 0.05 if too_slow else 5)
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        state = CountdownState(pulses=[("finished", 0)])
        manager._countdowns["g"] = {"cd": state}
        calls = _with_blocked_runs(manager, [])
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        assert not state.pulses
        stopping = asyncio.create_task(manager.stop())
        for _ in range(10):
            await asyncio.sleep(0)
        assert not stopping.done()  # it waits
        if not too_slow:
            calls[0][2].set()
        await asyncio.wait_for(stopping, 5)
        assert state.pulses == ([("finished", 0)] if too_slow else [])
        saved = json.loads(manager._db.execute_and_commit.await_args.args[1][0])["state"]
        assert saved["cd"]["cd_pulses"] == (["finished"] if too_slow else [])
        assert not manager._countdown_runs and not manager._timer_cut_hooks

    asyncio.run(exercise())


@pytest.mark.parametrize("acted", [False, True])
def test_a_run_that_cannot_be_cut_leaves_its_pulse_due_once(clock: _Clock, monkeypatch: pytest.MonkeyPatch, acted: bool) -> None:
    """A script in a worker thread outlasts even the cancellation by stop()."""

    async def exercise() -> None:
        monkeypatch.setattr("obs.logic.manager._HEMS_STOP_TIMEOUT_S", 0.01)
        monkeypatch.setattr("obs.logic.manager._TIMER_STOP_CUT_WAIT_S", 0.01)
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        state = CountdownState(pulses=[("finished", 0)])
        manager._countdowns["g"] = {"cd": state}
        release = asyncio.Event()

        async def run(*_args: object, obsolete_report: dict, **_kwargs: object) -> dict:
            obsolete_report["run_tag"] = 7
            if acted:
                manager._hems_acted_runs.add(7)
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
                obsolete_report["acted"] = acted
                raise
            return {}

        manager._execute_graph = run  # type: ignore[method-assign]
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        await manager.stop()
        due = [] if acted else [("finished", 0)]
        assert state.pulses == due
        release.set()
        await _settle(manager)
        assert state.pulses == due

    asyncio.run(exercise())


def test_a_run_at_the_cascade_limit_starts_nothing_while_the_manager_stops(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        state = CountdownState(pulses=[("finished", 99)])
        manager._countdowns["g"] = {"cd": state}
        manager._execute_graph = AsyncMock(return_value={"ok": True})
        manager._timers_stopping = True
        assert await manager._run_countdown_graph("g", "cd", state, 99)
        assert manager._execute_graph.await_count == 0 and state.pulses

    asyncio.run(exercise())


def test_a_pulse_given_back_survives_a_run_that_found_the_countdown_idle(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow()
        manager._graphs["g"] = ("G", True, flow)
        state = CountdownState(pulses=[("finished", 0)])
        manager._countdowns["g"] = {"cd": state}
        _with_blocked_runs(manager, [])
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        _run_inputs(manager, flow, 10**6, {"_start": False, "_stop": False})
        assert manager._countdowns["g"]["cd"] is state
        await _stop_tasks(manager)
        assert manager._countdown_states_to_persist("g", None)["cd"]["cd_pulses"] == ["finished"]

    asyncio.run(exercise())


@pytest.mark.parametrize(("failures", "attempts"), [(1, 2), (3, 3)])
def test_a_pulse_whose_run_failed_before_it_acted_is_sent_again_a_few_times(
    clock: _Clock, caplog: pytest.LogCaptureFixture, failures: int, attempts: int
) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        manager._countdowns["g"] = {"cd": CountdownState(pulses=[("finished", 0)])}
        calls = _with_blocked_runs(manager, [{}] * failures)
        with caplog.at_level(logging.WARNING):
            manager._ensure_countdown_task("g", "cd")
            await _settle(manager)
        assert [call[0]["_finished"] for call in calls] == [True] * attempts
        assert ("given up" in caplog.text) is (failures == 3)
        for call in calls:
            call[2].set()
        await _settle(manager)
        assert not manager._countdown_errors and not manager._countdowns
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("dropped", [False, True])
def test_an_obsolete_run_that_only_showed_the_time_is_repeated(clock: _Clock, dropped: bool) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        state = CountdownState(total_s=60, paused_left=30.0, paused=True)
        if not dropped:
            manager._countdowns["g"] = {"cd": state}
        _with_blocked_runs(manager, [{"obsolete": True, "acted": False}])
        assert await manager._run_countdown_graph("g", "cd", state, 2, with_pulse=False)
        assert manager._countdown_pending == ({} if dropped else {("g", "cd"): 2})

    asyncio.run(exercise())


def test_a_slow_block_in_a_tick_does_not_delay_the_end(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 10)}
        calls = _with_blocked_runs(manager, [])
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        await _tick(manager, clock, 1)
        assert len(calls) == 1  # the next tick waits for the slow one
        await _tick(manager, clock, 9)
        assert [call[0]["_finished"] for call in calls] == [False, True]
        for call in calls:
            call[2].set()
        await _settle(manager)
        assert len(calls) == 2 and not manager._countdown_runs and not manager._countdowns
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_the_task_ends_when_its_run_was_cancelled(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 10)}
        _with_blocked_runs(manager, [])
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        (run,) = manager._countdown_runs[("g", "cd")]
        manager._countdown_wakes.pop(("g", "cd")).set()  # as when a save drops the block
        run.cancel()
        await _settle(manager)
        assert not manager._countdown_runs
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize(("handle", "sent"), [("running", 1), ("remaining_s", 3), ("finished", 1)])
def test_an_archive_block_gets_a_level_only_when_it_changed(clock: _Clock, monkeypatch: pytest.MonkeyPatch, handle: str, sent: int) -> None:
    service = SimpleNamespace(record=AsyncMock())
    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: service)

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            seconds=3,
            extra_nodes=[node("ma", "message_archive", {"archive_id": "A", "message": "x"})],
            extra_edges=[_edge("cd", "ma", handle, "trigger")],
        )
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        for _ in range(3):
            await _tick(manager, clock, 1)
        assert service.record.await_count == sent
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_resumed_countdown_does_not_report_running_again(clock: _Clock) -> None:
    manager = _manager()
    _restored(manager, {}, engine.to_persisted(CountdownState(total_s=60, target=clock.now + 40)))
    manager._adopt_persisted_countdowns()
    assert manager._countdown_reported == {("g", "cd"): {"running": (0, True)}}


@pytest.mark.parametrize("joined", ["changed", "level"])
def test_a_stale_level_does_not_drop_an_event_of_this_run(clock: _Clock, joined: str) -> None:
    """Write.trigger = AND(an event only this run has, countdown running) after a newer tick."""

    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("cf", "change_filter"),
                node("both", "and"),
                node("w_t", "datapoint_write", {"datapoint_id": str(target)}),
            ],
            extra_edges=[
                _edge("other", "cf", "value", "in"),
                _edge("cf", "both", "changed", "in1") if joined == "changed" else _edge("other", "both", "value", "in1"),
                _edge("cd", "both", "running", "in2"),
                _edge("both", "w_t", "out", "trigger"),
                _edge("secs", "w_t", "value", "value"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        manager._countdown_views = lambda *_args: {"cd": {"remaining_s": 30, "total_s": 60, "running": True}}  # type: ignore[method-assign]
        manager._hysteresis["g"] = {"cf": {"value": 0}}
        manager._note_countdown_writes("g", "cd", (10**6, 10**6), {"running": None})
        await manager._execute_graph("g", "G", flow, _event("other", 1))
        assert bool(_published_to(manager, target)) is (joined == "changed")
        # Its stale level may have arrived last: shown once more.
        assert (("g", "cd") in manager._countdown_pending) is (joined == "changed")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def _compared(threshold: int, handle: str = "start", base: FlowData | None = None) -> FlowData:
    """A Compare with *threshold* feeds *handle*."""
    flow = (base or _flow(seconds=60)).model_dump()
    flow["nodes"].append(node("cmp", "compare", {"operator": ">", "compare_value": str(threshold)}))
    flow["nodes"].append(node("limit", "const_value", {"value": str(threshold), "data_type": "number"}))
    flow["edges"] = [edge for edge in flow["edges"] if edge["targetHandle"] != handle]
    flow["edges"] += [_edge("start", "cmp", "value", "in1"), _edge("limit", "cmp", "value", "in2"), _edge("cmp", "cd", "out", handle)]
    return FlowData.model_validate(flow)


@pytest.mark.parametrize(("value", "high"), [(15, False), (25, True), (None, True)])
@pytest.mark.parametrize("handle", ["start", "stop"])
def test_a_level_that_fell_while_the_server_was_down_can_rise_again(clock: _Clock, handle: str, value: int | None, high: bool) -> None:
    manager = _manager()
    manager._registry.get_value.return_value = None if value is None else SimpleNamespace(value=value, ts=None)
    manager._graphs["g"] = ("G", True, _compared(20, handle))
    saved = CountdownState(total_s=60, paused_left=30.0, paused=True, prev_start=True, prev_stop=True)
    manager._hysteresis["g"] = {"cd": engine.to_persisted(saved)}
    manager._adopt_persisted_countdowns()
    assert getattr(manager._countdowns["g"]["cd"], f"prev_{handle}") is high


@pytest.mark.parametrize(
    ("change", "value", "high"),
    [
        ("none", 15, True),  # nothing changed: a run reads it
        ("threshold", 25, False),
        ("threshold", 35, True),
        ("threshold", None, True),
        ("rewired", None, False),  # to a source without a value
    ],
)
def test_a_save_that_changes_what_feeds_an_input_takes_its_level_anew(clock: _Clock, change: str, value: int | None, high: bool) -> None:
    manager = _manager()
    manager._registry.get_value.return_value = None if value is None else SimpleNamespace(value=value, ts=None)
    state = CountdownState(prev_start=True)
    manager._countdowns["g"] = {"cd": state}
    base = _flow(seconds=60)
    manager._graphs["g"] = ("G", True, _compared(20, base=base))
    manager._resume_countdowns()
    assert state.prev_start
    manager._countdown_histories[("g", "cd")] = engine.History(state)
    manager._graphs["g"] = ("G", True, {"none": _compared(20, base=base), "threshold": _compared(30, base=base), "rewired": base}[change])
    manager._resume_countdowns()
    assert state.prev_start is high
    assert (("g", "cd") in manager._countdown_histories) is high


def test_a_sheet_enabled_again_shows_its_dropped_countdown_idle(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert _texts(manager)[-1] == "00:01:00"
        manager._graphs["g"] = ("G", False, flow)
        manager._resume_countdowns()
        await manager._show_idle_countdowns()
        assert _texts(manager)[-1] == "00:01:00"  # a disabled sheet writes nothing
        manager._resume_countdowns()  # another save while it is disabled
        manager._graphs["g"] = ("G", True, flow)
        manager._resume_countdowns()
        await manager._show_idle_countdowns()
        assert _texts(manager)[-1] == "00:00:00"
        assert not _published_to(manager, ABORTED_DP) and not manager._countdowns_unshown
        # Disabled before a restart: whether it ran then is unknown.
        restarted = _manager()
        for enabled in (False, True):
            restarted._graphs["g"] = ("G", enabled, flow)
            restarted._resume_countdowns()
            await restarted._show_idle_countdowns()
            assert _texts(restarted) == (["00:00:00"] if enabled else [])
        # A sheet deleted while disabled, or without the block since, has nothing to show.
        restarted._dismiss_countdowns({("gone", "cd"), ("g", "cd")})
        restarted._graphs["g"] = ("G", True, FlowData.model_validate({"nodes": [], "edges": []}))
        restarted._resume_countdowns()
        assert not restarted._countdowns_to_show_idle
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_tick_writes_the_node_state_only_when_it_changed(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60, extra_nodes=[node("cf", "change_filter")], extra_edges=[_edge("start", "cf", "value", "in")])
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert manager._hysteresis["g"]
        writes = manager._db.execute_and_commit.await_count
        for _ in range(3):
            await _tick(manager, clock, 1)
        assert _texts(manager)[-1] == "00:00:57"
        assert manager._db.execute_and_commit.await_count == writes
        await manager._execute_graph("g", "G", flow, _event("stop", True))
        assert manager._db.execute_and_commit.await_count > writes
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_an_input_set_by_hand_counts_without_a_connection(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60).model_dump()
        flow["edges"] = [edge for edge in flow["edges"] if edge["targetHandle"] != "start"]
        flow = FlowData.model_validate(flow)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, {}, debug_overrides={"cd": {"start": True}})
        assert manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_stale_level_does_not_drop_the_answer_of_a_ping(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """Write.trigger = AND(host reachable, countdown running), overtaken while the ping was on its way."""

    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("ping", "host_check", {"host": "192.0.2.1"}),
                node("both", "and"),
                node("w_t", "datapoint_write", {"datapoint_id": str(target)}),
            ],
            extra_edges=[
                _edge("other", "ping", "value", "trigger"),
                _edge("ping", "both", "reachable", "in1"),
                _edge("cd", "both", "running", "in2"),
                _edge("both", "w_t", "out", "trigger"),
                _edge("secs", "w_t", "value", "value"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        manager._countdown_views = lambda *_args: {"cd": {"remaining_s": 30, "total_s": 60, "running": True}}  # type: ignore[method-assign]

        async def ping(*_args: object) -> tuple[bool, float]:
            manager._note_countdown_writes("g", "cd", (10**6, 10**6), {"running": None})
            return True, 1.0

        monkeypatch.setattr("obs.logic.manager._ping_host", ping)
        await manager._execute_graph("g", "G", flow, _event("other", 1))
        assert _published_to(manager, target)
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_an_overtaken_own_run_does_not_replace_what_a_newer_one_reported() -> None:
    manager = _manager()
    manager._note_countdown_writes("g", "cd", (2, 2), {"running": False}, own_run=True)
    manager._note_countdown_writes("g", "cd", (1, 1), {"running": True}, own_run=True)
    assert manager._countdown_reported[("g", "cd")]["running"] == (2, False)
    # An idle text a newer run sent does not stand for the other levels.
    manager._note_countdown_writes("g", "cd", (2, 4), {"running": True, "text": "new"}, sent_text=True)
    manager._note_countdown_writes("g", "cd", (3, 3), {"running": True, "text": "old"}, own_run=True)
    reported = manager._countdown_reported[("g", "cd")]
    assert (reported["running"], reported["text"]) == ((3, True), (4, "new"))


def test_unchanged_inputs_leave_the_task_alone_at_a_fraction_of_a_second(clock: _Clock) -> None:
    manager = _manager()
    flow = _flow()
    manager._graphs["g"] = ("G", True, flow)
    manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 30.123)}
    manager._ensure_countdown_task = MagicMock()  # type: ignore[method-assign]
    _run_inputs(manager, flow, 1, {"_start": False, "_stop": False})
    manager._ensure_countdown_task.assert_not_called()


@pytest.mark.parametrize(
    ("step", "retargeted", "left"),
    [
        (0.2, False, 40),  # slewed, not set
        (30, False, 10),
        (-30, False, 40),  # more than the whole duration: saved with a wrong clock, tells nothing
        (30, True, 50),  # an input changed the target since: not from the saved instant any more
    ],
)
def test_a_countdown_restored_before_the_clock_was_set_is_corrected(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, step: float, retargeted: bool, left: float
) -> None:
    async def exercise() -> None:
        offset = 0.0
        monkeypatch.setattr("obs.logic.manager._countdown_wall_offset", lambda: offset)
        manager = _manager()
        _restored(manager, {}, engine.to_persisted(CountdownState(total_s=60, target=clock.now + 40)))
        manager._adopt_persisted_countdowns()
        manager._resume_countdowns()
        await _settle(manager)
        state = manager._countdowns["g"]["cd"]
        if retargeted:
            state.target = clock.now + 50
        offset = step
        await _tick(manager, clock, 0)
        assert engine.remaining(state, clock.now) == left
        offset += 500  # only once: from here on it runs on its own
        await _tick(manager, clock, 0)
        if step == 30:
            assert engine.remaining(state, clock.now) == left
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("stopped", [False, True])
def test_a_running_countdown_is_saved_again_after_the_wall_clock_was_set(clock: _Clock, monkeypatch: pytest.MonkeyPatch, stopped: bool) -> None:
    async def exercise() -> None:
        offset = 0.0
        monkeypatch.setattr("obs.logic.manager._countdown_wall_offset", lambda: offset)
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        target = clock.now + 60
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        offset = 5000.0
        if stopped:
            await manager.stop()
        else:
            await _tick(manager, clock, 1)
        saved = json.loads(manager._db.execute_and_commit.await_args.args[1][0])["state"]
        assert saved["cd"]["cd_target"] == target + 5000
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("handle", ["start", "stop"])
def test_a_save_further_up_behind_a_memory_leaves_the_input_level_alone(clock: _Clock, handle: str) -> None:
    def through_memory(value: str) -> FlowData:
        data = base.model_dump()
        data["nodes"] += [node("mem", "memory"), node(value, "const_value", {"value": "true", "data_type": "bool"})]
        data["edges"] = [edge for edge in data["edges"] if edge["targetHandle"] != handle]
        data["edges"] += [_edge(value, "mem", "value", "in"), _edge("mem", "cd", "out", handle)]
        return FlowData.model_validate(data)

    base = _flow(seconds=60)
    manager = _manager()
    state = CountdownState(prev_start=True, prev_stop=True)
    manager._countdowns["g"] = {"cd": state}
    for flow in (through_memory("one"), through_memory("other")):
        manager._graphs["g"] = ("G", True, flow)
        manager._resume_countdowns()
    assert state.prev_start and state.prev_stop
    unwired = base.model_copy(update={"edges": [edge for edge in base.edges if edge.targetHandle != handle]})
    manager._graphs["g"] = ("G", True, unwired)
    manager._resume_countdowns()
    assert getattr(state, f"prev_{handle}") is False


@pytest.mark.parametrize("behind", [600, 90 * 86400])
def test_a_clock_far_behind_at_boot_does_not_end_a_restored_countdown(clock: _Clock, monkeypatch: pytest.MonkeyPatch, behind: float) -> None:
    async def exercise() -> None:
        offset = -float(behind)
        monkeypatch.setattr("obs.logic.manager._countdown_wall_offset", lambda: offset)
        manager = _manager()
        _restored(manager, {}, engine.to_persisted(CountdownState(total_s=3600, target=clock.now + 1800)))
        manager._adopt_persisted_countdowns()
        manager._resume_countdowns()
        await _settle(manager)
        state = manager._countdowns["g"]["cd"]
        assert engine.remaining(state, clock.now) == min(3600, 1800 + behind)
        offset = 0.0  # NTP
        await _tick(manager, clock, 60)
        assert engine.remaining(state, clock.now) == 1740
        assert _texts(manager)[-1] == "00:29:00"  # at once
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_long_interval_does_not_delay_the_look_at_the_wall_clock(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        monkeypatch.setattr("obs.logic.manager._COUNTDOWN_CLOCK_CHECK_S", 0.01)
        offset = -300.0
        monkeypatch.setattr("obs.logic.manager._countdown_wall_offset", lambda: offset)
        manager = _manager()
        _restored(manager, {"output_interval_s": 600}, engine.to_persisted(CountdownState(total_s=3600, target=clock.now + 1000)))
        manager._adopt_persisted_countdowns()
        manager._resume_countdowns()
        await _settle(manager)
        manager._timer_dirty.add("g")
        await manager._persist_node_state("g")
        offset = 0.0
        await asyncio.sleep(0.1)  # nothing wakes it
        assert engine.remaining(manager._countdowns["g"]["cd"], clock.now) == 1000
        saved = json.loads(manager._db.execute_and_commit.await_args.args[1][0])["state"]
        assert saved["cd"]["cd_target"] == clock.now + 1000
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_slow_run_does_not_bring_ticks_between_the_intervals(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow({"output_interval_s": 60}))
        manager._countdowns["g"] = {"cd": CountdownState(total_s=600, target=clock.now + 600)}
        manager._countdown_pending[("g", "cd")] = 0
        calls = _with_blocked_runs(manager, [])
        manager._ensure_countdown_task("g", "cd")
        await _settle(manager)
        clock.now += 2
        calls[0][2].set()
        await _settle(manager)
        assert len(calls) == 1
        await _tick(manager, clock, 58)
        assert len(calls) == 2
        # A tick that came due during a slow run follows it at once.
        await _tick(manager, clock, 70)
        assert len(calls) == 2
        calls[1][2].set()
        await _settle(manager)
        assert len(calls) == 3
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("handle", ["hours", "default_text"])
def test_a_failed_input_does_not_swallow_the_end_before_a_change_filter(clock: _Clock, handle: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        filtered = uuid.uuid4()
        flow = _flow(
            extra_nodes=[
                node("bad", "python_script", {"script": "raise ValueError('x')"}),
                node("cf", "change_filter"),
                node("w_cf", "datapoint_write", {"datapoint_id": str(filtered)}),
            ],
            extra_edges=[_edge("bad", "cd", "result", handle), _edge("cd", "cf", "text", "in"), _edge("cf", "w_cf", "out", "value")],
        )
        manager._graphs["g"] = ("G", True, flow)
        manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 1)}
        manager._ensure_countdown_task("g", "cd")
        clock.now += 1
        async with asyncio.timeout(5):  # a script runs in a worker thread
            while manager._countdowns or manager._countdown_runs:
                await asyncio.sleep(0.01)
        assert len(_published_to(manager, FINISHED_DP)) == 1
        assert _published_to(manager, filtered)[-1][0] == "00:00:00"
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_enabling_a_sheet_updates_the_write_filters_with_the_idle_state(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        running = uuid.uuid4()
        flow = _flow(
            seconds=60,
            extra_nodes=[node("w_run", "datapoint_write", {"datapoint_id": str(running), "only_on_change": True})],
            extra_edges=[_edge("cd", "w_run", "running", "value")],
        )

        async def save(enabled: bool) -> None:
            row = {"id": "g", "name": "G", "enabled": enabled, "flow_data": flow.model_dump_json(), "node_state": "{}"}
            manager._db.fetchall.return_value = [row]
            await manager.reinitialize_graph("g")

        await save(True)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        await save(False)
        await save(True)
        assert [value for value, _depth in _published_to(manager, running)][-2:] == [True, False]
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert _published_to(manager, running)[-1][0] is True
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("active", [False, True])
def test_a_start_without_a_value_at_a_connected_duration_is_ignored(clock: _Clock, active: bool) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            extra_nodes=[node("mins", "datapoint_read", {"datapoint_id": str(uuid.uuid4())})],
            extra_edges=[_edge("mins", "cd", "value", "minutes")],
        )
        manager._graphs["g"] = ("G", True, flow)
        state = CountdownState(total_s=600, target=clock.now + 600)
        if active:
            manager._countdowns["g"] = {"cd": state}
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert manager._countdown_active("g", "cd") is active
        assert state.target == clock.now + 600
        assert not _published_to(manager, FINISHED_DP)
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_second_restart_before_the_clock_is_set_keeps_the_saved_target(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    offset = -90 * 86400.0
    monkeypatch.setattr("obs.logic.manager._countdown_wall_offset", lambda: offset)
    manager = _manager()
    saved = engine.to_persisted(CountdownState(total_s=3600, target=clock.now + 1800)) | {"cd_saved_at": clock.now}
    _restored(manager, {}, dict(saved))
    manager._adopt_persisted_countdowns()
    state = manager._countdowns["g"]["cd"]
    assert engine.remaining(state, clock.now) == 1800
    second = _manager()
    second._boot_id = "another"
    _restored(second, {}, manager._countdown_states_to_persist("g", None)["cd"])
    offset = 0.0  # set while the server was down
    second._adopt_persisted_countdowns()
    assert engine.remaining(second._countdowns["g"]["cd"], clock.now) == 1800
    state.target = clock.now + 100  # an input changed it: from now on its own target counts
    row = manager._countdown_states_to_persist("g", None)["cd"]
    assert row["cd_target"] == state.target + offset and row["cd_origin"] is None


def test_importing_a_sheet_shows_its_running_countdown_idle(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._db.fetchall.return_value = [{"id": "g", "name": "G", "enabled": True, "flow_data": flow.model_dump_json(), "node_state": "{}"}]
        await manager.reload()
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert _texts(manager)[-1] == "00:01:00"
        # As the configuration import does.
        manager.invalidate_cache("g")
        await manager.reset_node_state("g")
        await manager.reload(show_idle_countdowns=False)
        assert _texts(manager)[-1] == "00:01:00"  # the adapters restart first
        await manager.initialize_graphs(["g"])
        assert _texts(manager)[-1] == "00:00:00"
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("source", "active", "sent"),
    [("start", False, 0), ("stop", True, 0), ("label", False, 1), ("label", True, 0)],
)
def test_only_an_event_at_the_idle_text_makes_the_text_news(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, source: str, active: bool, sent: int
) -> None:
    """The run of an event, before the countdown's own run reports what it changed."""
    service = SimpleNamespace(record=AsyncMock())
    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: service)

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("label", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("ma", "message_archive", {"archive_id": "A"}),
            ],
            extra_edges=[_edge("label", "cd", "value", "default_text"), _edge("cd", "ma", "text", "message")],
        )
        manager._graphs["g"] = ("G", True, flow)
        if active:
            state = manager._countdowns.setdefault("g", {})["cd"] = CountdownState(total_s=60, target=clock.now + 30)
            manager._countdown_own_views[("g", "cd")] = (1, engine.view(state, clock.now))
        manager._ensure_countdown_task = MagicMock()  # type: ignore[method-assign]
        await manager._execute_graph("g", "G", flow, _event(source, "ready" if source == "label" else True))
        assert service.record.await_count == sent

    asyncio.run(exercise())


@pytest.mark.parametrize(("source", "feeds"), [("secs", False), ("start", True), ("stop", True), ("pause", True)])
def test_only_a_run_with_a_start_stop_or_pause_is_waited_for(source: str, feeds: bool) -> None:
    assert _CountdownRun(0.0, _flow(), frozenset({source})).may_feed("cd") is feeds


def test_a_start_whose_run_a_save_overtakes_still_counts(clock: _Clock) -> None:
    """Only Seconds is connected; the save has unloaded the sheet when the run applies its inputs."""

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        _open_runs(manager, flow, 1)
        manager._graphs.pop("g")
        _run_inputs(manager, flow, 1, {"_start": True, "_seconds": 60})
        assert manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("foreign", [False, True])
def test_another_event_between_two_ticks_takes_no_edge_from_the_countdown(clock: _Clock, monkeypatch: pytest.MonkeyPatch, foreign: bool) -> None:
    service = SimpleNamespace(record=AsyncMock())
    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: service)

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            {"output_interval_s": 60},
            seconds=600,
            extra_nodes=[
                node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("not_yet", "compare", {"operator": "<", "operand": "300"}),
                node("edge", "edge_detect"),
                node("ma", "message_archive", {"archive_id": "A", "message": "soon"}),
            ],
            extra_edges=[
                _edge("cd", "not_yet", "remaining_s", "in1"),
                _edge("not_yet", "edge", "out", "in"),
                _edge("edge", "ma", "rising", "trigger"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        await _tick(manager, clock, 300)  # 300 s left
        assert service.record.await_count == 0
        clock.now += 20
        if foreign:
            await manager._execute_graph("g", "G", flow, _event("other", 1))
            assert _texts(manager)[-1] == "00:05:00"  # as the last tick left it
        await _tick(manager, clock, 40)
        assert service.record.await_count == 1
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_another_event_at_a_tick_does_not_take_its_place(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    service = SimpleNamespace(record=AsyncMock())
    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: service)

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            {"output_interval_s": 10},
            seconds=60,
            extra_nodes=[node("ma", "message_archive", {"archive_id": "A"})],
            extra_edges=[_edge("cd", "ma", "text", "message")],
        )
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        clock.now += 10
        await manager._execute_graph("g", "G", flow, _event("pause", False))
        await _tick(manager, clock, 0)
        assert [call.kwargs["message"] for call in service.record.await_args_list] == ["00:01:00", "00:00:50"]
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_an_event_right_after_the_start_still_shows_the_countdown_idle(clock: _Clock) -> None:
    manager = _manager()
    flow = _flow()
    manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 60)}
    assert manager._countdown_views("g", flow, _event("pause", False)) == {}
    assert manager._countdown_orders("g", flow, {}, 5) == {"cd": (0, 5)}
    tick = {"cd": {"_countdown_tick": True, "_finished": True}}
    own = manager._countdown_views("g", flow, tick)
    assert manager._countdown_orders("g", flow, tick, 6) == {"cd": (6, 6)}
    manager._note_countdown_views("g", tick, own, 6)
    assert own == {"cd": {"remaining_s": 60, "total_s": 60, "running": True, "finished": True, "aborted": False}}
    clock.now += 7
    assert manager._countdown_views("g", flow, {}) == {"cd": {"remaining_s": 60, "total_s": 60, "running": True}}  # no pulse either
    assert manager._countdown_orders("g", flow, {}, 7) == {"cd": (6, 7)}


@pytest.mark.parametrize("through", ["disabled", "imported"])
@pytest.mark.parametrize("writing", [False, True])
def test_a_run_from_before_its_countdown_was_dropped_shows_nothing_of_it(clock: _Clock, through: str, writing: bool) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        row = {"id": "g", "name": "G", "enabled": True, "flow_data": flow.model_dump_json(), "node_state": "{}"}
        manager._db.fetchall.return_value = [row]
        await manager.reload()
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        gate = _Gate()
        apply_writes = manager._apply_datapoint_write_outputs
        late = True

        async def writes(*args: object, **kwargs: object) -> object:
            nonlocal late
            if late and not kwargs.get("initialization"):
                late = False
                if not writing:
                    await gate()
            return await apply_writes(*args, **kwargs)

        async def publish(event: DataValueEvent) -> None:
            if writing and event.datapoint_id == TEXT_DP and event.value == "00:00:59":
                await gate()

        manager._apply_datapoint_write_outputs = writes  # type: ignore[method-assign]
        manager._event_bus.publish.side_effect = publish
        await _tick(manager, clock, 1)
        await asyncio.wait_for(gate.entered.wait(), 2)
        if through == "disabled":
            row["enabled"] = False
            await manager.reinitialize_graph("g")
            row["enabled"] = True
            await manager.reinitialize_graph("g")
        else:
            manager.invalidate_cache("g")
            await manager.reset_node_state("g")
            await manager.reload()
        assert _texts(manager)[-1] == "00:00:00"
        gate.release.set()
        await _settle(manager)
        assert _texts(manager)[-1] == "00:00:00"
        assert _texts(manager)[2:] == (["00:00:59", "00:00:00", "00:00:00"] if writing else ["00:00:00"])
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("closed", ["retain", "default_value"])
def test_a_closed_gate_before_the_idle_text_keeps_it_from_being_news(clock: _Clock, monkeypatch: pytest.MonkeyPatch, closed: str) -> None:
    service = SimpleNamespace(record=AsyncMock())
    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: service)

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            extra_nodes=[
                node("label", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("off", "const_value", {"value": "false", "data_type": "bool"}),
                node("gate", "gate", {"closed_behavior": closed, "default_value": "idle"}),
                node("ma", "message_archive", {"archive_id": "A"}),
            ],
            extra_edges=[
                _edge("label", "gate", "value", "in"),
                _edge("label", "cd", "value", "minutes"),
                _edge("off", "gate", "value", "enable"),
                _edge("gate", "cd", "out", "default_text"),
                _edge("cd", "ma", "text", "message"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("label", 5))
        assert service.record.await_count == 0

    asyncio.run(exercise())


HOUR, DAY = 3600.0, 86400.0


@pytest.mark.parametrize(
    ("clock_errors", "downtimes", "left"),
    [
        # Clock error at the save, then at each restart; the time each restart
        # took; what is left after each (of 3000 s; the second save comes at once).
        ((0, 0, 0), (100, 100), (2900, 2800)),
        ((0, -90 * DAY, 0), (1200, 100), (3000, 1700)),  # not set yet at the first restart
        ((0, -90 * DAY, -90 * DAY), (1200, 100), (3000, 2900)),  # nor at the second
        ((0, HOUR / 2, 0), (100, 100), (1100, 1100)),  # ahead at the first restart: never more than at the last save
        ((DAY, 0, 0), (100, 100), (3000, 2900)),  # saved by a clock that was fast: only the time since the restart counts
        ((2100, 0, 0), (100, 2500), (3000, 500)),
        ((2100, 0, 0), (100, 3900), (3000, 0)),  # ended meanwhile
        ((0, 0, -DAY), (100, 100), (2900, 2900)),  # not set yet only at the second
    ],
)
def test_a_countdown_restored_by_a_clock_that_was_wrong(
    clock_errors: tuple[float, ...], downtimes: tuple[float, ...], left: tuple[float, ...]
) -> None:
    now, true_offset = 1000.0, 5e8
    offset = true_offset + clock_errors[0]
    state = CountdownState(total_s=3600, target=now + 3000)
    row = engine.to_persisted(state, offset) | engine.target_to_persisted(state, now, offset, "boot 0", None)
    for boot, (error, downtime, expected) in enumerate(zip(clock_errors[1:], downtimes, left, strict=True), 1):
        now, offset = now + downtime, true_offset + error
        state = engine.from_persisted(row, offset)
        origin = engine.restore_target(state, row, now, offset, f"boot {boot}")
        assert max(0, round(state.target - now)) == expected
        row = engine.to_persisted(state, offset) | engine.target_to_persisted(state, now, offset, f"boot {boot}", origin)


@pytest.mark.parametrize(
    ("saved_ahead", "clock_error", "step", "left"),
    [
        (0, -90 * DAY, 90 * DAY, 2000),  # set after the restart
        (0, HOUR, -HOUR, 2000),  # ahead at the restart, e.g. local time read as UTC
        (2100, 0, 2, None),  # saved by a fast clock: an ordinary step tells nothing about it
        (0, 0, -1800, None),  # set back to before the save: no better than before
    ],
)
def test_only_a_clock_later_than_the_save_corrects_a_restored_target(saved_ahead: float, clock_error: float, step: float, left: int | None) -> None:
    """3000 s left at the save, 1000 s of downtime."""
    now, offset = 1000.0, 5e8 + clock_error
    row = engine.to_persisted(CountdownState(total_s=3600, target=3000.0), 5e8 + saved_ahead) | {"cd_saved_at": 5e8 + saved_ahead}
    origin = engine.restore_target(engine.from_persisted(row, offset), row, now, offset)
    corrected = origin.corrected(offset + step)
    assert (None if corrected is None else round(corrected - now)) == left


def test_a_paused_countdown_or_one_without_the_time_of_its_save_is_restored() -> None:
    paused = CountdownState(total_s=60, paused_left=30.0)
    assert engine.restore_target(paused, {}, 0.0, 0.0) is None and paused.paused_left == 30.0
    state = CountdownState(total_s=60, target=1000.0)
    assert engine.restore_target(state, {"cd_saved_at": "?"}, 0.0, 0.0) == engine.SavedTarget(1000.0, 0.0, 0.0, 0.0)
    assert state.target == 60.0  # at most the whole duration


@pytest.mark.parametrize("raw", [None, [1.0, 2.0, 3.0], [1.0, 2.0, 3.0, "?"], {"target": 1.0}])
def test_an_unusable_saved_target_is_ignored(raw: object) -> None:
    assert engine.SavedTarget.from_persisted(raw) is None


@pytest.mark.parametrize(
    ("boot", "step", "left"),
    [("same", 0, 2900), ("same", 90 * DAY, 2900), ("same", -HOUR, 2900), ("another", 0, 2900), ("another", 1000, 1900), (None, 1000, 1900)],
)
def test_only_a_reboot_leaves_the_target_to_the_wall_clock(boot: str | None, step: float, left: float) -> None:
    """OBS restarts 100 s after the save; the clock is set during or after that."""
    state = CountdownState(total_s=3600, target=4000.0)
    row = engine.to_persisted(state, 0.0) | engine.target_to_persisted(state, 1000.0, 0.0, "same", None)
    state = engine.from_persisted(row, step)
    origin = engine.restore_target(state, row, 1100.0, step, boot)
    assert state.target - 1100.0 == left
    assert (origin is None) is (boot == "same")  # nothing to correct later either


def test_a_target_the_clock_may_still_correct_outlives_a_restart_in_the_same_boot(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """The host boots with its clock 90 days behind, OBS restarts, and NTP sets the clock meanwhile."""
    offset = -90 * DAY
    monkeypatch.setattr("obs.logic.manager._countdown_wall_offset", lambda: offset)
    before = CountdownState(total_s=3600, target=clock.now + 1800)
    first = _manager()
    _restored(first, {}, engine.to_persisted(before) | engine.target_to_persisted(before, clock.now - 600, 0.0, "earlier", None))
    first._adopt_persisted_countdowns()
    assert engine.remaining(first._countdowns["g"]["cd"], clock.now) == 2400
    second = _manager()
    _restored(second, {}, json.loads(json.dumps(first._countdown_states_to_persist("g", None)["cd"])))
    offset, clock.now = 0.0, clock.now + 10
    second._adopt_persisted_countdowns()
    state = second._countdowns["g"]["cd"]
    assert engine.remaining(state, clock.now) == 2390
    second._countdown_saved_offsets["g"] = offset  # another countdown of the sheet has already saved it
    assert second._follow_wall_clock_step(("g", "cd"), state, clock.now)  # to be saved again
    assert engine.remaining(state, clock.now) == 1790


def test_the_boot_of_the_host_may_be_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    from obs.logic import manager as module

    monkeypatch.setattr(module.Path, "read_text", lambda _self: "an-id\n")
    assert module._host_boot_id() == "an-id"

    def missing(_self: object) -> str:
        raise FileNotFoundError

    monkeypatch.setattr(module.Path, "read_text", missing)
    assert module._host_boot_id() is None


def test_a_save_without_a_change_keeps_the_time_of_the_last_one(clock: _Clock) -> None:
    manager = _manager()
    manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 60)}
    first = manager._countdown_states_to_persist("g", None, changed=False)
    clock.now += 5
    assert manager._countdown_states_to_persist("g", None, changed=False) == first
    assert manager._countdown_states_to_persist("g", None)["cd"]["cd_saved_at"] == first["cd"]["cd_saved_at"] + 5


def _rows(manager: LogicManager, *rows: dict) -> None:
    manager._db.fetchall.side_effect = lambda sql, *_args: list(rows) if "logic_graphs" in sql else []


def _row(flow: FlowData, *, enabled: bool = True, state: dict | None = None) -> dict:
    node_state = json.dumps({_PERSIST_STATE_VERSION_KEY: _PERSIST_STATE_VERSION, "state": state}) if state else "{}"
    return {"id": "g", "name": "G", "enabled": enabled, "flow_data": flow.model_dump_json(), "node_state": node_state}


@pytest.mark.parametrize("between", ["removed", "removed_and_back"])
def test_a_removed_block_is_shown_idle_when_it_is_back(clock: _Clock, monkeypatch: pytest.MonkeyPatch, between: str) -> None:
    """A run still in flight at the removal neither writes its level nor counts as newer than what follows."""
    gate = _Gate()

    async def record(*_args: object, **_kwargs: object) -> None:
        await gate()

    service = SimpleNamespace(record=record)
    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: service)

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            seconds=60,
            extra_nodes=[node("label", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}), node("ma", "message_archive", {"archive_id": "A"})],
            extra_edges=[_edge("label", "cd", "value", "default_text"), _edge("cd", "ma", "text", "message")],
        )
        without = FlowData(nodes=[n for n in flow.nodes if n.id != "cd"], edges=[e for e in flow.edges if "cd" not in (e.source, e.target)])
        _rows(manager, _row(flow))
        await manager.reload()
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await asyncio.wait_for(gate.entered.wait(), 2)
        _rows(manager, _row(without))
        await manager.reinitialize_graph("g")
        if between == "removed":
            gate.release.set()
            await _settle(manager)
        _rows(manager, _row(flow))
        await manager.reinitialize_graph("g")
        gate.release.set()
        await _settle(manager)
        assert "00:01:00" not in _texts(manager)
        for text in ("A", "B"):
            await manager._execute_graph("g", "G", flow, _event("label", text))
            assert _texts(manager)[-1] == text
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("worker", [False, True])
@pytest.mark.parametrize("during_pass", [False, True])
def test_an_own_run_a_save_makes_obsolete_has_shown_nothing(clock: _Clock, worker: bool, during_pass: bool) -> None:
    async def exercise() -> None:
        manager = _manager()
        script = [node("py", "python_script", {"script": "result = 1"})] if worker else []
        flow = _flow({"output_interval_s": 60}, seconds=600, extra_nodes=script)
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        async with asyncio.timeout(5):
            while manager._countdown_runs or not manager._countdown_own_views:
                await asyncio.sleep(0.01)
        clock.now += 60
        generations = manager._ical_cache_generations

        class Saved(dict):
            """A save lands before the first pass, or during it: the run looks before and after."""

            unnoticed = 1 if during_pass else 0

            def get(self, key: str, default: object = None) -> object:
                self.unnoticed -= 1
                return super().get(key, default) if self.unnoticed >= 0 else object()

        manager._ical_cache_generations = Saved(generations)
        report: dict = {}
        tick = {"cd": {"_countdown_tick": True, "_finished": False, "_aborted": False}}
        assert await manager._execute_graph("g", "G", flow, tick, obsolete_report=report) == {}
        assert report["obsolete"]
        manager._ical_cache_generations = generations
        assert manager._countdown_views("g", flow, {})["cd"]["remaining_s"] == 600
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_an_idle_text_already_sent_is_not_sent_again_by_the_next_own_run(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    service = SimpleNamespace(record=AsyncMock())
    monkeypatch.setattr("obs.message_archive.get_message_archive_service", lambda: service)

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            seconds=0,
            extra_nodes=[node("label", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}), node("ma", "message_archive", {"archive_id": "A"})],
            extra_edges=[_edge("label", "cd", "value", "default_text"), _edge("cd", "ma", "text", "message")],
        )
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("label", "B"))
        label = next(n for n in flow.nodes if n.id == "label")
        wanted = uuid.UUID(label.data["datapoint_id"])
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value="B", quality="good", ts=None) if dp == wanted else None
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert len(_published_to(manager, FINISHED_DP)) == 1
        assert [call.kwargs["message"] for call in service.record.await_args_list] == ["B"]
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("deleted", [False, True])
def test_a_restored_backup_resumes_its_countdown_on_the_same_manager(clock: _Clock, deleted: bool) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60, extra_nodes=[node("hyst", "hysteresis")])
        backup = _row(flow, state={"cd": engine.to_persisted(CountdownState(total_s=600, target=clock.now + 500)), "hyst": False})
        _rows(manager, _row(flow))
        await manager.start()
        if deleted:
            _rows(manager)
            await manager.reload()
            assert not manager._countdowns_adopted
        else:
            manager._hysteresis["g"] = {"hyst": True}
        await manager.stop(restoring=True)
        _rows(manager, backup)
        await manager.start()
        await _settle(manager)
        assert engine.remaining(manager._countdowns["g"]["cd"], clock.now) == 500
        assert _texts(manager)[-1] == "00:08:20"
        assert manager._hysteresis["g"]["hyst"] is not deleted  # other blocks as before
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("through", ["disabled", "imported", "removed"])
def test_a_start_that_stayed_true_does_not_start_a_block_that_is_back(clock: _Clock, through: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60, extra_nodes=[node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())})])
        start = uuid.UUID(next(n for n in flow.nodes if n.id == "start").data["datapoint_id"])
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=True, quality="good", ts=None) if dp == start else None
        _rows(manager, _row(flow))
        await manager.reload()
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await _settle(manager)
        assert manager._countdown_active("g", "cd")
        if through == "imported":
            manager.invalidate_cache("g")
            await manager.reset_node_state("g")
            await manager.reload()
        else:
            without = FlowData(nodes=[n for n in flow.nodes if n.id != "cd"], edges=[e for e in flow.edges if "cd" not in (e.source, e.target)])
            _rows(manager, _row(flow, enabled=False) if through == "disabled" else _row(without))
            await manager.reinitialize_graph("g")
            _rows(manager, _row(flow))
            await manager.reinitialize_graph("g")
        assert _texts(manager)[-1] == "00:00:00"
        await manager._execute_graph("g", "G", flow, _event("other", 21.5))
        await _settle(manager)
        assert not manager._countdown_active("g", "cd")
        await manager._execute_graph("g", "G", flow, _event("start", True))  # pressed again
        assert manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("through", ["enabled", "restart"])
@pytest.mark.parametrize("source", ["motion", "other"])
def test_a_start_level_nobody_has_read_yet_rises_with_an_event_that_reaches_it(clock: _Clock, through: str, source: str) -> None:
    """Start is fed by a script, which the initialization pass does not run."""

    async def exercise() -> None:
        manager = _manager()
        manager._registry.get_value.side_effect = lambda _dp: SimpleNamespace(value=False, quality="good", ts=None)
        flow = _flow(
            {"persist_state": through == "enabled"},
            seconds=60,
            extra_nodes=[
                node("motion", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("py", "python_script", {"script": "result = True"}),
            ],
            extra_edges=[_edge("motion", "py", "value", "in1"), _edge("py", "cd", "result", "start")],
        )
        if through == "enabled":
            for enabled in (False, True):
                manager._graphs["g"] = ("G", enabled, flow)
                manager._resume_countdowns()
        else:
            manager._graphs["g"] = ("G", True, flow)
            manager._adopt_persisted_countdowns(restart=True)
        await manager._show_idle_countdowns()
        state = manager._countdowns["g"]["cd"]
        assert state == CountdownState(prev_start=True, unread={"start"})
        assert engine.from_persisted(engine.to_persisted(state)) == state
        await manager._execute_graph("g", "G", flow, _event(source, True))
        assert manager._countdown_active("g", "cd") is (source == "motion")
        if source == "other":  # read now: it was high all along
            assert not state.unread
            await manager._execute_graph("g", "G", flow, _event("motion", True))
            assert not manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_sheet_disabled_before_its_idle_pass_waits_for_the_next_one() -> None:
    manager = _manager()
    manager._show_countdown_idle("g", "cd", _flow())
    manager._dismiss_countdowns({("g", "cd")})
    assert manager._countdowns_unshown == {("g", "cd")} and manager._countdowns_to_show_idle == {"g": set()}


def test_an_end_does_not_wait_for_a_run_from_before_the_countdown_was_dropped(clock: _Clock) -> None:
    manager = _manager()
    flow = _flow()
    _open_runs(manager, flow, 1)
    assert manager._countdown_awaits_inputs("g", "cd", 1)
    manager._dismiss_countdowns({("g", "cd")})
    assert not manager._countdown_awaits_inputs("g", "cd", 1)


@pytest.mark.parametrize(("value", "goes_on"), [(False, True), (True, False), (None, True)])
def test_a_pause_connected_to_another_source_is_read_again(clock: _Clock, value: object, goes_on: bool) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        manager._resume_countdowns()
        manager._countdowns["g"] = {"cd": CountdownState(total_s=60, paused_left=60.0, paused=True)}
        other = uuid.uuid4()
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=value, quality="good", ts=None) if dp == other else None
        nodes = [*flow.model_dump()["nodes"], node("other", "datapoint_read", {"datapoint_id": str(other)})]
        edges = [edge for edge in flow.model_dump()["edges"] if edge["targetHandle"] != "pause"] + [_edge("other", "cd", "value", "pause")]
        manager._graphs["g"] = ("G", True, FlowData.model_validate({"nodes": nodes, "edges": edges}))
        manager._resume_countdowns()
        state = manager._countdowns["g"]["cd"]
        assert state.paused is not goes_on
        assert (state.target == clock.now + 60) is goes_on
        assert (("g", "cd") in manager._countdown_tasks) is True
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("change", ["rewired", "other_setting", "unloaded"])
@pytest.mark.parametrize("handle", ["start", "pause"])
def test_a_run_from_before_a_save_brings_no_level_of_a_source_the_input_lost(clock: _Clock, change: str, handle: str) -> None:
    manager = _manager()
    flow = _flow(seconds=60, extra_nodes=[node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())})])
    manager._ensure_countdown_task = MagicMock()  # type: ignore[method-assign]
    _open_runs(manager, flow, 1)
    saved = flow.model_copy(deep=True)
    if change == "rewired":
        next(edge for edge in saved.edges if edge.targetHandle == handle).source = "other"
    if change != "unloaded":
        manager._graphs["g"] = ("G", True, saved)
    _run_inputs(manager, flow, 1, {f"_{handle}": True, "_seconds": 60})
    state = manager._countdowns.get("g", {}).get("cd", CountdownState())
    assert (state.active if handle == "start" else state.paused) is (change != "rewired")


def test_a_run_from_before_the_countdown_was_dropped_does_not_start_it(clock: _Clock) -> None:
    manager = _manager()
    flow = _flow(seconds=60)
    manager._graphs["g"] = ("G", True, flow)
    manager._ensure_countdown_task = MagicMock()  # type: ignore[method-assign]
    manager._dismiss_countdowns({("g", "cd")})
    cutoff = manager._countdown_cutoffs[("g", "cd")]
    for run in (cutoff, cutoff + 1):
        _run_inputs(manager, flow, run, {"_start": True, "_seconds": 60}, fresh=True)
        assert manager._countdown_active("g", "cd") is (run > cutoff)


def test_a_gate_with_a_broken_configuration_does_not_stop_the_sheet(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        other = uuid.uuid4()
        flow = _flow(
            extra_nodes=[
                node("motion", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("and", "and", {"input_count": ""}),
                node("cf", "change_filter"),
                node("not", "not"),
                node("or", "or"),
                node("w_other", "datapoint_write", {"datapoint_id": str(other)}),
            ],
            extra_edges=[
                _edge("motion", "and", "value", "in1"),
                _edge("cf", "not", "changed", "in1"),
                _edge("and", "or", "out", "in1"),
                _edge("not", "or", "out", "in2"),
                _edge("or", "cd", "out", "start"),
                _edge("motion", "w_other", "value", "value"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("motion", True))
        assert [value for value, _depth in _published_to(manager, other)] == [True]
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_the_idle_pass_waits_for_a_sheet_a_save_has_just_unloaded(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._show_countdown_idle("g", "cd", flow)
        await manager._show_idle_countdowns()
        assert _texts(manager) == [] and manager._countdowns_to_show_idle
        manager._graphs["g"] = ("G", True, flow)
        await manager._show_idle_countdowns()
        assert _texts(manager) == ["00:00:00"] and not manager._countdowns_to_show_idle

    asyncio.run(exercise())


@pytest.mark.parametrize(("motion", "starts"), [(False, False), (True, False), ("only", True)])
def test_an_event_that_does_not_decide_the_unread_start_level_starts_nothing(clock: _Clock, motion: object, starts: bool) -> None:
    """A script that is true holds the OR in front of start, whatever motion says."""

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("motion", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("py", "python_script", {"script": f"result = {motion != 'only'}"}),
                node("or", "or"),
            ],
            extra_edges=[_edge("motion", "or", "value", "in1"), _edge("py", "or", "result", "in2"), _edge("or", "cd", "out", "start")],
        )
        manager._graphs["g"] = ("G", True, flow)
        manager._show_countdown_idle("g", "cd", flow)
        await manager._show_idle_countdowns()
        assert manager._countdowns["g"]["cd"].unread == {"start"}
        await manager._execute_graph("g", "G", flow, _event("motion", motion is not False))
        assert manager._countdown_active("g", "cd") is starts
        assert not manager._countdowns["g"]["cd"].unread
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_start_by_hand_counts_while_its_level_is_unread(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            seconds=60, extra_nodes=[node("py", "python_script", {"script": "result = False"})], extra_edges=[_edge("py", "cd", "result", "start")]
        )
        manager._graphs["g"] = ("G", True, flow)
        manager._show_countdown_idle("g", "cd", flow)
        await manager._show_idle_countdowns()
        await manager._execute_graph("g", "G", flow, {}, debug_overrides={"cd": {"start": True}})
        assert manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_the_levels_read_with_the_idle_state_are_saved(clock: _Clock) -> None:
    """Else a restart takes a start that stayed true as a new one."""

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        start = uuid.UUID(next(n for n in flow.nodes if n.id == "start").data["datapoint_id"])
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=True, quality="good", ts=None) if dp == start else None
        for enabled in (False, True):
            _rows(manager, _row(flow, enabled=enabled))
            await manager.reload()
        saved = json.loads(manager._db.execute_and_commit.await_args.args[1][0])["state"]["cd"]
        assert saved["cd_prev_start"] is True and saved["cd_unread"] == []

    asyncio.run(exercise())


@pytest.mark.parametrize("boot", ["same", "another"])
def test_a_countdown_restored_in_the_same_boot_is_saved_by_the_clock_as_it_now_is(clock: _Clock, boot: str) -> None:
    """After another boot the row stays as it is: only its own clock tells what the target meant."""
    state = CountdownState(total_s=3600, target=clock.now + 1800)
    manager = _manager()
    manager._boot_id = "same"
    _restored(manager, {}, engine.to_persisted(state) | engine.target_to_persisted(state, clock.now, 0.0, boot, None))
    manager._adopt_persisted_countdowns()
    assert manager._countdown_active("g", "cd")
    assert ("g" in manager._timer_dirty) is (boot == "same")


@pytest.mark.parametrize("rewired", [False, True])
def test_only_a_save_that_rewires_the_inputs_forgets_the_resting_levels(clock: _Clock, rewired: bool) -> None:
    manager = _manager()
    flow = _flow(extra_nodes=[node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())})])
    manager._graphs["g"] = ("G", True, flow)
    manager._resume_countdowns()
    state = CountdownState(rest={"start": True})
    manager._countdowns["g"] = {"cd": state}
    history = manager._countdown_histories[("g", "cd")] = engine.History(state)
    saved = flow.model_copy(deep=True)  # any reload brings new objects, also for the sheets not saved
    if rewired:
        next(edge for edge in saved.edges if edge.targetHandle == "start").source = "other"
    manager._graphs["g"] = ("G", True, saved)
    manager._resume_countdowns()
    assert state.rest == history._base.rest == ({} if rewired else {"start": True})


@pytest.mark.parametrize("overtaken", [False, True])
def test_a_start_that_raised_an_unread_level_counts_when_it_was_overtaken(clock: _Clock, monkeypatch: pytest.MonkeyPatch, overtaken: bool) -> None:
    """The run of motion waits for a ping; that of the other object reads the level it raised."""
    gate = _Gate()
    monkeypatch.setattr("obs.logic.manager._ping_host", gate)

    async def exercise() -> None:
        manager = _manager()
        manager._registry.get_value.side_effect = lambda _dp: SimpleNamespace(value=False, quality="good", ts=None)
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("motion", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("py", "python_script", {"script": "result = True"}),
                node("ping", "host_check", {"host": "192.0.2.1"}),
            ],
            extra_edges=[_edge("motion", "py", "value", "in1"), _edge("py", "cd", "result", "start"), _edge("motion", "ping", "value", "trigger")],
        )
        manager._graphs["g"] = ("G", True, flow)
        manager._show_countdown_idle("g", "cd", flow)
        await manager._show_idle_countdowns()
        waiting = asyncio.create_task(manager._execute_graph("g", "G", flow, _event("motion", True)))
        await asyncio.wait_for(gate.entered.wait(), 5)
        if overtaken:
            await manager._execute_graph("g", "G", flow, _event("other", 1))
            assert not manager._countdowns["g"]["cd"].unread and not manager._countdown_active("g", "cd")
        gate.release.set()
        await waiting
        assert manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_corrected_target_is_not_undone_by_a_run_that_was_under_way(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    offset = -5 * DAY
    monkeypatch.setattr("obs.logic.manager._countdown_wall_offset", lambda: offset)
    manager = _manager()
    manager._ensure_countdown_task = MagicMock()  # type: ignore[method-assign]
    flow = _flow()
    before = CountdownState(total_s=3600, target=clock.now + 1200)
    _restored(manager, {}, engine.to_persisted(before) | engine.target_to_persisted(before, clock.now - 600, 0.0, "earlier", None))
    manager._adopt_persisted_countdowns()
    state = manager._countdowns["g"]["cd"]
    assert engine.remaining(state, clock.now) == 1800
    _open_runs(manager, flow, 1)
    _run_inputs(manager, flow, 2, {})  # overtakes run 1
    offset = 0.0
    assert manager._follow_wall_clock_step(("g", "cd"), state, clock.now)
    _run_inputs(manager, flow, 1, {})
    assert engine.remaining(state, clock.now) == 1200


@pytest.mark.parametrize("handle", ["start", "stop"])
def test_a_run_from_before_a_database_restore_does_not_touch_the_restored_countdown(clock: _Clock, handle: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        _rows(manager, _row(flow))
        await manager.start()
        old = next(manager._hems_run_ids)
        await manager.stop(restoring=True)
        _rows(manager, _row(flow, state={"cd": engine.to_persisted(CountdownState(total_s=3600, target=clock.now + 1800))}))
        await manager.start()
        _run_inputs(manager, flow, old, {f"_{handle}": True, "_seconds": 60}, fresh=True)
        assert engine.remaining(manager._countdowns["g"]["cd"], clock.now) == 1800
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("dropped", [False, True])
def test_a_pulse_waiting_at_the_cascade_limit_goes_with_its_countdown(clock: _Clock, monkeypatch: pytest.MonkeyPatch, dropped: bool) -> None:
    monkeypatch.setattr("obs.logic.manager._TIMER_NEW_CASCADE_S", 0)

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        state = CountdownState(pulses=[("finished", 99)])
        manager._countdowns["g"] = {"cd": state}
        run = asyncio.create_task(manager._run_countdown_graph("g", "cd", state, 99))
        await asyncio.sleep(0)
        if dropped:  # disabled and enabled again: start is still true
            manager._countdowns["g"] = {"cd": CountdownState(prev_start=True)}
        assert await run
        assert len(_published_to(manager, FINISHED_DP)) == (0 if dropped else 1)
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_restored_countdowns_wait_for_the_adapters_while_the_logic_already_runs(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            seconds=60,
            extra_nodes=[node("idle", "countdown", {"persist_state": False}), node("w_idle", "datapoint_write", {"datapoint_id": str(ABORTED_DP)})],
        )
        flow = flow.model_copy(
            update={"edges": [*flow.edges, *FlowData.model_validate({"nodes": [], "edges": [_edge("idle", "w_idle", "text", "value")]}).edges]}
        )
        ended = engine.to_persisted(CountdownState(total_s=60, target=clock.now - 5))
        _rows(manager, _row(flow, state={"cd": ended}))
        await manager.start(hold_countdowns=True)
        await _settle(manager)
        assert not manager._event_bus.publish.await_args_list and not manager._countdown_tasks
        manager._event_bus.subscribe.assert_called()
        await manager.release_countdowns()
        await _settle(manager)
        assert len(_published_to(manager, FINISHED_DP)) == 1
        assert [value for value, _depth in _published_to(manager, ABORTED_DP)][:1] == ["00:00:00"]
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("restoring", [False, True])
def test_a_run_that_outlasts_stop_is_saved_unless_the_database_is_replaced(clock: _Clock, monkeypatch: pytest.MonkeyPatch, restoring: bool) -> None:
    gate = _Gate()
    monkeypatch.setattr("obs.logic.manager._ping_host", gate)

    async def exercise() -> None:
        manager = _manager()
        flow = _with_ping("start", seconds=60)
        _rows(manager, _row(flow))
        await manager.start()
        waiting = asyncio.create_task(manager._execute_graph("g", "G", flow, _event("start", True)))
        await asyncio.wait_for(gate.entered.wait(), 2)
        await manager.stop(restoring=restoring)
        writes = manager._db.execute_and_commit.await_count
        gate.release.set()
        await waiting
        assert (manager._db.execute_and_commit.await_count > writes) is not restoring
        manager.restore_failed(replaced=False)  # the sheets are still the old ones
        await manager._execute_graph("g", "G", flow, _event("start", True))
        assert manager._countdown_active("g", "cd") and manager._db.execute_and_commit.await_count > writes
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_run_begun_while_the_database_is_replaced_leaves_the_backup_alone(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """Also its event goes no further through the sheets."""
    gate = _Gate()
    monkeypatch.setattr("obs.logic.manager._ping_host", gate)

    async def exercise() -> None:
        manager = _manager()
        flow = _with_ping("start", seconds=60)
        _rows(manager, _row(flow))
        await manager.start()
        await manager.stop(restoring=True)
        start = uuid.UUID(next(n for n in flow.nodes if n.id == "start").data["datapoint_id"])
        manager._graphs["h"] = ("H", True, flow)
        event = DataValueEvent(datapoint_id=start, value=True, quality="good", source_adapter="mqtt")
        waiting = asyncio.create_task(manager._on_value_event(event))
        await asyncio.wait_for(gate.entered.wait(), 2)
        backup = {"cd": engine.to_persisted(CountdownState(total_s=3600, target=clock.now + 1800))}
        _rows(manager, _row(flow, state=backup))
        await manager.start()
        await _settle(manager)  # the resumed countdown shows itself
        manager._graphs["h"] = ("H", True, flow)
        writes = manager._db.execute_and_commit.await_count
        gate.release.set()
        await waiting
        assert engine.remaining(manager._countdowns["g"]["cd"], clock.now) == 1800
        assert "h" not in manager._countdowns
        assert manager._db.execute_and_commit.await_count == writes
        await manager.stop()

    asyncio.run(exercise())


def _and_start(motion: uuid.UUID, enable: uuid.UUID, gate: str = "and", data: dict | None = None) -> FlowData:
    return _flow(
        data,
        seconds=60,
        extra_nodes=[
            node("motion", "datapoint_read", {"datapoint_id": str(motion)}),
            node("enable", "datapoint_read", {"datapoint_id": str(enable)}),
            node("gate", gate),
        ],
        extra_edges=[_edge("motion", "gate", "value", "in1"), _edge("enable", "gate", "value", "in2"), _edge("gate", "cd", "out", "start")],
    )


@pytest.mark.parametrize("through", ["restore", "import"])
@pytest.mark.parametrize("before", [True, False])
def test_a_level_is_taken_before_the_adapters_repeat_it(clock: _Clock, through: str, before: bool) -> None:
    """Only a start that was not true yet when the sheet was loaded is a new one."""

    async def exercise() -> None:
        manager = _manager()
        motion, enable = uuid.uuid4(), uuid.uuid4()
        values = {motion: before, enable: True}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        flow = _and_start(motion, enable, data={"persist_state": False})
        _rows(manager, _row(flow))
        if through == "restore":
            await manager.start(hold_countdowns=True)
        else:
            manager._countdowns_unshown.add(("g", "cd"))  # as reset_node_state() leaves it
            await manager.reload(show_idle_countdowns=False)
        assert manager._countdowns_to_show_idle == {"g": {"cd"}}
        values[motion] = True
        await manager._execute_graph("g", "G", flow, _event("motion", True))  # the retained message
        assert manager._countdown_active("g", "cd") is not before
        await manager.stop()

    asyncio.run(exercise())


def test_an_object_without_a_value_counts_as_false_for_the_level(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        motion, enable = uuid.uuid4(), uuid.uuid4()
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=True, quality="good", ts=None) if dp == motion else None
        flow = _and_start(motion, enable, "or")
        manager._graphs["g"] = ("G", True, flow)
        manager._show_countdown_idle("g", "cd", flow)
        assert manager._countdowns["g"]["cd"] == CountdownState(prev_start=True)
        await manager._execute_graph("g", "G", flow, _event("motion", True))
        assert not manager._countdown_active("g", "cd")
        await _stop_tasks(manager)

    asyncio.run(exercise())


async def _initialized(manager: LogicManager, flow: FlowData, read: str, value: object) -> None:
    dp = uuid.UUID(next(n for n in flow.nodes if n.id == read).data["datapoint_id"])
    await manager._on_value_event(DataValueEvent(datapoint_id=dp, value=value, quality="good", source_adapter="logic", initialization=True))


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("value", [False, True])
def test_a_pause_follows_what_an_initialization_pass_writes(clock: _Clock, value: bool, own: bool) -> None:
    """Of another sheet, or of its own, whose event the sheet skips."""

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        state = CountdownState(total_s=60, paused_left=30.0, paused=True) if not value else CountdownState(total_s=60, target=clock.now + 30)
        manager._countdowns["g"] = {"cd": state}
        if own:
            manager._bulk_init_pending.add("g")
        await _initialized(manager, flow, "pause", value)
        assert state.paused is value and engine.remaining(state, clock.now) == 30
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("handle", ["start", "stop"])
def test_a_level_an_initialization_pass_writes_is_no_event(clock: _Clock, handle: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        other = node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())})
        flow = _flow(seconds=60, extra_nodes=[other])
        by_dp = {n.data["datapoint_id"]: n.id for n in flow.nodes if n.type == "datapoint_read"}
        values: dict[str, object] = {}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values.get(by_dp.get(str(dp), "")), quality="good", ts=None)
        manager._graphs["g"] = ("G", True, flow)
        if handle == "stop":
            manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 60)}
        values[handle] = True
        await _initialized(manager, flow, handle, True)
        assert getattr(manager._countdowns["g"]["cd"], f"prev_{handle}")
        await manager._execute_graph("g", "G", flow, _event("other", 1))
        assert manager._countdown_active("g", "cd") is (handle == "stop")
        # It falls the same way, and the next rise counts again.
        values[handle] = False
        await _initialized(manager, flow, handle, False)
        values[handle] = True
        await manager._execute_graph("g", "G", flow, _event("other", 2))
        assert manager._countdown_active("g", "cd") is (handle == "start")
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("handle", ["start", "pause"])
def test_a_run_from_before_does_not_undo_the_level_of_an_initialization_pass(clock: _Clock, handle: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        state = CountdownState(prev_start=True) if handle == "start" else CountdownState(total_s=60, paused_left=30.0, paused=True)
        manager._countdowns["g"] = {"cd": state}
        run = next(manager._hems_run_ids)
        manager._countdown_open_runs["g"] = {run: _CountdownRun(clock.now, flow, frozenset({"other"}))}
        await _initialized(manager, flow, handle, False)
        _run_inputs(manager, flow, run, {f"_{handle}": True, "_seconds": 60})
        state = manager._countdowns.get("g", {}).get("cd", CountdownState())
        assert not state.paused and not state.prev_start
        assert manager._countdown_active("g", "cd") is (handle == "pause")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_newer_event_is_not_overruled_by_an_initialization_that_waits_at_another_sheet(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        pause = next(n for n in flow.nodes if n.id == "pause").data["datapoint_id"]
        first = FlowData.model_validate({"nodes": [node("x", "datapoint_read", {"datapoint_id": pause})], "edges": []})
        manager._graphs = {"a": ("A", True, first), "g": ("G", True, flow), "off": ("Off", False, flow)}
        state = CountdownState(total_s=60, target=clock.now + 60)
        manager._countdowns["g"] = {"cd": state}
        initialize = manager.initialize_graph

        async def meanwhile(graph_id: str, **kwargs: object) -> None:
            if graph_id == "a":
                assert state.paused
                await manager._execute_graph("g", "G", flow, _event("pause", False))
            await initialize(graph_id, **kwargs)  # type: ignore[arg-type]

        manager.initialize_graph = meanwhile  # type: ignore[method-assign]
        await _initialized(manager, flow, "pause", True)
        assert not state.paused and "off" not in manager._countdowns
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("through", ["save", "failed"])
def test_the_countdown_of_the_backup_is_taken_once_the_database_is_replaced(clock: _Clock, through: str) -> None:
    """Not by a sheet saved just before that, but by one saved after a restore that failed late."""

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        _rows(manager, _row(flow))
        await manager.start()
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await manager.stop(restoring=True)
        backup = _row(flow, state={"cd": engine.to_persisted(CountdownState(total_s=3600, target=clock.now + 1800))})
        if through == "save":
            await manager.reload()
            assert engine.remaining(manager._countdowns["g"]["cd"], clock.now) == 60
            _rows(manager, backup)
            await manager.start()
        else:
            _rows(manager, backup)
            manager.restore_failed(replaced=True)
            writes = manager._db.execute_and_commit.await_count
            await manager._persist_node_state("g")
            assert manager._db.execute_and_commit.await_count == writes
            await manager.reload()
        assert engine.remaining(manager._countdowns["g"]["cd"], clock.now) == 1800
        await manager.stop()

    asyncio.run(exercise())


def test_an_initialization_that_brings_no_value_to_the_pause_leaves_it(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        state = CountdownState(total_s=60, paused_left=30.0, paused=True)
        manager._countdowns["g"] = {"cd": state}
        await _initialized(manager, flow, "pause", None)
        assert state.paused
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("initialized", [True, False])
def test_an_initialization_behind_a_pulse_neither_starts_nor_stops_later(clock: _Clock, initialized: bool) -> None:
    """stop = AND(NOT pulse, x): x comes true by an initialization, or by an event."""

    async def exercise() -> None:
        manager = _manager()
        x = uuid.uuid4()
        values: dict[uuid.UUID, object] = {x: False}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values.get(dp), quality="good", ts=None)
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("x", "datapoint_read", {"datapoint_id": str(x)}),
                node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("pulse", "timer_cron", {"cron": "0 0 1 1 *"}),
                node("not", "not"),
                node("and", "and"),
            ],
            extra_edges=[
                _edge("pulse", "not", "trigger", "in1"),
                _edge("not", "and", "out", "in1"),
                _edge("x", "and", "value", "in2"),
                _edge("and", "cd", "out", "stop"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await manager._execute_graph("g", "G", flow, _event("other", 1))
        assert manager._countdowns["g"]["cd"].rest == {"stop": False}
        values[x] = True
        if initialized:
            await _initialized(manager, flow, "x", True)
            assert "stop" not in manager._countdowns["g"]["cd"].rest
            await manager._execute_graph("g", "G", flow, _event("other", 2))
        else:
            await manager._execute_graph("g", "G", flow, _event("x", True))
        assert manager._countdown_active("g", "cd") is initialized
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("handle", ["start", "stop"])
def test_an_initialization_behind_a_script_neither_starts_nor_stops_later(clock: _Clock, handle: str) -> None:
    """The level cannot be told before a run; the next event that raises it still counts."""

    async def exercise() -> None:
        manager = _manager()
        x = uuid.uuid4()
        values: dict[uuid.UUID, object] = {x: False}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values.get(dp), quality="good", ts=None)
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("x", "datapoint_read", {"datapoint_id": str(x)}),
                node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
                node("py", "python_script", {"script": "result = inputs['in1']"}),
            ],
            extra_edges=[_edge("x", "py", "value", "in1"), _edge("py", "cd", "result", handle)],
        )
        manager._graphs["g"] = ("G", True, flow)
        if handle == "stop":
            manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 60)}
        values[x] = True
        await _initialized(manager, flow, "x", True)
        assert manager._countdowns["g"]["cd"].unread == {handle}
        await manager._execute_graph("g", "G", flow, _event("other", 1))
        assert manager._countdown_active("g", "cd") is (handle == "stop")
        values[x] = False
        await _initialized(manager, flow, "x", False)
        values[x] = True
        await manager._execute_graph("g", "G", flow, _event("x", True))
        assert manager._countdown_active("g", "cd") is (handle == "start")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_start_behind_a_pulse_counts_after_an_initialization_lowered_it() -> None:
    state = CountdownState(prev_start=True, rest={"start": True})
    engine.apply(state, engine.Inputs(taken=frozenset({"start"})), 0.0)
    assert state == CountdownState(prev_start=True, unread={"start"})
    engine.apply(state, engine.Inputs(start=True, start_rest="reached", decided=frozenset({"start"}), duration=60), 0.0)
    assert state.active


def test_a_second_upload_that_fails_does_not_free_the_old_countdowns(clock: _Clock) -> None:
    """The first one has replaced the database, but its sheets were never loaded."""

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        _rows(manager, _row(flow))
        await manager.start()
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await manager.stop(restoring=True)
        _rows(manager, _row(flow, state={"cd": engine.to_persisted(CountdownState(total_s=3600, target=clock.now + 1800))}))
        manager.restore_failed(replaced=True)
        manager.restore_failed(replaced=False)
        writes = manager._db.execute_and_commit.await_count
        await manager.stop()
        assert manager._db.execute_and_commit.await_count == writes
        await manager.start()
        assert engine.remaining(manager._countdowns["g"]["cd"], clock.now) == 1800
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("through", ["sheet", "block", "wire", "script", "upstream"])
def test_a_start_that_is_true_when_it_is_saved_starts_nothing_later(clock: _Clock, through: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        extra = [
            node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())}),
            node("py", "python_script", {"script": "result = True"}),
        ]
        flow = _flow(seconds=60, extra_nodes=extra)
        if through == "script":
            flow.edges = [edge for edge in flow.edges if edge.targetHandle != "start"]
            flow.edges.append(FlowData.model_validate({"nodes": [], "edges": [_edge("py", "cd", "result", "start")]}).edges[0])
        start = uuid.UUID(next(n for n in flow.nodes if n.id == "start").data["datapoint_id"])
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=True, quality="good", ts=None) if dp == start else None
        before = flow.model_copy(deep=True)
        if through == "block":
            before.nodes = [n for n in before.nodes if n.id != "cd"]
            before.nodes.append(FlowData.model_validate({"nodes": [node("cd2", "countdown")], "edges": []}).nodes[0])
        elif through in ("wire", "script"):
            before.edges = [edge for edge in before.edges if edge.targetHandle != "start"]
        elif through == "upstream":  # the same Read Object reads another object now
            next(n for n in before.nodes if n.id == "start").data["datapoint_id"] = str(uuid.uuid4())
        _rows(manager, *([] if through == "sheet" else [_row(before)]))
        await manager.start()
        _rows(manager, _row(flow))
        await manager.reload()
        flow = manager._graphs["g"][2]
        assert manager._countdowns["g"]["cd"].prev_start
        await manager._execute_graph("g", "G", flow, _event("other", 1))
        assert not manager._countdown_active("g", "cd")
        if through != "script":
            await manager._execute_graph("g", "G", flow, _event("start", True))
            assert manager._countdown_active("g", "cd")
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("high", [False, True])
def test_a_script_edited_in_front_of_stop_aborts_nothing(clock: _Clock, high: bool) -> None:
    """Its level cannot be told before a run; one that was high is taken as still high."""

    async def exercise() -> None:
        manager = _manager()
        extra = [node("py", "python_script", {"script": "result = 22 > 25"}), node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())})]
        flow = _flow(seconds=60, extra_nodes=extra, extra_edges=[_edge("py", "cd", "result", "stop")])
        manager._graphs["g"] = ("G", True, flow)
        manager._resume_countdowns()
        state = CountdownState(total_s=60, target=clock.now + 60, prev_stop=high)
        manager._countdowns["g"] = {"cd": state}
        flow = flow.model_copy(deep=True)
        next(n for n in flow.nodes if n.id == "py").data["script"] = "result = 22 > 20"
        manager._graphs["g"] = ("G", True, flow)
        manager._resume_countdowns(saved=True)
        assert state.prev_stop and state.unread == (set() if high else {"stop"})
        await manager._execute_graph("g", "G", flow, _event("other", 1))
        assert state.active and not state.unread
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("same", [True, False])
def test_an_initialization_that_changes_nothing_keeps_a_start_that_was_read(clock: _Clock, same: bool) -> None:
    async def exercise() -> None:
        manager = _manager()
        x = uuid.uuid4()
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=21.0, quality="good", ts=None) if dp == x else None
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("x", "datapoint_read", {"datapoint_id": str(x)}),
                node("py", "python_script", {"script": "result = inputs['in1'] > 20"}),
            ],
            extra_edges=[_edge("x", "py", "value", "in1"), _edge("py", "cd", "result", "start")],
        )
        manager._graphs["g"] = ("G", True, flow)
        manager._countdown_values["g"] = {str(x): 21.0 if same else 10.0}
        manager._countdowns["g"] = {"cd": CountdownState(prev_start=True)}
        await _initialized(manager, flow, "x", 21.0)
        assert manager._countdowns["g"]["cd"].unread == (set() if same else {"start"})
        await manager._execute_graph("g", "G", flow, _event("x", 21.1))
        assert manager._countdown_active("g", "cd") is not same
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("handle", ["start", "stop"])
def test_a_countdown_connected_to_a_running_one_waits_for_its_next_change(clock: _Clock, handle: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        before = _flow(seconds=60, extra_nodes=[node("second", "countdown")])
        manager._graphs["g"] = ("G", True, before)
        manager._resume_countdowns()
        await manager._execute_graph("g", "G", before, _event("start", True))
        await _settle(manager)
        if handle == "stop":
            manager._countdowns["g"]["second"] = CountdownState(total_s=600, target=clock.now + 600)
        flow = _flow(seconds=60, extra_nodes=[node("second", "countdown")], extra_edges=[_edge("cd", "second", "running", handle)])
        for old, new in zip(before.nodes, flow.nodes, strict=True):  # the same objects
            new.data = old.data
        manager._graphs["g"] = ("G", True, flow)
        manager._resume_countdowns(saved=True)
        second = manager._countdowns["g"]["second"]
        assert getattr(second, f"prev_{handle}") and not second.unread
        clock.now += 1
        await manager._execute_graph("g", "G", flow, {"cd": {"_countdown_tick": True}})
        assert manager._countdown_active("g", "second") is (handle == "stop")
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_pulse_or_the_text_of_a_countdown_is_no_level(clock: _Clock) -> None:
    manager = _manager()
    for handle in ("finished", "text"):
        flow = _flow(extra_nodes=[node("second", "countdown")], extra_edges=[_edge("cd", "second", handle, "start")])
        manager._graphs["g"] = ("G", True, flow)
        assert manager._trigger_levels_now("g", flow, {"second"}, "start", missing_is_low=True) == {}


@pytest.mark.parametrize("known", [True, False])
def test_an_event_still_on_its_way_to_the_sheet_counts_after_a_level_was_taken(clock: _Clock, monkeypatch: pytest.MonkeyPatch, known: bool) -> None:
    """The sheet before this one waits for a ping; meanwhile a save writes the other input of the AND again."""
    gate = _Gate()
    monkeypatch.setattr("obs.logic.manager._ping_host", gate)

    async def exercise() -> None:
        manager = _manager()
        motion, enable = uuid.uuid4(), uuid.uuid4()
        values = {motion: True, enable: True}  # the registry has the new value of motion at once
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        first = FlowData.model_validate(
            {
                "nodes": [node("m", "datapoint_read", {"datapoint_id": str(motion)}), node("ping", "host_check", {"host": "192.0.2.1"})],
                "edges": [_edge("m", "ping", "value", "trigger")],
            }
        )
        flow = _and_start(motion, enable)
        manager._graphs = {"a": ("A", True, first), "g": ("G", True, flow)}
        manager._resume_countdowns()
        manager._countdown_values["g"] = {str(motion): False} if known else {}
        event = DataValueEvent(datapoint_id=motion, value=True, quality="good", source_adapter="mqtt")
        waiting = asyncio.create_task(manager._on_value_event(event))
        await asyncio.wait_for(gate.entered.wait(), 2)
        await _initialized(manager, flow, "enable", True)
        gate.release.set()
        await waiting
        assert manager._countdown_active("g", "cd")
        assert not any(manager._countdown_events_coming.values())
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_an_event_that_fails_on_the_way_is_no_longer_expected(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow()
        manager._graphs["g"] = ("G", True, flow)
        manager._resume_countdowns()
        manager._run_value_event = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="boom"):
            await manager._on_value_event(DataValueEvent(datapoint_id=uuid.uuid4(), value=1, quality="good", source_adapter="mqtt"))
        assert not manager._countdown_events_coming

    asyncio.run(exercise())


def test_a_start_read_before_a_restart_is_not_started_by_an_unchanged_initialization(clock: _Clock) -> None:
    """No event has reached the sheet since the restart."""

    async def exercise() -> None:
        manager = _manager()
        x = uuid.uuid4()
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=21.0, quality="good", ts=None) if dp == x else None
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("x", "datapoint_read", {"datapoint_id": str(x)}),
                node("py", "python_script", {"script": "result = inputs['in1'] > 20"}),
            ],
            extra_edges=[_edge("x", "py", "value", "in1"), _edge("py", "cd", "result", "start")],
        )
        saved = CountdownState(total_s=60, target=clock.now + 30, prev_start=True)
        _rows(manager, _row(flow, state={"cd": engine.to_persisted(saved)}))
        await manager.start()
        flow = manager._graphs["g"][2]
        await _initialized(manager, flow, "x", 21.0)
        await manager._execute_graph("g", "G", flow, _event("x", 21.5))
        assert engine.remaining(manager._countdowns["g"]["cd"], clock.now) == 30
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("first", ["a", "b"])
def test_a_countdown_fed_by_a_resumed_one_starts_nothing_in_either_order(clock: _Clock, first: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        blocks = {"a": node("a", "countdown"), "b": node("b", "countdown", {"persist_state": False})}
        flow = FlowData.model_validate(
            {"nodes": sorted(blocks.values(), key=lambda n: n["id"] != first), "edges": [_edge("a", "b", "running", "start")]}
        )
        assert flow.nodes[0].id == first
        _rows(manager, _row(flow, state={"a": engine.to_persisted(CountdownState(total_s=600, target=clock.now + 300))}))
        await manager.start()
        assert manager._countdowns["g"]["b"] == CountdownState(prev_start=True)
        await _settle(manager)
        assert manager._countdown_active("g", "a") and not manager._countdown_active("g", "b")
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("through", ["initialized", "added", "unloaded"])
def test_a_waiting_event_and_a_save_agree_on_what_the_sheet_knows(clock: _Clock, monkeypatch: pytest.MonkeyPatch, through: str) -> None:
    """The event of motion waits at another sheet while this one is initialized, gets its countdown or is loaded."""
    gate = _Gate()
    monkeypatch.setattr("obs.logic.manager._ping_host", gate)

    async def exercise() -> None:
        manager = _manager()
        motion, enable = uuid.uuid4(), uuid.uuid4()
        values = {motion: False, enable: True}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        first = FlowData.model_validate(
            {
                "nodes": [node("m", "datapoint_read", {"datapoint_id": str(motion)}), node("ping", "host_check", {"host": "192.0.2.1"})],
                "edges": [_edge("m", "ping", "value", "trigger")],
            }
        )
        flow = _and_start(motion, enable)
        without = flow.model_copy(deep=True)
        without.nodes = [n for n in without.nodes if n.id != "cd"]
        without.edges = [e for e in without.edges if "cd" not in (e.source, e.target)]
        manager._graphs = {"a": ("A", True, first), "g": ("G", True, without if through == "added" else flow)}
        manager._resume_countdowns()
        if through == "unloaded":
            del manager._graphs["g"]
        values[motion] = True  # the registry has it at once
        waiting = asyncio.create_task(manager._on_value_event(DataValueEvent(datapoint_id=motion, value=True, quality="good", source_adapter="mqtt")))
        await asyncio.wait_for(gate.entered.wait(), 2)
        if through == "initialized":
            await manager.initialize_graph("g")  # for another object
            await _initialized(manager, flow, "enable", True)
        else:
            if through == "unloaded":
                manager._countdowns_unshown.add(("g", "cd"))
            manager._graphs["g"] = ("G", True, flow)
            manager._resume_countdowns(saved=True)
        gate.release.set()
        await waiting
        # Loaded with motion already true, the sheet gets no event: a start that is true then is none.
        assert manager._countdown_active("g", "cd") is (through != "unloaded")
        if through == "unloaded":
            assert manager._countdowns["g"]["cd"] == CountdownState(prev_start=True)
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_two_events_on_their_way_and_a_read_object_without_an_object(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        x = uuid.uuid4()
        flow = _flow(extra_nodes=[node("x", "datapoint_read", {"datapoint_id": str(x)}), node("none", "datapoint_read", {"datapoint_id": "none"})])
        manager._graphs["g"] = ("G", True, flow)
        manager._resume_countdowns()
        assert manager._countdown_values["g"]["none"] is None
        gate = asyncio.Event()

        async def wait(_event: object, arrived: Callable[[str], None]) -> None:
            await gate.wait()
            arrived("g")
            assert [event.dp_id for event in manager._countdown_events_coming.get("g", [])] in ([str(x)], [])

        manager._run_value_event = wait  # type: ignore[method-assign]
        events = [DataValueEvent(datapoint_id=x, value=value, quality="good", source_adapter="mqtt") for value in (1, 2)]
        tasks = [asyncio.create_task(manager._on_value_event(event)) for event in events]
        await asyncio.sleep(0)
        assert [event.dp_id for event in manager._countdown_events_coming["g"]] == [str(x)] * 2
        gate.set()
        await asyncio.gather(*tasks)
        assert not manager._countdown_events_coming and manager._countdown_values["g"][str(x)] == 2

    asyncio.run(exercise())


@pytest.mark.parametrize("known", [False, True])
@pytest.mark.parametrize("handle", ["start", "stop", "pause"])
def test_an_object_without_a_value_after_a_restart_moves_nothing_behind_a_not(clock: _Clock, handle: str, known: bool) -> None:
    """Contact -> NOT -> input: only a telegram, or a value the object has, raises it."""

    async def exercise() -> None:
        manager = _manager()
        contact, other = uuid.uuid4(), uuid.uuid4()
        manager._registry.get_value.side_effect = lambda dp: (
            SimpleNamespace(value=False, quality="good", ts=None) if known and dp == contact else None
        )
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("contact", "datapoint_read", {"datapoint_id": str(contact)}),
                node("other", "datapoint_read", {"datapoint_id": str(other)}),
                node("not", "not"),
            ],
            extra_edges=[_edge("contact", "not", "value", "in1"), _edge("not", "cd", "out", handle)],
        )
        saved = CountdownState(total_s=600, target=clock.now + 300)
        _rows(manager, _row(flow, state={} if handle == "start" else {"cd": engine.to_persisted(saved)}))
        await manager.start()
        await _settle(manager)
        flow = manager._graphs["g"][2]

        def moved() -> bool:
            state = manager._countdowns.get("g", {}).get("cd", CountdownState())
            return {"start": state.active, "stop": not state.active, "pause": state.paused}[handle]

        await manager._execute_graph("g", "G", flow, _event("other", 1))
        assert moved() is known
        await manager._execute_graph("g", "G", flow, _event("contact", False))
        assert moved()
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("gate", ["and", "or"])
def test_a_gate_with_an_object_without_a_value_follows_the_other_input(clock: _Clock, gate: str) -> None:
    """AND: the held start stays as it was saved. OR: motion alone starts, and starts again."""

    async def exercise() -> None:
        manager = _manager()
        motion, missing = uuid.uuid4(), uuid.uuid4()
        flow = _and_start(motion, missing, gate)
        saved = CountdownState(total_s=600, target=clock.now + 300, prev_start=True) if gate == "and" else CountdownState()
        _rows(manager, _row(flow, state={"cd": engine.to_persisted(saved)}))
        await manager.start()
        await _settle(manager)
        flow = manager._graphs["g"][2]
        await manager._execute_graph("g", "G", flow, _event("motion", True))
        state = manager._countdowns["g"]["cd"]
        assert state.prev_start and engine.remaining(state, clock.now) == (300 if gate == "and" else 60)
        await manager._execute_graph("g", "G", flow, _event("motion", False))
        assert not state.prev_start  # low whatever the other object is
        if gate == "or":
            clock.now += 10
            await manager._execute_graph("g", "G", flow, _event("motion", True))
            assert engine.remaining(state, clock.now) == 60
        await manager.stop()

    asyncio.run(exercise())


def test_an_initialization_with_a_value_the_object_refuses_changes_nothing(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        manager._graphs["g"] = ("G", True, flow)
        manager._resume_countdowns()
        pause = next(n for n in flow.nodes if n.id == "pause").data["datapoint_id"]
        state = CountdownState(total_s=60, target=clock.now + 60)
        manager._countdowns["g"] = {"cd": state}
        manager._registry.get.side_effect = lambda _dp: SimpleNamespace(data_type="BOOLEAN")
        before = dict(manager._countdown_values["g"])
        await _initialized(manager, flow, "pause", 1.0)
        assert not state.paused and manager._countdown_values["g"] == before
        manager._run_value_event = AsyncMock()  # type: ignore[method-assign]
        for value, known in ((1.0, before[pause]), (True, True)):
            await manager._on_value_event(DataValueEvent(datapoint_id=uuid.UUID(pause), value=value, quality="good", source_adapter="mqtt"))
            assert manager._countdown_values["g"][pause] is known
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("dropped", [{"persist_state": False}, {"on_server_restart": "cancel"}])
def test_a_countdown_the_restart_dropped_starts_no_other(clock: _Clock, dropped: dict) -> None:
    async def exercise() -> None:
        manager = _manager()
        other = node("other", "datapoint_read", {"datapoint_id": str(uuid.uuid4())})
        flow = FlowData.model_validate(
            {
                "nodes": [node("a", "countdown", dropped), node("not", "not"), node("b", "countdown", {"default_seconds": 60}), other],
                "edges": [_edge("a", "not", "running", "in1"), _edge("not", "b", "out", "start")],
            }
        )
        _rows(manager, _row(flow, state={"a": engine.to_persisted(CountdownState(total_s=600, target=clock.now + 300))}))
        await manager.start()
        await _settle(manager)
        assert manager._countdowns["g"]["b"] == CountdownState(prev_start=True)
        await manager._execute_graph("g", "G", manager._graphs["g"][2], _event("other", 1))
        assert not manager._countdown_active("g", "b")
        await manager.stop()

    asyncio.run(exercise())


def test_the_old_countdowns_stay_halted_when_the_backup_cannot_be_loaded(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        manager = _manager()
        flow = _flow(seconds=60)
        _rows(manager, _row(flow))
        await manager.start()
        await manager._execute_graph("g", "G", flow, _event("start", True))
        await manager.stop(restoring=True)
        manager._db.fetchall = AsyncMock(side_effect=RuntimeError("no such table"))
        with pytest.raises(RuntimeError, match="no such table"):
            await manager.start(hold_countdowns=True)
        await manager.release_countdowns()
        assert manager._countdown_active("g", "cd") and not manager._countdown_tasks

    asyncio.run(exercise())


def test_a_clock_step_is_followed_once_even_if_it_cannot_be_saved(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    offset = 0.0
    monkeypatch.setattr("obs.logic.manager._countdown_wall_offset", lambda: offset)
    manager = _manager()
    state = CountdownState(total_s=60, target=clock.now + 60)
    manager._countdown_saved_offsets["g"] = 0.0
    assert not manager._follow_wall_clock_step(("g", "cd"), state, clock.now)
    offset = 100.0
    assert manager._follow_wall_clock_step(("g", "cd"), state, clock.now)
    assert not manager._follow_wall_clock_step(("g", "cd"), state, clock.now)


@pytest.mark.parametrize("end", ["finished", "aborted"])
def test_a_tick_writes_only_what_the_countdown_feeds(clock: _Clock, end: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        unrelated, joined = uuid.uuid4(), uuid.uuid4()
        flow = _flow(
            seconds=2,
            extra_nodes=[
                node("constant", "const_value", {"value": "1", "data_type": "number"}),
                node("writer", "datapoint_write", {"datapoint_id": str(unrelated)}),
                node("and", "and"),
                node("w_joined", "datapoint_write", {"datapoint_id": str(joined)}),
            ],
            extra_edges=[
                _edge("constant", "writer", "value", "value"),
                _edge("constant", "and", "value", "in1"),
                _edge("cd", "and", "running", "in2"),
                _edge("and", "w_joined", "out", "value"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        assert len(_published_to(manager, unrelated)) == 1  # the event's own run writes the whole sheet
        manager._event_bus.publish.reset_mock()
        await _tick(manager, clock, 1)
        assert _texts(manager) == ["00:00:01"]
        assert [value for value, _depth in _published_to(manager, joined)] == [True]
        assert _published_to(manager, unrelated) == []
        if end == "finished":
            await _tick(manager, clock, 1)
            assert len(_published_to(manager, FINISHED_DP)) == 1 and not _published_to(manager, unrelated)
        else:
            await send(manager, flow, "stop", True)
            await _settle(manager)
            assert len(_published_to(manager, ABORTED_DP)) == 1 and len(_published_to(manager, unrelated)) == 1
        assert _published_to(manager, joined)[-1][0] is False
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("on_server_restart", ["resume", "cancel"])
@pytest.mark.parametrize("source", ["on", "filter", "cd"])
@pytest.mark.parametrize("kind", ["value_sequence", "timer_delay", "timer_pulse", "countdown"])
def test_a_restored_countdown_starts_only_what_it_feeds(clock: _Clock, kind: str, source: str, on_server_restart: str) -> None:
    """An unconnected block with a trigger that is always true stays as it was, and its edge is left to the next event."""

    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        config = {"steps": [{"datapoint_id": str(target), "value": 1}], "delay_s": 600, "duration_s": 600}
        flow = _flow(
            {"on_server_restart": on_server_restart},
            seconds=60,
            extra_nodes=[
                node("on", "const_value", {"value": "true", "data_type": "boolean"}),
                node("filter", "change_filter"),
                node("next", kind, {} if kind == "countdown" else config),
            ],
            extra_edges=[
                _edge("on", "filter", "value", "in"),
                _edge(source, "next", {"on": "value", "filter": "changed", "cd": "running"}[source], "start" if kind == "countdown" else "trigger"),
                *([_edge("secs", "next", "value", "seconds")] if kind == "countdown" else []),
            ],
        )

        def started() -> bool:
            if kind == "value_sequence":
                return bool(_published_to(manager, target))
            if kind == "countdown":
                return manager._countdown_active("g", "next")
            timer = manager._timers.get("g", {}).get("next")
            return timer is not None and timer.deadline is not None

        async def load_graphs() -> None:
            manager._graphs["g"] = ("G", True, flow)
            manager._hysteresis["g"] = {"cd": engine.to_persisted(CountdownState(total_s=60, target=clock.now + 40, prev_start=True))}

        manager._load_graphs = load_graphs
        manager._load_app_config = AsyncMock()
        await manager.start(hold_countdowns=True)
        await manager.release_countdowns()
        await _settle(manager)
        assert _texts(manager)[-1] == ("00:00:40" if on_server_restart == "resume" else "00:00:00")
        assert started() is (source == "cd" and on_server_restart == "resume")
        if source != "cd":
            await send(manager, flow, "pause", False)
            await _settle(manager)
            assert started()
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("kind", ["change_filter", "edge_detect"])
@pytest.mark.parametrize("target", ["datapoint_write", "value_sequence", "notify_pushover"])
def test_a_tick_leaves_a_change_to_the_run_of_its_event(clock: _Clock, monkeypatch: pytest.MonkeyPatch, kind: str, target: str) -> None:
    """The registry has the new value of an object before its event reaches the sheet; a tick in between must not use it up."""

    async def exercise() -> None:
        manager = _manager()
        source, written, combined = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        values = {source: False}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.post = AsyncMock(return_value=MagicMock(status_code=200))
        monkeypatch.setattr("obs.logic.manager.httpx.AsyncClient", lambda **_: client)
        config = {
            "datapoint_write": {"datapoint_id": str(written)},
            "value_sequence": {"steps": [{"datapoint_id": str(written), "value": 1}]},
            "notify_pushover": {"app_token": "a", "user_key": "u", "message": "m"},
        }[target]
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("x", "datapoint_read", {"datapoint_id": str(source)}),
                node("filter", kind),
                node("act", target, config),
                node("and", "and"),
                node("w_and", "datapoint_write", {"datapoint_id": str(combined)}),
            ],
            extra_edges=[
                _edge("x", "filter", "value", "in"),
                _edge("filter", "act", "changed" if kind == "change_filter" else "rising", "trigger"),
                *([_edge("secs", "act", "value", "value")] if target == "datapoint_write" else []),
                _edge("filter", "and", "out", "in1"),
                _edge("cd", "and", "running", "in2"),
                _edge("and", "w_and", "out", "value"),
            ],
        )

        def acted() -> int:
            return client.post.await_count + len(_published_to(manager, written))

        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "x", False)
        await send(manager, flow, "start", True)
        await _settle(manager)
        before = acted()
        values[source] = True
        await _tick(manager, clock, 1)
        assert _texts(manager)[-1] == "00:00:59" and acted() == before
        if kind == "change_filter":  # what the countdown feeds computes with the value the sheet knows
            assert _published_to(manager, combined)[-1][0] is False
        await send(manager, flow, "x", True)
        await _settle(manager)
        assert acted() == before + 1
        if kind == "change_filter":
            assert _published_to(manager, combined)[-1][0] is True
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


def _count_actions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What API Clients, Host Checks and Wake-on-LAN blocks sent."""
    sent: list[str] = []
    client = httpx.AsyncClient

    def receive(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    async def resolve_targets(_resolve: object, url: str) -> tuple:
        return [url], {}, {}

    async def ping(host: str, *_args: object) -> tuple[bool, float]:
        sent.append(host)
        return True, 1.0

    monkeypatch.setattr("obs.logic.manager.httpx.AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(receive), **kwargs))
    monkeypatch.setattr("obs.logic.manager._resolve_api_client_targets_in_worker", resolve_targets)
    monkeypatch.setattr("obs.logic.manager._ping_host", ping)
    monkeypatch.setattr("obs.logic.manager._send_wol_packet", lambda mac, *_args: sent.append(mac))
    return sent


_ACTIONS = {
    "api_client": {"url": "https://receiver.example.org/events", "method": "POST"},
    "host_check": {"host": "192.0.2.1"},
    "wake_on_lan": {"mac_address": "02:00:00:00:00:01"},
}


@pytest.mark.parametrize("source", ["on", "running"])
@pytest.mark.parametrize("kind", list(_ACTIONS))
def test_a_tick_sends_only_what_the_countdown_feeds(clock: _Clock, monkeypatch: pytest.MonkeyPatch, kind: str, source: str) -> None:
    """Also, a level that stayed high is no new edge afterwards."""
    sent = _count_actions(monkeypatch)

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            seconds=60,
            extra_nodes=[node("on", "const_value", {"value": "true", "data_type": "boolean"}), node("or", "or"), node("act", kind, _ACTIONS[kind])],
            extra_edges=[
                _edge("on", "or", "value", "in1"),
                *([_edge("cd", "or", source, "in2")] if source != "on" else []),
                _edge("or", "act", "out", "trigger"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        assert sent
        sent.clear()
        await _tick(manager, clock, 1)
        assert _texts(manager)[-1] == "00:00:59"
        assert len(sent) == (1 if kind == "api_client" and source == "running" else 0)
        sent.clear()
        await send(manager, flow, "pause", False)
        await _settle(manager)
        assert len(sent) == (1 if kind == "api_client" else 0)
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("kind", list(_ACTIONS))
def test_a_restored_countdown_sends_nothing_it_does_not_feed(clock: _Clock, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    sent = _count_actions(monkeypatch)

    async def exercise() -> None:
        manager = _manager()
        flow = _flow(
            seconds=60,
            extra_nodes=[node("on", "const_value", {"value": "true", "data_type": "boolean"}), node("act", kind, _ACTIONS[kind])],
            extra_edges=[_edge("on", "act", "value", "trigger")],
        )
        _restored(manager, {}, {"cd_total_s": 60, "cd_target": clock.now + 40, "cd_prev_start": True})
        manager._graphs["g"] = ("G", True, flow)
        manager._adopt_persisted_countdowns()
        manager._resume_countdowns()
        await _settle(manager)
        assert _texts(manager)[-1] == "00:00:40" and not sent
        await send(manager, flow, "pause", False)  # the edge was left to it
        await _settle(manager)
        assert len(sent) == 1
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize(("kind", "handle"), [("api_client", "success"), ("host_check", "reachable")])
def test_a_tick_computes_with_the_last_answer_of_a_block_it_does_not_feed(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, kind: str, handle: str, saved: bool
) -> None:
    """AND(server answers, countdown running) stays true at a tick, unless the API Client asks something else since."""
    sent = _count_actions(monkeypatch)

    async def exercise() -> None:
        manager = _manager()
        combined = uuid.uuid4()
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("on", "const_value", {"value": "true", "data_type": "boolean"}),
                node("ask", kind, dict(_ACTIONS[kind])),
                node("and", "and"),
                node("w_and", "datapoint_write", {"datapoint_id": str(combined)}),
            ],
            extra_edges=[
                _edge("on", "ask", "value", "trigger"),
                _edge("ask", "and", handle, "in1"),
                _edge("cd", "and", "running", "in2"),
                _edge("and", "w_and", "out", "value"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        assert _published_to(manager, combined)[-1][0] is True
        if saved:
            flow = flow.model_copy(deep=True)
            next(item for item in flow.nodes if item.id == "ask").data["method"] = "PUT"
            manager._graphs["g"] = ("G", True, flow)
        sent.clear()
        await _tick(manager, clock, 1)
        assert not sent and _published_to(manager, combined)[-1][0] is not (saved and kind == "api_client")
        await _stop_tasks(manager)
        await manager.stop()
        manager._forget_countdowns("g")
        assert not manager._countdown_api_results

    asyncio.run(exercise())


def test_a_tick_keeps_the_answer_of_a_request_behind_other_requests(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """API Client -> Host Check -> API Client: AND(answer of the last one, countdown running) stays true at a tick."""
    sent = _count_actions(monkeypatch)

    async def exercise() -> None:
        manager = _manager()
        target = uuid.uuid4()
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("on", "const_value", {"value": "true", "data_type": "boolean"}),
                node("first", "api_client", _ACTIONS["api_client"]),
                node("ping", "host_check", _ACTIONS["host_check"]),
                node("last", "api_client", _ACTIONS["api_client"]),
                node("and", "and"),
                node("w_and", "datapoint_write", {"datapoint_id": str(target)}),
            ],
            extra_edges=[
                _edge("on", "first", "value", "trigger"),
                _edge("first", "ping", "success", "trigger"),
                _edge("ping", "last", "reachable", "trigger"),
                _edge("last", "and", "success", "in1"),
                _edge("cd", "and", "running", "in2"),
                _edge("and", "w_and", "out", "value"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        assert len(sent) == 3 and _published_to(manager, target)[-1][0] is True
        await _tick(manager, clock, 1)
        assert _texts(manager)[-1] == "00:00:59"
        assert len(sent) == 3 and _published_to(manager, target)[-1][0] is True
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("newest", [True, False])
@pytest.mark.parametrize("overlap", [False, True])
@pytest.mark.parametrize(("kind", "handle"), [("api_client", "success"), ("host_check", "reachable")])
def test_a_tick_computes_with_the_answer_to_the_newest_request(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, kind: str, handle: str, overlap: bool, newest: bool
) -> None:
    """Of two overlapping requests the older one is answered last; also a failure of the newer one counts."""

    async def exercise() -> None:
        started, release = asyncio.Event(), asyncio.Event()
        calls: list[bool] = []
        client = httpx.AsyncClient

        async def answer() -> bool:
            calls.append(newest if calls else not newest)
            result = calls[-1]
            if len(calls) == 1:
                started.set()
                await release.wait()
            return result

        async def receive(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200 if await answer() else 503, json={})

        async def resolve_targets(_resolve: object, url: str) -> tuple:
            return [url], {}, {}

        async def ping(*_args: object) -> tuple[bool, float]:
            return await answer(), 1.0

        monkeypatch.setattr("obs.logic.manager.httpx.AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(receive), **kwargs))
        monkeypatch.setattr("obs.logic.manager._resolve_api_client_targets_in_worker", resolve_targets)
        monkeypatch.setattr("obs.logic.manager._ping_host", ping)
        manager = _manager()
        source, target = uuid.uuid4(), uuid.uuid4()
        values = {source: True}
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("x", "datapoint_read", {"datapoint_id": str(source)}),
                node("ask", kind, _ACTIONS[kind]),
                node("and", "and"),
                node("w_and", "datapoint_write", {"datapoint_id": str(target)}),
            ],
            extra_edges=[
                _edge("x", "ask", "value", "trigger"),
                _edge("ask", "and", handle, "in1"),
                _edge("cd", "and", "running", "in2"),
                _edge("and", "w_and", "out", "value"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        older = asyncio.create_task(send(manager, flow, "x", True))
        await asyncio.wait_for(started.wait(), 2)
        if not overlap:
            release.set()
            await older
            await send(manager, flow, "x", False)  # a Host Check asks again only at a new edge
        await send(manager, flow, "x", True)
        assert calls == [not newest, newest]
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        await _tick(manager, clock, 1)
        assert _published_to(manager, target)[-1][0] is newest
        release.set()
        await older
        await _tick(manager, clock, 1)
        assert _texts(manager)[-1] == "00:00:58" and len(calls) == 2
        assert _published_to(manager, target)[-1][0] is newest
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("chained", [False, True])
@pytest.mark.parametrize("delay", ["lookup", "retry"])
def test_an_older_request_stays_the_older_one_however_long_it_takes(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, delay: str, chained: bool
) -> None:
    """The name lookup of the older request, or its first address, takes until the newer one is answered."""

    async def exercise() -> None:
        started, release = asyncio.Event(), asyncio.Event()
        calls: list[str] = []
        client = httpx.AsyncClient

        async def wait() -> None:
            started.set()
            await release.wait()

        async def receive(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "before" in url:
                return httpx.Response(200, json={})
            calls.append(url)
            if url == "https://first.example.org/old" and delay == "retry":
                await wait()
                raise httpx.ConnectError("first address unavailable", request=request)
            return httpx.Response(503 if "old" in url else 200, json={})

        async def resolve_targets(_resolve: object, url: str) -> tuple:
            if "old" in url and delay == "lookup":
                await wait()
            return [url, url.replace("first", "second")], {}, {}

        monkeypatch.setattr("obs.logic.manager.httpx.AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(receive), **kwargs))
        monkeypatch.setattr("obs.logic.manager._resolve_api_client_targets_in_worker", resolve_targets)
        monkeypatch.setattr("obs.logic.manager._ping_host", AsyncMock(return_value=(True, 1.0)))
        manager = _manager()
        source, target = uuid.uuid4(), uuid.uuid4()
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("x", "datapoint_read", {"datapoint_id": str(source)}),
                node("before", "api_client", {"url": "https://before.example.org/", "method": "GET"}),
                node("ping", "host_check", _ACTIONS["host_check"]),
                node(
                    "ask",
                    "api_client",
                    {"url": "https://first.example.org/###OBS1###", "method": "GET", "variables": [{"datapoint_id": str(source)}]},
                ),
                node("and", "and"),
                node("w_and", "datapoint_write", {"datapoint_id": str(target)}),
            ],
            extra_edges=[
                _edge("x", "before", "value", "trigger"),
                _edge("before", "ping", "success", "trigger"),
                _edge("ping", "ask", "reachable", "trigger") if chained else _edge("x", "ask", "value", "trigger"),
                _edge("ask", "and", "success", "in1"),
                _edge("cd", "and", "running", "in2"),
                _edge("and", "w_and", "out", "value"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        older = asyncio.create_task(send(manager, flow, "x", "old"))
        await asyncio.wait_for(started.wait(), 2)
        await send(manager, flow, "x", "new")
        assert _published_to(manager, target)[-1][0] is True
        release.set()
        await older
        old = ["https://first.example.org/old", "https://second.example.org/old"]
        new = "https://first.example.org/new"
        assert calls == ([new, old[0]] if delay == "lookup" else [old[0], new, old[1]])
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value="new", quality="good", ts=None) if dp == source else None
        await _tick(manager, clock, 1)
        assert _texts(manager)[-1] == "00:00:59" and len(calls) == (2 if delay == "lookup" else 3)
        assert _published_to(manager, target)[-1][0] is True
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("other", ["ical", "ical_refreshed", "hems", "hems_sent", "running"])
def test_a_tick_leaves_a_change_to_its_event_also_where_another_block_joins(clock: _Clock, monkeypatch: pytest.MonkeyPatch, other: str) -> None:
    """(object, calendar / Surplus Control / countdown) -> filter: a tick acts on news of the second input, never on the object's change."""
    calendar = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//OBS//Test//EN\r\nEND:VCALENDAR\r\n"

    async def exercise() -> None:
        manager = _manager()
        source, written = uuid.uuid4(), uuid.uuid4()
        values = {source: 1}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.post = AsyncMock(return_value=MagicMock(status_code=200))
        monkeypatch.setattr("obs.logic.manager.httpx.AsyncClient", lambda **_: client)
        kind = other.split("_")[0]
        url = "https://calendar.example.org/events.ics"
        second = {
            "ical": node("second", "ical", {"url": url, "filters": '[{"keyword":"Test"}]'}),
            "hems": node("second", "hems_surplus"),
        }.get(kind)
        from_second = {"ical": ("second", "raw"), "hems": ("second", "level")}.get(kind, ("cd", kind))
        sending: list[bool] = []

        def evaluate(_config: dict, _inputs: dict, state: dict, *_: object) -> dict:
            state["last_out"] = {"level": 7 if sending or state.get("last_out") == {"level": 7} else 0}
            return {"level": 7} if sending else {}

        monkeypatch.setattr("obs.logic.executor.hems_surplus.evaluate", evaluate)
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("x", "datapoint_read", {"datapoint_id": str(source)}),
                *([second] if second else []),
                node("join", "string_concat", {"count": 2}),
                node("filter", "change_filter"),
                node("w", "datapoint_write", {"datapoint_id": str(written)}),
                node("push", "notify_pushover", {"app_token": "a", "user_key": "u", "message": "m"}),
            ],
            extra_edges=[
                _edge("x", "join", "value", "in_1"),
                _edge(from_second[0], "join", from_second[1], "in_2"),
                _edge("join", "filter", "result", "in"),
                _edge("filter", "w", "changed", "trigger"),
                _edge("secs", "w", "value", "value"),
                _edge("filter", "push", "changed", "trigger"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        cached = {
            "raw": calendar,
            "fetched_url": url,
            "_ical_last_attempt_url": url,
            "_ical_last_attempt_limit": _ical_payload_limit_bytes(second["data"]) if kind == "ical" else 0,
            "_ical_last_attempt_ts": datetime.now(UTC).timestamp(),
        }
        manager._hysteresis["g"] = {"second": cached} if kind == "ical" else {}
        await send(manager, flow, "x", 1)
        await send(manager, flow, "start", True)
        await _settle(manager)

        def acted() -> tuple[int, int]:
            return len(_published_to(manager, written)), client.post.await_count

        before = acted()
        values[source] = 2
        if other == "hems_sent":
            sending.append(True)
        if other == "ical_refreshed":
            cached["_ical_last_attempt_ts"] = 0
            answer = MagicMock(status_code=200, headers=httpx.Headers({"content-type": "text/calendar"}))
            answer.__aenter__ = AsyncMock(return_value=answer)
            answer.__aexit__ = AsyncMock(return_value=None)
            client.stream = MagicMock(return_value=answer)
            client.aclose = AsyncMock()
            monkeypatch.setattr("obs.logic.manager._build_ical_fetch_targets", lambda url: ([url], {}, {}))
            monkeypatch.setattr("obs.logic.manager._read_limited_response_body", AsyncMock(return_value=calendar.replace("Test", "News").encode()))
        await _tick(manager, clock, 1)
        async with asyncio.timeout(10):  # the calendar is fetched in a thread
            while _texts(manager)[-1] != "00:00:59":
                await asyncio.sleep(0.01)
        await _settle(manager)
        news = 1 if other in ("ical_refreshed", "hems_sent") else 0
        assert acted() == (before[0] + news, before[1] + news)
        sending.clear()
        await send(manager, flow, "x", 2)
        await _settle(manager)
        assert acted() == (before[0] + news + 1, before[1] + news + 1)
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


def test_a_tick_does_not_advance_a_memory_it_does_not_feed(clock: _Clock) -> None:
    """NOT(memory) -> memory changes with every event, not every second; behind the countdown the value still passes on."""

    async def exercise() -> None:
        manager = _manager()
        late = uuid.uuid4()
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("mem", "memory"),
                node("not", "not"),
                node("mem_cd", "memory"),
                node("filter", "change_filter"),
                node("w_late", "datapoint_write", {"datapoint_id": str(late)}),
            ],
            extra_edges=[
                _edge("mem", "not", "out", "in1"),
                _edge("not", "mem", "out", "in"),
                _edge("cd", "mem_cd", "running", "in"),
                _edge("mem_cd", "filter", "out", "in"),
                _edge("filter", "w_late", "changed", "trigger"),
                _edge("filter", "w_late", "out", "value"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        before = deepcopy(manager._hysteresis["g"]["mem"])
        await _tick(manager, clock, 1)
        assert manager._hysteresis["g"]["mem"] == before
        assert _published_to(manager, late)[-1][0] is True
        await _tick(manager, clock, 1)
        assert manager._hysteresis["g"]["mem"] == before
        await send(manager, flow, "pause", False)
        assert manager._hysteresis["g"]["mem"] != before
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


def _alarm_flow(via: str, source: uuid.UUID, target: uuid.UUID, text: uuid.UUID) -> FlowData:
    """OR(object, 58 s left) -> rising edge -> write, the second input direct or through a pulse; and the object's value as text next to the time."""
    return _flow(
        seconds=60,
        extra_nodes=[
            node("x", "datapoint_read", {"datapoint_id": str(source)}),
            node("limit", "const_value", {"value": "58", "data_type": "number"}),
            node("compare", "compare", {"operator": "=="}),
            node("pulse", "timer_pulse", {"duration_s": 600}),
            node("or", "or"),
            node("edge", "edge_detect"),
            node("w", "datapoint_write", {"datapoint_id": str(target)}),
            node("join", "string_concat", {"count": 2}),
            node("w_join", "datapoint_write", {"datapoint_id": str(text)}),
        ],
        extra_edges=[
            _edge("cd", "compare", "remaining_s", "in1"),
            _edge("limit", "compare", "value", "in2"),
            _edge("compare", "pulse", "out", "trigger"),
            _edge("x", "or", "value", "in1"),
            _edge(via, "or", "out", "in2"),
            _edge("or", "edge", "out", "in"),
            _edge("edge", "w", "rising", "trigger"),
            _edge("secs", "w", "value", "value"),
            _edge("x", "join", "value", "in_1"),
            _edge("cd", "join", "seconds", "in_2"),
            _edge("join", "w_join", "result", "value"),
        ],
    )


@pytest.mark.parametrize("telegram", [False, True])
@pytest.mark.parametrize("via", ["compare", "pulse"])
def test_a_tick_takes_an_edge_of_the_countdown_but_not_of_an_object(clock: _Clock, via: str, telegram: bool) -> None:
    async def exercise() -> None:
        manager = _manager()
        source, target, text = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        values = {source: False}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        flow = _alarm_flow(via, source, target, text)
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "x", False)
        await send(manager, flow, "start", True)
        await _settle(manager)
        values[source] = telegram
        await _tick(manager, clock, 1)
        assert _texts(manager)[-1] == "00:00:59" and not _published_to(manager, target)
        await send(manager, flow, "x", telegram)
        assert len(_published_to(manager, target)) == (1 if telegram else 0)
        await _tick(manager, clock, 1)
        await _settle(manager)
        assert len(_published_to(manager, target)) == 1  # the countdown's own edge, unless the object holds the OR
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


def test_a_tick_waits_for_an_event_as_long_as_another_sheet_holds_it_up(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _Gate()
    monkeypatch.setattr("obs.logic.manager._ping_host", gate)

    async def exercise() -> None:
        manager = _manager()
        source, target, text = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        values = {source: False}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        first = FlowData.model_validate(
            {
                "nodes": [node("m", "datapoint_read", {"datapoint_id": str(source)}), node("ping", "host_check", {"host": "192.0.2.1"})],
                "edges": [_edge("m", "ping", "value", "trigger")],
            }
        )
        flow = _alarm_flow("compare", source, target, text)
        manager._graphs = {"a": ("A", True, first), "g": ("G", True, flow)}
        await send(manager, flow, "x", False)
        await send(manager, flow, "start", True)
        await _settle(manager)
        values[source] = True
        waiting = asyncio.create_task(send(manager, flow, "x", True))
        await asyncio.wait_for(gate.entered.wait(), 2)
        for shown in ("False50", "False40"):
            await _tick(manager, clock, 10)
            assert _published_to(manager, text)[-1][0] == shown
        assert not _published_to(manager, target)
        gate.release.set()
        await waiting
        assert len(_published_to(manager, target)) == 1
        await _tick(manager, clock, 1)
        assert _published_to(manager, text)[-1][0] == "True39"
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("how", ["stored", "suppressed", "initialization", "refused", "saved"])
def test_a_tick_takes_a_value_no_event_brings_to_the_sheet(clock: _Clock, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    async def exercise() -> None:
        manager = _manager()
        source, target, text = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        values: dict[uuid.UUID, object] = {source: False}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        flow = _alarm_flow("compare", source, target, text)
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "x", False)
        await send(manager, flow, "start", True)
        await _settle(manager)
        values[source] = True
        event = {"datapoint_id": source, "value": True, "quality": "good", "source_adapter": "test"}
        if how == "suppressed":
            await manager._on_value_event(DataValueEvent(**event, suppress_action_triggers=True))
        elif how == "initialization":
            manager._bulk_init_pending.add("g")  # the sheet does not run for it
            await manager._on_value_event(DataValueEvent(**event, initialization=True))
        elif how == "refused":
            monkeypatch.setattr(manager, "_target_accepts", lambda *_: False)
            await manager._on_value_event(DataValueEvent(**event, suppress_action_triggers=True))
        elif how == "saved":
            await manager.initialize_graph("g")
        await _tick(manager, clock, 1)
        assert _published_to(manager, text)[-1][0] == ("False59" if how in ("stored", "refused") else "True59")
        await _tick(manager, clock, 10)
        assert _published_to(manager, text)[-1][0] == "True49"
        await _stop_tasks(manager)
        await manager.stop()
        manager._forget_countdowns("g")
        assert not manager._sheet_values

    asyncio.run(exercise())


@pytest.mark.parametrize("before", [None, False])
@pytest.mark.parametrize("since", ["run", "restart", "save"])
def test_a_tick_leaves_the_first_value_of_an_object_to_its_event(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, since: str, before: bool | None
) -> None:
    gate = _Gate()
    monkeypatch.setattr("obs.logic.manager._ping_host", gate)

    async def exercise() -> None:
        manager = _manager()
        source, target, text = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        values: dict[uuid.UUID, object] = {} if before is None else {source: before}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        first = FlowData.model_validate(
            {
                "nodes": [node("m", "datapoint_read", {"datapoint_id": str(source)}), node("ping", "host_check", {"host": "192.0.2.1"})],
                "edges": [_edge("m", "ping", "value", "trigger")],
            }
        )
        flow = _alarm_flow("compare", source, target, text)
        # An edge detection takes a first value as where it begins, a change filter passes it on.
        next(item for item in flow.nodes if item.id == "edge").type = "change_filter"
        next(edge for edge in flow.edges if edge.source == "edge").sourceHandle = "changed"
        manager._graphs = {"a": ("A", True, first), "g": ("G", True, flow)}
        if since == "restart":  # no run of the sheet yet
            manager._countdowns["g"] = {"cd": CountdownState(total_s=60, target=clock.now + 60, prev_start=True)}
            manager._resume_countdowns()
        else:
            await send(manager, flow, "start", True)
        await _settle(manager)
        if since == "save":
            start = next(item for item in flow.nodes if item.id == "start")
            values[uuid.UUID(start.data["datapoint_id"])] = True
            await manager.initialize_graph("g")
        await _tick(manager, clock, 1)
        manager._event_bus.publish.reset_mock()
        values[source] = True
        waiting = asyncio.create_task(send(manager, flow, "x", True))
        await asyncio.wait_for(gate.entered.wait(), 2)
        await _tick(manager, clock, 10)
        assert _texts(manager)[-1] == "00:00:49" and not _published_to(manager, target)
        gate.release.set()
        await waiting
        assert len(_published_to(manager, target)) == 1
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


def test_the_wait_for_an_event_begins_anew_with_each_change(clock: _Clock) -> None:
    manager = _manager()
    manager._sheet_values["g"] = {"dp": (False, None)}
    assert manager._value_known_to_sheet("g", "dp", True) is False
    clock.now += 2
    assert manager._value_known_to_sheet("g", "dp", False) is False  # back before anything came of it
    clock.now += 60
    assert manager._value_known_to_sheet("g", "dp", True) is False
    clock.now += 5
    assert manager._value_known_to_sheet("g", "dp", True) is True


def test_a_reload_keeps_what_a_sheet_knows_and_adds_what_it_does_not(clock: _Clock) -> None:
    manager = _manager()
    source, text = uuid.uuid4(), uuid.uuid4()
    manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=7, quality="good", ts=None)
    flow = _alarm_flow("compare", source, uuid.uuid4(), text)
    flow.nodes.append(type(flow.nodes[0]).model_validate(node("open", "datapoint_read", {})))
    start = next(item.data["datapoint_id"] for item in flow.nodes if item.id == "start")
    plain = FlowData.model_validate({"nodes": [node("x", "datapoint_read", {"datapoint_id": str(source)})], "edges": []})
    manager._graphs = {"g": ("G", False, flow), "plain": ("P", False, plain)}
    manager._sheet_values = {"g": {str(source): (None, None), "removed": (1, None)}, "plain": {str(source): (1, None)}}
    manager._resume_countdowns()
    assert manager._sheet_values.keys() == {"g"}
    known = manager._sheet_values["g"]
    assert known[str(source)] == (None, None) and known[start] == (7, None)
    assert len(known) == 4


def test_a_tick_leaves_the_closing_of_a_gate_to_the_run_of_its_event(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Gate that closes sends its default value once; a tick before the event reaches the sheet must not use that up."""

    async def exercise() -> None:
        manager = _manager()
        source = uuid.uuid4()
        values = {source: True}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.post = AsyncMock(return_value=MagicMock(status_code=200))
        monkeypatch.setattr("obs.logic.manager.httpx.AsyncClient", lambda **_: client)
        flow = _flow(
            seconds=60,
            extra_nodes=[
                node("x", "datapoint_read", {"datapoint_id": str(source)}),
                node("open", "const_value", {"value": "open", "data_type": "string"}),
                node("gate", "gate", {"closed_behavior": "default_value", "default_value": "closed"}),
                node("push", "notify_pushover", {"app_token": "a", "user_key": "u"}),
            ],
            extra_edges=[
                _edge("x", "gate", "value", "enable"),
                _edge("open", "gate", "value", "in"),
                _edge("gate", "push", "out", "message"),
            ],
        )
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "x", True)
        await send(manager, flow, "start", True)
        await _settle(manager)
        before = client.post.await_count
        values[source] = False
        await _tick(manager, clock, 1)
        assert _texts(manager)[-1] == "00:00:59" and client.post.await_count == before
        await send(manager, flow, "x", False)
        await _settle(manager)
        assert client.post.await_count == before + 1
        await _stop_tasks(manager)
        await manager.stop()

    asyncio.run(exercise())


@pytest.mark.parametrize("sent", [True, False])
def test_a_tick_writes_what_a_hems_block_sends_in_it(clock: _Clock, monkeypatch: pytest.MonkeyPatch, sent: bool) -> None:
    """Its output is news of its own, which no later run may repeat."""

    async def exercise() -> None:
        manager = _manager()
        hems = uuid.uuid4()
        flow = _flow(
            seconds=60,
            extra_nodes=[node("hems", "hems_surplus"), node("w_hems", "datapoint_write", {"datapoint_id": str(hems)})],
            extra_edges=[_edge("hems", "w_hems", "level", "value")],
        )
        manager._graphs["g"] = ("G", True, flow)
        await send(manager, flow, "start", True)
        await _settle(manager)
        manager._event_bus.publish.reset_mock()
        monkeypatch.setattr("obs.logic.executor.hems_surplus.evaluate", lambda *_: {"level": 5} if sent else {})
        await _tick(manager, clock, 1)
        assert _texts(manager) == ["00:00:59"]
        assert len(_published_to(manager, hems)) == (1 if sent else 0)
        await _stop_tasks(manager)

    asyncio.run(exercise())


@pytest.mark.parametrize("filtered", [False, True])
@pytest.mark.parametrize("telegram", [False, True])
def test_an_event_keeps_its_place_before_an_initialization_of_the_same_object(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, telegram: bool, filtered: bool
) -> None:
    """The telegram of motion waits at another sheet while a save writes the opposite to motion.

    An old "false" must not lower the start that the save raised; a "true" that
    came before the save lowered it is a start. One that a read filter drops leaves nothing behind.
    """
    gate = _Gate()
    monkeypatch.setattr("obs.logic.manager._ping_host", gate)

    async def exercise() -> None:
        manager = _manager()
        motion, enable = uuid.uuid4(), uuid.uuid4()
        values: dict[uuid.UUID, object] = {motion: telegram, enable: True}
        manager._registry.get_value.side_effect = lambda dp: SimpleNamespace(value=values[dp], quality="good", ts=None) if dp in values else None
        first = FlowData.model_validate(
            {
                "nodes": [
                    node("m", "datapoint_read", {"datapoint_id": str(motion)}),
                    node("on", "const_value", {"value": "1", "data_type": "number"}),
                    node("ping", "host_check", {"host": "192.0.2.1"}),
                    node("or", "or"),
                ],
                "edges": [_edge("m", "or", "value", "in1"), _edge("on", "or", "value", "in2"), _edge("or", "ping", "out", "trigger")],
            }
        )
        flow = _and_start(motion, enable)
        if filtered:
            next(n for n in flow.nodes if n.id == "motion").data.update({"throttle_value": 1, "throttle_unit": "h"})
            manager._node_state["g"] = {"motion": {"last_ts": datetime.now(UTC)}}
        manager._graphs = {"a": ("A", True, first), "g": ("G", True, flow)}
        manager._resume_countdowns()
        manager._countdown_values["g"][str(motion)] = not telegram
        manager._countdowns["g"] = {"cd": CountdownState(prev_start=not telegram)}
        event = DataValueEvent(datapoint_id=motion, value=telegram, quality="good", source_adapter="mqtt")
        waiting = asyncio.create_task(manager._on_value_event(event))
        await asyncio.wait_for(gate.entered.wait(), 2)
        values[motion] = not telegram
        await _initialized(manager, flow, "enable", True)  # of another object: the event keeps no place for that
        assert not manager._countdown_open_runs.get("g")
        for _ in range(2):
            await _initialized(manager, flow, "motion", not telegram)
        assert len(manager._countdown_open_runs["g"]) == 1
        gate.release.set()
        await waiting
        assert not manager._countdown_open_runs and manager._countdown_values["g"][str(motion)] is not telegram
        assert manager._countdown_active("g", "cd") is (telegram and not filtered)
        await manager._execute_graph("g", "G", flow, _event("enable", True))
        assert manager._countdown_active("g", "cd") is (telegram and not filtered)
        await _stop_tasks(manager)

    asyncio.run(exercise())


def test_a_dropped_countdown_does_not_hand_its_pulse_to_the_next_one(clock: _Clock) -> None:
    async def exercise() -> None:
        manager = _manager()
        manager._graphs["g"] = ("G", True, _flow())
        old, new = CountdownState(pulses=[("finished", 0)]), CountdownState(prev_start=True)
        manager._countdowns["g"] = {"cd": old}

        async def obsolete(*_args: object, obsolete_report: dict, **_kwargs: object) -> dict:
            manager._countdowns["g"] = {"cd": new}  # disabled and enabled again
            manager._countdown_histories[("g", "cd")] = engine.History(new)
            obsolete_report["obsolete"] = True
            return {}

        manager._execute_graph = obsolete  # type: ignore[method-assign]
        assert await manager._run_countdown_graph("g", "cd", old, 0)
        assert not new.pulses and not manager._countdown_histories[("g", "cd")]._base.pulses

    asyncio.run(exercise())


@pytest.mark.parametrize(("base", "expected"), [(100.0, 50.0), (80.0, 80.0)])
def test_a_history_is_replayed_with_the_corrected_target(base: float, expected: float) -> None:
    """A pause of an overtaken run, and its end, count from when they came."""
    state = CountdownState(total_s=100, target=base)
    history = engine.History(state)
    history.add(state, 2, engine.Inputs(pause=False), 10.0, 10.0)
    history.retarget(100.0, 50.0)
    history.add(state, 1, engine.Inputs(pause=True), 20.0, 8.0)
    assert state.target == expected + 2

"""Countdown engine for the ``countdown`` function block (issue #1165).

Pure and I/O-free: it neither reads the clock nor touches the graph. ``now`` is
a wall-clock timestamp (``time.time()``) the caller passes in, so a running
countdown survives a restart as its target time. The LogicManager owns the
state objects and the task that ticks them; the executor only formats the
snapshot (:func:`view`) the manager hands each run (:func:`outputs`).

The remaining time is kept as a target instant, never as a decrementing
counter: a counter would gather the lateness of every ``asyncio.sleep`` over
hours, a target does not.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

RESTART_POLICIES = ("restart", "ignore", "extend", "restart_if_longer")
TEXT_FORMATS = ("hh:mm:ss", "mm:ss", "auto")
DEFAULT_INTERVAL_S = 1.0
MIN_INTERVAL_S = 0.5
DEFAULT_IDLE_TEXT = "00:00:00"
# An imported duration beyond this many seconds (about 31 years) is capped:
# a target that far out is a typo, and a float that large loses the seconds.
MAX_DURATION_S = 1_000_000_000
# Pulses waiting for a run of their own; more than this is a runaway loop.
MAX_PENDING_PULSES = 100


@dataclass
class CountdownState:
    """Runtime state of one countdown block."""

    # Length of the current run in whole seconds (the base of ``percent``).
    total_s: int = 0
    # Wall-clock instant the countdown ends while it counts down; None otherwise.
    target: float | None = None
    # Seconds left while it is paused; None otherwise.
    paused_left: float | None = None
    # The input levels seen last, for edge detection: a level still high after
    # a save or a restart is no new edge.
    prev_start: bool = False
    prev_stop: bool = False
    # The pause level seen last; a start while it is high starts paused.
    paused: bool = False
    # Pulses still to publish, oldest first: ("finished" | "aborted", cascade
    # depth of the run that sends it). The manager sends one per run.
    pulses: list[tuple[str, int]] = field(default_factory=list)

    @property
    def active(self) -> bool:
        """Counting down or paused."""
        return self.target is not None or self.paused_left is not None

    @property
    def idle(self) -> bool:
        """Nothing to keep: inactive, no pulse due and every input level low."""
        return not (self.active or self.pulses or self.prev_start or self.prev_stop or self.paused)


def _number(raw: Any) -> float:
    """A finite number from an input value; anything else counts as 0."""
    if raw is None or isinstance(raw, bool):
        return 0.0
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return value if math.isfinite(value) else 0.0


def duration_s(hours: Any, minutes: Any, seconds: Any) -> int:
    """The start duration in whole seconds; unwired or unusable inputs count as 0."""
    total = _number(hours) * 3600 + _number(minutes) * 60 + _number(seconds)
    if not math.isfinite(total) or total <= 0:
        return 0
    return min(round(total), MAX_DURATION_S)


def interval_s(raw: Any) -> float:
    """The configured output interval: unset or unusable means 1 s, at least 0.5 s."""
    if raw is None or raw == "" or isinstance(raw, bool):
        return DEFAULT_INTERVAL_S
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_INTERVAL_S
    if not math.isfinite(value):
        return DEFAULT_INTERVAL_S
    return max(MIN_INTERVAL_S, value)


def restart_policy(raw: Any) -> str:
    return raw if raw in RESTART_POLICIES else "restart"


def remaining(state: CountdownState, now: float) -> float | None:
    """Seconds left (never negative); None while idle."""
    if state.paused_left is not None:
        return max(0.0, state.paused_left)
    if state.target is not None:
        return max(0.0, state.target - now)
    return None


def _set_remaining(state: CountdownState, left: float, now: float) -> None:
    if state.paused:
        state.target, state.paused_left = None, left
    else:
        state.target, state.paused_left = now + left, None


def _owe(state: CountdownState, pulse: str, depth: int) -> None:
    if len(state.pulses) < MAX_PENDING_PULSES:
        state.pulses.append((pulse, depth))


def start(state: CountdownState, duration: int, policy: str, now: float, depth: int = 0) -> None:
    """Apply a start with *duration* seconds under *policy* (see the block's help)."""
    left = remaining(state, now)
    if left is None:
        if duration <= 0:
            _owe(state, "finished", depth)  # nothing to count down: done at once, no run
            return
        state.total_s = duration
        _set_remaining(state, float(duration), now)
        return
    if policy == "ignore":
        return
    if policy == "extend":
        if duration > 0:
            state.total_s += duration
            _set_remaining(state, left + duration, now)
        return
    if policy == "restart_if_longer" and duration <= left:
        return
    if duration <= 0:
        finish(state, depth)  # "restart" with nothing to count down ends the countdown
        return
    state.total_s = duration
    _set_remaining(state, float(duration), now)


def stop(state: CountdownState, depth: int = 0) -> None:
    """Abort a running or paused countdown; an idle one stays idle."""
    if state.active:
        state.target = state.paused_left = None
        state.total_s = 0
        _owe(state, "aborted", depth)


def finish(state: CountdownState, depth: int = 0) -> None:
    state.target = state.paused_left = None
    state.total_s = 0
    _owe(state, "finished", depth)


def set_pause(state: CountdownState, paused: bool, now: float) -> None:
    """Freeze the remaining time while *paused*; resume it without loss."""
    if paused and not state.paused and state.target is not None:
        state.target, state.paused_left = None, max(0.0, state.target - now)
    elif not paused and state.paused and state.paused_left is not None:
        state.target, state.paused_left = now + state.paused_left, None
    state.paused = paused


def due(state: CountdownState, now: float) -> bool:
    """Has a running countdown reached its end?"""
    return state.target is not None and now >= state.target


def clamp_target(state: CountdownState, now: float) -> bool:
    """Hold the target at most one full duration ahead; True when it moved.

    A wall clock set back (a host without RTC before NTP) must not stretch a
    countdown beyond its configured length.
    """
    if state.target is not None and state.target > now + state.total_s:
        state.target = now + state.total_s
        return True
    return False


def next_wake(state: CountdownState, now: float, interval: float) -> float | None:
    """The next tick (wall clock) of a running countdown; None while paused or idle.

    Ticks fall on whole intervals before the target, so each shows a round
    remaining time and the last one is the end itself.
    """
    if state.target is None:
        return None
    left = state.target - now
    if left <= 0:
        return now
    steps = math.ceil(left / interval) - 1
    return state.target - steps * interval


def view(state: CountdownState | None, now: float) -> dict[str, Any]:
    """The values a run shows, pulses excluded (the manager adds those to one run)."""
    left = remaining(state, now) if state is not None else None
    if left is None:
        return {"remaining_s": 0, "total_s": 0, "running": False}
    return {"remaining_s": math.ceil(left), "total_s": state.total_s, "running": True}  # type: ignore[union-attr]


def format_text(seconds: int, text_format: Any) -> str:
    """*seconds* as ``hh:mm:ss``, ``mm:ss`` (minutes may pass 59) or ``auto``."""
    hours, rest = divmod(max(0, int(seconds)), 3600)
    minutes, secs = divmod(rest, 60)
    if text_format == "mm:ss" or (text_format == "auto" and hours == 0):
        return f"{hours * 60 + minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def outputs(snapshot: dict[str, Any] | None, config: dict[str, Any], default_text: Any) -> dict[str, Any]:
    """The block's outputs for one run from the manager's *snapshot*.

    Idle (never started, finished or stopped): every number 0, ``running``
    false and ``text`` the wired ``default_text`` — or ``idle_text`` while that
    input is unwired or has no value yet.
    """
    snapshot = snapshot or {}
    finished = bool(snapshot.get("finished"))
    aborted = bool(snapshot.get("aborted"))
    if not snapshot.get("running"):
        if default_text is not None:
            text = str(default_text)
        elif "idle_text" in config:
            text = "" if config["idle_text"] is None else str(config["idle_text"])
        else:
            text = DEFAULT_IDLE_TEXT
        return {
            "hours": 0,
            "minutes": 0,
            "seconds": 0,
            "text": text,
            "remaining_s": 0,
            "percent": 0,
            "running": False,
            "finished": finished,
            "aborted": aborted,
        }
    left = int(snapshot.get("remaining_s") or 0)
    total = int(snapshot.get("total_s") or 0)
    hours, rest = divmod(left, 3600)
    minutes, secs = divmod(rest, 60)
    percent = round(min(100.0, max(0.0, (total - left) / total * 100)), 1) if total > 0 else 0
    return {
        "hours": hours,
        "minutes": minutes,
        "seconds": secs,
        "text": format_text(left, config.get("text_format", "hh:mm:ss")),
        "remaining_s": left,
        "percent": percent,
        "running": True,
        "finished": finished,
        "aborted": aborted,
    }


def to_persisted(state: CountdownState) -> dict[str, Any]:
    """The state as JSON-safe node state (the target stays a wall-clock instant)."""
    return {
        "cd_total_s": state.total_s,
        "cd_target": state.target,
        "cd_paused_left": state.paused_left,
        "cd_prev_start": state.prev_start,
        "cd_prev_stop": state.prev_stop,
        "cd_paused": state.paused,
        # Pulses still owed when the server stopped before the run that sends them.
        "cd_pulses": [pulse for pulse, _depth in state.pulses],
    }


def _finite_or_none(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def from_persisted(saved: dict[str, Any]) -> CountdownState:
    """Rebuild a state from :func:`to_persisted`; unusable fields count as idle."""
    try:
        total = int(saved.get("cd_total_s") or 0)
    except (TypeError, ValueError, OverflowError):
        total = 0
    owed = saved.get("cd_pulses")
    state = CountdownState(
        total_s=max(0, min(total, MAX_DURATION_S)),
        target=_finite_or_none(saved.get("cd_target")),
        paused_left=_finite_or_none(saved.get("cd_paused_left")),
        prev_start=saved.get("cd_prev_start") is True,
        prev_stop=saved.get("cd_prev_stop") is True,
        paused=saved.get("cd_paused") is True,
        pulses=[(pulse, 0) for pulse in owed if pulse in ("finished", "aborted")][:MAX_PENDING_PULSES] if isinstance(owed, list) else [],
    )
    if state.paused_left is not None:
        state.paused_left = min(max(0.0, state.paused_left), float(state.total_s))
        state.target = None
    if state.active and state.total_s <= 0:
        state.target = state.paused_left = None  # no duration: nothing to resume
    return state

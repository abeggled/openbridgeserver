"""Countdown engine for the ``countdown`` function block (issue #1165).

Pure and I/O-free: it neither reads the clock nor touches the graph. ``now`` is
a monotonic timestamp the caller passes in, so a step of the wall clock (a host
without RTC before NTP) does not change a running countdown. Only the saved
state holds the target as a wall-clock instant, to survive a restart. The
LogicManager owns the state objects and the task that ticks them; the executor
only formats the snapshot (:func:`view`) the manager hands each run
(:func:`outputs`).

The remaining time is kept as a target instant, never as a decrementing
counter: a counter would gather the lateness of every ``asyncio.sleep`` over
hours, a target does not.
"""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import astuple, dataclass, field, fields, replace
from typing import Any

RESTART_POLICIES = ("restart", "ignore", "extend", "restart_if_longer")
TEXT_FORMATS = ("hh:mm:ss", "mm:ss", "auto")
DEFAULT_INTERVAL_S = 1.0
MIN_INTERVAL_S = 0.5
DEFAULT_IDLE_TEXT = "00:00:00"
# An imported duration beyond this many seconds (about 31 years) is capped:
# a target that far out is a typo, and a float that large loses the seconds.
MAX_DURATION_S = 1_000_000_000
# A clock this far behind the last save was not set yet.
_UNSET_CLOCK_S = 86400
# Pulses waiting for a run of their own; more than this is a runaway loop.
MAX_PENDING_PULSES = 100


@dataclass
class CountdownState:
    """Runtime state of one countdown block."""

    # Length of the current run in whole seconds (the base of ``percent``).
    total_s: int = 0
    # Instant (monotonic) the countdown ends while it counts down; None otherwise.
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
    # When the timing last changed; an input cannot count from before that.
    since: float = field(default=0.0, compare=False)
    # The level an input fed by pulses rests at while none of them fires, by
    # input; unknown after a save that rewired it or a restart, which may have changed it.
    rest: dict[str, bool] = field(default_factory=dict)
    # The inputs ("start", "stop") whose level nobody has read yet, taken as high:
    # one that stayed high is no new edge, but an event that raises it is one.
    unread: set[str] = field(default_factory=set)

    @property
    def active(self) -> bool:
        """Counting down or paused."""
        return self.target is not None or self.paused_left is not None

    @property
    def idle(self) -> bool:
        """Nothing to keep: inactive, no pulse due and every input level low or unknown."""
        return not (self.active or self.pulses or self.prev_start or self.prev_stop or self.paused or self.rest)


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
    state.since = now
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
    if paused != state.paused:
        state.since = now
    if paused and not state.paused and state.target is not None:
        state.target, state.paused_left = None, max(0.0, state.target - now)
    elif not paused and state.paused and state.paused_left is not None:
        state.target, state.paused_left = now + state.paused_left, None
    state.paused = paused


def due(state: CountdownState, now: float) -> bool:
    """Has a running countdown reached its end?"""
    return state.target is not None and now >= state.target


@dataclass(frozen=True)
class Inputs:
    """What one run of the sheet fed the control inputs."""

    # The levels; None: nothing arrived, which is no level and moves nothing.
    start: bool | None = None
    stop: bool | None = None
    pause: bool | None = None
    # A new event reached the input, even if its level was high before.
    start_event: bool = False
    stop_event: bool = False
    # For an input that pulses feed: "rests" when none of them fired in this
    # run, "reached" when an event also decided its level then, and "pulsed" when
    # an event reached it together with a pulse. None: only a pulse, or none feeds it.
    start_rest: str | None = None
    stop_rest: str | None = None
    # The inputs whose level an event decided, also through other blocks.
    decided: frozenset[str] = frozenset()
    # Set when no run but a save or an initialization pass changed the inputs:
    # their levels are known from now on, but no event. Holds the start / stop
    # input whose level cannot be told without a run (CountdownState.unread).
    taken: frozenset[str] | None = None
    # None: a connected duration input delivered nothing, so there is no telling
    # how long to count and a start is ignored.
    duration: int | None = 0
    policy: str = "restart"
    depth: int = 0


def _level(state: CountdownState, handle: str, level: bool | None, rest: str | None) -> tuple[bool | None, bool]:
    """The level of an input, and whether an event raised the level it rests at.

    Behind a NOT, pulses that do not fire rest an input at true. That is no
    start or stop, nor is its return there after a pulse. Only a rise of the
    resting level is (AND(NOT pulse, motion)), or a first level that an event
    decided, not one a sibling input holds anyway (OR(NOT pulse, motion)). A
    rise by an event counts even right after a pulse, when the input is still
    high from it; without one, the pulse itself may have left the level behind
    (a Gate it opened).
    """
    if rest is None:
        return level, False
    if level is None:
        return False, False  # nothing arrived: it says nothing about where the input rests
    known = state.rest.get(handle)
    state.rest[handle] = level
    if rest == "pulsed" or not level:
        return level, False
    rises = known is False or (known is None and rest == "reached")
    return (True if rises else None), known is False and rest == "reached"


def apply(state: CountdownState, inputs: Inputs, now: float, arrived: float | None = None) -> None:
    """Apply one run's inputs at *now*; they *arrived* when the run began.

    A stop or pause counts from its arrival, a start from *now*: what it starts
    may be the answer the run waited for. A countdown whose end had passed ends
    first, so an input that overtakes its tick cannot swallow "finished". Stop
    wins over a start in the same run.
    """
    at = now if arrived is None else min(max(arrived, state.since), now)
    if due(state, at):
        finish(state)
    if inputs.pause is not None:
        set_pause(state, inputs.pause, at)
    stop_level, stop_rose = _level(state, "stop", inputs.stop, inputs.stop_rest)
    start_level, start_rose = _level(state, "start", inputs.start, inputs.start_rest)
    first_read = state.unread & inputs.decided
    stopped = bool(stop_level) and (inputs.stop_event or stop_rose or not state.prev_stop or "stop" in first_read)
    started = bool(start_level) and (inputs.start_event or start_rose or not state.prev_start or "start" in first_read)
    if stop_level is not None:
        state.prev_stop = stop_level
        state.unread.discard("stop")
    if start_level is not None:
        state.prev_start = start_level
        state.unread.discard("start")
    if inputs.taken is not None:
        for handle in inputs.taken:
            setattr(state, f"prev_{handle}", True)
            state.unread.add(handle)
            state.rest.pop(handle, None)
        return
    if stopped:
        stop(state, inputs.depth)
    elif started and inputs.duration is not None:
        start(state, inputs.duration, inputs.policy, now, inputs.depth)


class History:
    """The inputs of runs that overtook an older one, to apply them in order after all.

    A run that waits (an API call, a ping) reads its inputs after a newer run
    did. It is then put in its place and the inputs are replayed from the state
    before the first of them. Kept only while such an older run is on its way.
    """

    def __init__(self, state: CountdownState) -> None:
        self._base = deepcopy(state)
        self._entries: list[tuple[int, float, float | None, Inputs]] = []  # by run
        self._sent: list[str] = []  # pulses sent since the base, oldest first

    def add(self, state: CountdownState, run: int, inputs: Inputs, now: float, arrived: float | None = None) -> None:
        """Apply the *inputs* of *run* to *state*, before those of newer runs."""
        later = next((i for i, entry in enumerate(self._entries) if entry[0] > run), None)
        if later is None:
            self._entries.append((run, now, arrived, inputs))
            apply(state, inputs, now, arrived)
            return
        self._entries.insert(later, (run, self._entries[later][1], arrived, inputs))
        replayed = deepcopy(self._base)
        for _run, at, entry_arrived, entry in self._entries:
            apply(replayed, entry, at, entry_arrived)
        if due(replayed, now):
            finish(replayed)
        self._settle(replayed, list(self._sent))
        for item in fields(CountdownState):  # in place: the block's task holds the object
            setattr(state, item.name, getattr(replayed, item.name))

    def forget_before(self, oldest: int) -> bool:
        """No run older than *oldest* is on its way any more: move the base up to it.

        False when nothing is left to replay.
        """
        while self._entries and self._entries[0][0] < oldest:
            _run, at, arrived, inputs = self._entries.pop(0)
            apply(self._base, inputs, at, arrived)
        self._settle(self._base, self._sent)
        return bool(self._entries)

    @property
    def unread(self) -> set[str]:
        """The inputs whose level was unread before the first of the runs."""
        return self._base.unread

    def retarget(self, old: float, new: float) -> None:
        """The countdown was restored with a wrong target: replay it with the corrected one."""
        if self._base.target == old:
            self._base.target = new

    def forget_rest(self) -> None:
        self._base.rest.clear()

    def sent(self, pulse: str) -> None:
        self._sent.append(pulse)

    def unsent(self, pulse: str, depth: int) -> None:
        """The run that took *pulse* along did not act: it is owed again."""
        if pulse in self._sent:
            self._sent.remove(pulse)
        else:
            self._base.pulses.insert(0, (pulse, depth))  # taken before the base

    @staticmethod
    def _settle(state: CountdownState, sent: list[str]) -> None:
        """Take the pulses already *sent* off those *state* owes."""
        owed = []
        for item in state.pulses:
            if item[0] in sent:
                sent.remove(item[0])
            else:
                owed.append(item)
        state.pulses = owed


def clamp_target(state: CountdownState, now: float) -> None:
    """Hold a restored target at most one full duration ahead.

    A wall clock set back while the server was down (a host without RTC before
    NTP) must not stretch a countdown beyond its configured length.
    """
    if state.target is not None and state.target > now + state.total_s:
        state.target = now + state.total_s


def next_tick(target: float, now: float, interval: float) -> float:
    """The next tick of a countdown that ends at *target*.

    Ticks fall on whole intervals before the target, so each shows a round
    remaining time and the last one is the end itself.
    """
    left = target - now
    if left <= 0:
        return now
    steps = math.ceil(left / interval) - 1
    return target - steps * interval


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


def to_persisted(state: CountdownState, wall_offset: float = 0.0) -> dict[str, Any]:
    """The state as JSON-safe node state.

    *wall_offset* is what the wall clock is ahead of the monotonic one. The
    target is rounded, or the jitter between the two would make each save differ.
    """
    return {
        "cd_total_s": state.total_s,
        "cd_target": None if state.target is None else round(state.target + wall_offset, 1),
        "cd_paused_left": state.paused_left,
        "cd_prev_start": state.prev_start,
        "cd_prev_stop": state.prev_stop,
        "cd_paused": state.paused,
        "cd_unread": sorted(state.unread),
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


def from_persisted(saved: dict[str, Any], wall_offset: float = 0.0) -> CountdownState:
    """Rebuild a state from :func:`to_persisted`; unusable fields count as idle."""
    try:
        total = int(saved.get("cd_total_s") or 0)
    except (TypeError, ValueError, OverflowError):
        total = 0
    target = _finite_or_none(saved.get("cd_target"))
    owed, unread = saved.get("cd_pulses"), saved.get("cd_unread")
    state = CountdownState(
        total_s=max(0, min(total, MAX_DURATION_S)),
        target=None if target is None else target - wall_offset,
        paused_left=_finite_or_none(saved.get("cd_paused_left")),
        prev_start=saved.get("cd_prev_start") is True,
        prev_stop=saved.get("cd_prev_stop") is True,
        paused=saved.get("cd_paused") is True,
        pulses=[(pulse, 0) for pulse in owed if pulse in ("finished", "aborted")][:MAX_PENDING_PULSES] if isinstance(owed, list) else [],
        unread={handle for handle in ("start", "stop") if handle in unread} if isinstance(unread, list) else set(),
    )
    if state.paused_left is not None:
        state.paused_left = min(max(0.0, state.paused_left), float(state.total_s))
        state.target = None
    if state.active and state.total_s <= 0:
        state.target = state.paused_left = None  # no duration: nothing to resume
    return state


@dataclass(frozen=True)
class SavedTarget:
    """What a restored countdown goes back to once the wall clock is set (wall-clock instants).

    A target counts only for a clock that is not earlier than the save: one
    that is, was set back since, or not set yet (a host without RTC before NTP).
    """

    target: float
    saved_at: float
    # What the clock was behind saved_at when the target was restored (negative: later).
    behind: float
    # What the wall clock was ahead of the monotonic one then.
    offset: float

    @classmethod
    def from_persisted(cls, raw: Any) -> SavedTarget | None:
        values = [_finite_or_none(value) for value in raw] if isinstance(raw, list) else []
        return cls(*values) if len(values) == 4 and None not in values else None  # type: ignore[arg-type]

    def corrected(self, wall_offset: float) -> float | None:
        """The target (monotonic) by a clock that was set since; None while it does not count."""
        return self.target - wall_offset if wall_offset - self.offset >= self.behind else None


def target_to_persisted(
    state: CountdownState, saved_at: float, wall_offset: float, boot_id: str | None, origin: SavedTarget | None
) -> dict[str, Any]:
    """What restore_target() needs besides :func:`to_persisted`; *saved_at* on the monotonic clock."""
    if state.target is None:
        return {}
    return {
        "cd_saved_at": round(saved_at + wall_offset, 1),
        "cd_boot_id": boot_id,
        "cd_boot_target": state.target,
        "cd_origin": None if origin is None else list(astuple(origin)),
    }


def restore_target(state: CountdownState, saved: dict[str, Any], now: float, wall_offset: float, boot_id: str | None = None) -> SavedTarget | None:
    """Give a state from :func:`from_persisted` its target, and return what may still correct it.

    Since a save in the same boot of the host (*boot_id*) the monotonic clock
    just ran on. After another boot only the wall clock tells; as it may be
    wrong, the countdown gets at most the time that was left at the save.
    """
    if state.target is None:
        return None
    first = SavedTarget.from_persisted(saved.get("cd_origin"))
    boot_target = _finite_or_none(saved.get("cd_boot_target"))
    if boot_id is not None and saved.get("cd_boot_id") == boot_id and boot_target is not None:
        state.target = boot_target
        clamp_target(state, now)
        return first
    wall = now + wall_offset
    target, saved_at = state.target + wall_offset, _finite_or_none(saved.get("cd_saved_at"))
    if saved_at is None:
        saved_at = wall
    left = target - saved_at
    origin = SavedTarget(target, saved_at, saved_at - wall, wall_offset)
    if first is not None and first.behind > 0:
        # Restored before by a clock earlier than the save. Far behind it was one
        # not set yet. A little, it may as well have been the one it was saved by
        # that was fast: nothing tells, so the countdown rather ends too early
        # than runs on after its end.
        origin = replace(first, offset=wall_offset)
        if first.behind > _UNSET_CLOCK_S and wall >= first.saved_at:
            target = first.target
            origin = replace(origin, behind=first.saved_at - wall)
    state.target = now + min(target - wall, left)
    clamp_target(state, now)
    return origin

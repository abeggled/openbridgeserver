"""Engine of the ``alarm_ack`` function block (Alarm mit Quittierung, #1588).

Pure and I/O-free like ``hems_surplus``: the dispatcher branch in
``GraphExecutor._eval_node`` passes the node config, the resolved inputs, the
per-node state dict and ``now``; ``LogicManager`` owns *when* the block runs
(its own scheduler, ``_alarm_ack_loop``) and persists the state with the other
node state, so an open alarm survives a restart and a save.

An alarm episode starts when the ``alarm`` input becomes true. It is reported
once at once and then every interval until it is acknowledged; ``ack`` counts
on its rising edge only, because a Read Object re-supplies its last value on
every run of the sheet and a level would acknowledge every later alarm at
once. A new episode starts only on a new rising edge of ``alarm``.

Repetitions are sent only on the block's own scheduler runs (``tick``): the
manager passes a notification on only when its trigger is fresh in the run,
and a repetition that fell due in a run started by an unrelated event would be
counted but never sent.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

from obs.logic.booleans import to_bool

DEFAULT_MESSAGE = "Alarm"
DEFAULT_INTERVAL_MIN = 5.0
MIN_INTERVAL_MIN = 1.0
CLEAR_LATCHING = "latching"
CLEAR_AUTO = "auto"

# Handles present only on the run that sent them (events, not levels).
TRIGGER_HANDLES = ("notify", "text", "acked")


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def interval_s(config: dict[str, Any], inputs: dict[str, Any]) -> float:
    """Repeat interval in seconds: the ``interval`` input (minutes) wins over the config."""
    minutes = _number(inputs.get("interval"))
    if minutes is None or minutes <= 0:
        minutes = _number(config.get("interval_min"))
    if minutes is None or minutes <= 0:
        minutes = DEFAULT_INTERVAL_MIN
    return max(MIN_INTERVAL_MIN, minutes) * 60.0


def max_repeats(config: dict[str, Any]) -> int:
    """Repetitions after the first report; 0 = unlimited."""
    number = _number(config.get("max_repeats"))
    return max(0, int(number)) if number is not None else 0


def _message(config: dict[str, Any], inputs: dict[str, Any]) -> str:
    value = inputs.get("message")
    if value is not None and str(value) != "":
        return str(value)
    configured = config.get("message")
    return str(configured) if configured not in (None, "") else DEFAULT_MESSAGE


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def next_due(state: dict[str, Any]) -> datetime | None:
    """When the next repetition is due, as the last run planned it; ``None`` for none."""
    return _parse_ts(state.get("next_due"))


def evaluate(config: dict[str, Any], inputs: dict[str, Any], state: dict[str, Any], now: datetime, *, tick: bool) -> dict[str, Any]:
    """Advance the alarm by one run and return the block's outputs.

    ``state`` is updated in place. ``None`` on an input means "nothing
    arrived" and leaves its last level untouched.
    """
    first_run = "alarm_level" not in state
    previous_alarm = state.get("alarm_level")
    previous_ack = state.get("ack_level")

    alarm_in = inputs.get("alarm")
    alarm = previous_alarm if alarm_in is None else to_bool(alarm_in)
    ack_in = inputs.get("ack")
    ack = previous_ack if ack_in is None else to_bool(ack_in)
    state["alarm_level"] = alarm
    state["ack_level"] = ack

    # The first run only takes the acknowledgement's level as its baseline: a
    # stale true from an earlier press must not acknowledge the first alarm.
    ack_edge = not first_run and ack is True and previous_ack is not True
    rising = alarm is True and previous_alarm is not True
    falling = alarm is False and previous_alarm is True
    latching = config.get("clear_mode", CLEAR_LATCHING) != CLEAR_AUTO

    active = bool(state.get("active"))
    unacked = bool(state.get("unacked"))
    count = int(state.get("count") or 0)
    result: dict[str, Any] = {}
    text: str | None = None

    if ack_edge and unacked:
        unacked = False
        result["acked"] = True
        if config.get("ack_message"):
            text = str(config["ack_message"])
        if alarm is not True:
            active = False

    if rising and not unacked:
        active = True
        unacked = True
        count = 1
        state["last_notify"] = now.isoformat()
        text = _message(config, inputs)
    elif falling and active and (not unacked or not latching):
        # The alarm ends: acknowledged before, or it clears by itself (auto).
        active = False
        unacked = False
        if config.get("end_message") and text is None:
            text = str(config["end_message"])

    repeats_left = unacked and (max_repeats(config) == 0 or count - 1 < max_repeats(config))
    last_notify = _parse_ts(state.get("last_notify"))
    period = timedelta(seconds=interval_s(config, inputs))
    if tick and repeats_left and not rising and last_notify is not None and now >= last_notify + period:
        count += 1
        state["last_notify"] = now.isoformat()
        last_notify = now
        text = _message(config, inputs)
        repeats_left = max_repeats(config) == 0 or count - 1 < max_repeats(config)

    state["active"] = active
    state["unacked"] = unacked
    state["count"] = count
    state["next_due"] = (last_notify + period).isoformat() if repeats_left and last_notify is not None else None

    result.update({"active": active, "unacked": unacked, "count": count})
    if text is not None:
        result["notify"] = True
        result["text"] = text
    return result

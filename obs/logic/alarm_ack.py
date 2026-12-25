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

Both edges count only on a value that arrived in the run itself (``arrived``):
a run started by another object merely re-supplies cached values, and an edge
taken there would be used up where its notification cannot go out. Two cached
levels count all the same: a false ``alarm`` on the block's own scheduler run,
when it comes from an object level (the sensor cleared while the server was
down; that run sends the report; a Trigger's resting value between two pulses
says nothing about the alarm, see ``level_alarm``), and a
false ``ack`` on any run (a trigger output that did not fire supplies it, so
every pulse acknowledges on its own). The first known ``ack`` level is only a
baseline, and a cached value may set it; an acknowledgement needs an observed
change from false to true.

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
# One year: anything longer means "practically never" and would overflow
# ``timedelta`` for absurd inputs such as 1e20 minutes.
MAX_INTERVAL_MIN = 525_600.0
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
    return min(MAX_INTERVAL_MIN, max(MIN_INTERVAL_MIN, minutes)) * 60.0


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


def evaluate(
    config: dict[str, Any],
    inputs: dict[str, Any],
    state: dict[str, Any],
    now: datetime,
    *,
    tick: bool,
    arrived: set[str] | None = None,
    level_alarm: bool = True,
    pulse_alarm: bool = False,
    pulse_fired: bool = False,
    ack_pulse_fired: bool = False,
) -> dict[str, Any]:
    """Advance the alarm by one run and return the block's outputs.

    ``state`` is updated in place. ``None`` on an input means "nothing
    arrived" and leaves its last level untouched. ``arrived`` names the
    inputs whose value arrived in this run; ``None`` means all of them.
    ``level_alarm`` tells whether a cached ``alarm`` value is an object's
    level (true) or may be the resting value of a pulse source (false).
    ``pulse_alarm`` tells that only impulses feed the ``alarm`` input: it
    holds no level, so no false ends an episode; only the acknowledgement
    does. ``pulse_fired`` tells that an impulse upstream fired in this run.
    A true that arrives from an impulse is a new alarm and leaves the level
    of the input as it was: beside an object's level, that level still ends
    an auto alarm the object started. ``ack_pulse_fired`` tells the same of
    the ``ack`` input: an impulse got through to it in this run.
    """
    previous_alarm = state.get("alarm_level")
    previous_ack = state.get("ack_level")

    alarm_in = inputs.get("alarm")
    if arrived is not None and "alarm" not in arrived and not (tick and level_alarm and alarm_in is not None and to_bool(alarm_in) is False):
        # A cached level starts no episode. Only on the block's own run, whose
        # report goes out, does a known false object level count, e.g. a sensor
        # that cleared while the server was down.
        alarm_in = None
    pulse = alarm_in is not None and to_bool(alarm_in) is True and (pulse_alarm or pulse_fired)
    if pulse_alarm:
        # Only impulses: the input holds no level, nor did it in a level stored before.
        previous_alarm = False if previous_alarm is not None else None
        if not pulse:
            alarm_in = None
    alarm = previous_alarm if alarm_in is None or pulse else to_bool(alarm_in)
    ack_in = inputs.get("ack")
    if not ack_pulse_fired and arrived is not None and "ack" not in arrived and previous_ack is not None and to_bool(ack_in) is not False:
        # A cached true only sets a baseline that is still unknown. A false
        # always counts: a trigger output that did not fire supplies it, and
        # a release never acknowledges, it only re-arms the next pulse.
        ack_in = None
    ack = previous_ack if ack_in is None else to_bool(ack_in)
    state["alarm_level"] = alarm
    state["ack_level"] = ack

    # Only an observed change from false counts: the first known level, from
    # an earlier press or an object without a value until now, is a baseline.
    # An impulse that gets through to the input is a press of its own, even
    # beside an object that holds the input true.
    ack_edge = ack is True and (previous_ack is False or ack_pulse_fired)
    rising = pulse or (alarm is True and previous_alarm is not True)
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
            # The alarm had already dropped out (latching): it ends now. The
            # acknowledgement message, if any, takes precedence.
            active = False
            if text is None and config.get("end_message"):
                text = str(config["end_message"])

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

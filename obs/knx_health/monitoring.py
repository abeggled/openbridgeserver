"""Active monitoring of devices and group addresses: hysteresis and scheduling rules (#1474, KNX-HEALTH-03).

Pure functions, so every state transition and scheduling rule is testable
without a bus. The service owns the loop and the bus access.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from obs.knx_health.models import ActiveState, CheckOutcome, MonitoringConfig, MonitoringMethod, OutcomeKind, PassiveState

# A monitored target: ("pa", physical address) or ("ga", group address in internal notation).
Target = tuple[str, str]
DEVICE = "pa"
GROUP_ADDRESS = "ga"

# Methods that put a telegram on the bus and therefore count against the rate limit.
ACTIVE_METHODS = frozenset({MonitoringMethod.PA_CHECK, MonitoringMethod.GA_READ})
# Jitter added to every scheduled check: up to 10 % of the interval, at most this many seconds.
MAX_JITTER_S = 300.0
# After a (re)connect the first checks are spread over at most this many seconds after the startup delay.
STARTUP_SPREAD_S = 60.0


@dataclass
class CheckState:
    state: ActiveState = ActiveState.UNKNOWN
    alarm_active: bool = False
    last_checked_at: datetime | None = None
    last_success_at: datetime | None = None
    response_ms: float | None = None
    consecutive_ok: int = 0
    consecutive_fail: int = 0
    last_method: MonitoringMethod | None = None
    last_error_code: str | None = None
    last_error_params: dict[str, Any] = field(default_factory=dict)
    next_check_at: datetime | None = None


@dataclass(frozen=True)
class Transition:
    previous: ActiveState
    current: ActiveState
    alarm_raised: bool = False
    alarm_cleared: bool = False

    @property
    def changed(self) -> bool:
        return self.previous is not self.current


def apply_outcome(state: CheckState, outcome: CheckOutcome, config: MonitoringConfig, now: datetime) -> Transition:
    """Fold one check outcome into ``state`` with hysteresis.

    * success: the success series grows, the failure series resets. A device in
      ``unreachable`` returns to ``reachable`` only after ``recover_threshold``
      successes in a row; from every other state one success is enough.
    * failure: the failure series grows, the success series resets. The alarm
      (``unreachable``) is raised only after ``fail_threshold`` failures in a
      row; before that the device is ``suspect``. A single timeout therefore
      never raises the alarm unless the threshold is 1.
    * blocked / unsupported: the check could not be carried out reliably. Both
      series stay untouched and an active alarm stays active — it is neither a
      failure nor a recovery. Without an alarm the state shows why.
    """
    previous = state.state
    alarm_before = state.alarm_active
    state.last_checked_at = now
    state.last_method = outcome.method
    if outcome.kind is OutcomeKind.SUCCESS:
        state.consecutive_ok += 1
        state.consecutive_fail = 0
        state.last_success_at = now
        state.response_ms = outcome.response_ms
        state.last_error_code = None
        state.last_error_params = {}
        if not state.alarm_active or state.consecutive_ok >= config.recover_threshold:
            state.state = ActiveState.REACHABLE
            state.alarm_active = False
    elif outcome.kind is OutcomeKind.FAILURE:
        state.consecutive_fail += 1
        state.consecutive_ok = 0
        state.response_ms = None
        state.last_error_code = outcome.code
        state.last_error_params = dict(outcome.params)
        if state.consecutive_fail >= config.fail_threshold:
            state.state = ActiveState.UNREACHABLE
            state.alarm_active = True
        elif not state.alarm_active:
            state.state = ActiveState.SUSPECT
    else:
        state.last_error_code = outcome.code
        state.last_error_params = dict(outcome.params)
        if not state.alarm_active:
            state.state = ActiveState.BLOCKED if outcome.kind is OutcomeKind.BLOCKED else ActiveState.UNSUPPORTED
    return Transition(
        previous=previous,
        current=state.state,
        alarm_raised=state.alarm_active and not alarm_before,
        alarm_cleared=alarm_before and not state.alarm_active,
    )


def jitter_s(interval_s: int, rng: random.Random | None = None) -> float:
    """Random offset for a scheduled check, against synchronized telegram peaks."""
    upper = min(interval_s * 0.1, MAX_JITTER_S)
    return (rng or random).uniform(0.0, upper)


def period_s(config: MonitoringConfig) -> int:
    """Seconds between two evaluations.

    A passive watch sends nothing, so it needs no own period: its window is the
    period — each evaluation asks whether a telegram came within one window.
    """
    window_s = getattr(config, "passive_window_s", None)
    if config.method is MonitoringMethod.GA_PASSIVE and window_s:
        return int(window_s)
    return config.interval_s


def next_due(now: datetime, config: MonitoringConfig, rng: random.Random | None = None) -> datetime:
    """Next check after one ran at ``now``.

    Always counted from now, never from the missed due time: an overdue check
    runs once and does not cause a catch-up burst.
    """
    period = period_s(config)
    return now + timedelta(seconds=period + jitter_s(period, rng))


def first_due_after_connect(
    ready_at: datetime, config: MonitoringConfig, rng: random.Random | None = None, *, observing_since: datetime | None = None
) -> datetime:
    """First check after a (re)connect or a new configuration: after the startup delay, staggered.

    A passive watch first needs a full window of observation since the bus is
    observed (``observing_since``, the connect), otherwise it would fail on a
    group address that simply had no chance to be sent on yet. A telegram on
    the address wakes it earlier (``KnxHealthService.observe``).
    """
    spread = min(float(period_s(config)), STARTUP_SPREAD_S)
    offset = (rng or random).uniform(0.0, spread)
    window_s = getattr(config, "passive_window_s", None)
    if config.method is MonitoringMethod.GA_PASSIVE and window_s:
        return max(ready_at, (observing_since or ready_at) + timedelta(seconds=window_s)) + timedelta(seconds=offset)
    return ready_at + timedelta(seconds=offset)


class RateLimiter:
    """Minimum spacing between two active checks of one instance."""

    def __init__(self, max_per_minute: int) -> None:
        self.max_per_minute = max_per_minute
        self._last: datetime | None = None

    @property
    def spacing_s(self) -> float:
        return 60.0 / self.max_per_minute

    def allows(self, now: datetime) -> bool:
        return self._last is None or (now - self._last).total_seconds() >= self.spacing_s

    def note(self, now: datetime) -> None:
        self._last = now

    def wait_s(self, now: datetime) -> float:
        if self._last is None:
            return 0.0
        return max(0.0, self.spacing_s - (now - self._last).total_seconds())


def passive_state(last_seen_at: datetime | None, stale_after_s: int, now: datetime) -> PassiveState:
    """``unknown`` until first seen, ``seen`` within the window, ``stale`` after it.

    ``stale`` only says that nothing was observed — event-driven devices may be
    silent for a long time legitimately.
    """
    if last_seen_at is None:
        return PassiveState.UNKNOWN
    if (now - last_seen_at).total_seconds() <= stale_after_s:
        return PassiveState.SEEN
    return PassiveState.STALE

"""Models, capability matrix and monitoring rules of the KNX health diagnostics (#1474)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from obs.knx_health.capabilities import CAPABILITY_KEYS, CONNECTION_TYPES, capability_matrix, full_matrix
from obs.knx_health.models import (
    ActiveState,
    CheckOutcome,
    DeviceMonitoringConfig,
    DiagnosticEventOut,
    GroupAddressHealthOut,
    GroupAddressMonitoringConfig,
    GroupAddressMonitoringIn,
    MonitoringConfig,
    MonitoringMethod,
    OutcomeKind,
    PassiveState,
    try_normalize_pa,
)
from obs.knx_health.monitoring import (
    MAX_JITTER_S,
    STARTUP_SPREAD_S,
    CheckState,
    RateLimiter,
    apply_outcome,
    first_due_after_connect,
    jitter_s,
    next_due,
    passive_state,
    period_s,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# MonitoringConfig
# ---------------------------------------------------------------------------


def test_monitoring_is_off_by_default():
    for config in (DeviceMonitoringConfig(), GroupAddressMonitoringConfig()):
        assert config.method is MonitoringMethod.NONE and config.enabled is False and config.active is False
    assert DeviceMonitoringConfig(method="pa_check", enabled=True).active is True


@pytest.mark.parametrize("method", ["ga_read", "ga_passive"])
def test_a_device_is_only_checked_by_its_physical_address(method):
    with pytest.raises(ValidationError, match="none or pa_check"):
        DeviceMonitoringConfig(method=method)


def test_a_group_address_is_not_pa_checked():
    with pytest.raises(ValidationError, match="none, ga_read or ga_passive"):
        GroupAddressMonitoringConfig(method="pa_check")


@pytest.mark.parametrize("notation", ["1/2/3", "1/515", "2563", " 1/2/3 "])
def test_group_address_is_normalized_from_every_notation(notation):
    body = GroupAddressMonitoringIn(group_address=notation, method="ga_read", expected_source="1.01.005")
    assert body.group_address == "1/2/3"
    config = body.config()
    assert isinstance(config, GroupAddressMonitoringConfig) and config.expected_source == "1.1.5"
    assert "group_address" not in config.model_dump()


def test_invalid_group_address_is_rejected():
    with pytest.raises(ValidationError):
        GroupAddressMonitoringIn(group_address="99/99/999")


@pytest.mark.parametrize("value,expected", [("  ", None), (None, None), ("15.15.255", "15.15.255")])
def test_expected_source(value, expected):
    assert GroupAddressMonitoringConfig(expected_source=value).expected_source == expected


@pytest.mark.parametrize("value", ["1.1", "16.1.1", "1.1.256", "abc"])
def test_invalid_expected_source_is_rejected(value):
    with pytest.raises(ValidationError, match="expected_source"):
        GroupAddressMonitoringConfig(expected_source=value)
    assert try_normalize_pa(value) is None


def test_passive_group_method_requires_a_window():
    with pytest.raises(ValidationError, match="passive_window_s"):
        GroupAddressMonitoringConfig(method="ga_passive")
    assert GroupAddressMonitoringConfig(method="ga_passive", passive_window_s=600).passive_window_s == 600


def test_group_address_health_out_hands_out_the_internal_notation():
    assert GroupAddressHealthOut(group_address="2563").group_address == "1/2/3"


@pytest.mark.parametrize("field,value", [("interval_s", 10), ("timeout_s", 0.1), ("fail_threshold", 0), ("recover_threshold", 99)])
def test_bounds_are_enforced(field, value):
    with pytest.raises(ValidationError):
        MonitoringConfig(**{field: value})


def test_event_group_address_is_read_tolerantly():
    base = {"id": 1, "ts": "x", "kind": "k", "severity": "info", "code": "k"}
    assert DiagnosticEventOut(**base, group_address="1/515").group_address == "1/2/3"
    assert DiagnosticEventOut(**base, group_address=None).group_address is None


# ---------------------------------------------------------------------------
# Capability matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("connection_type", ["tunneling", "tunneling_tcp", "tunneling_secure"])
def test_tunneling_has_confirmations(connection_type):
    matrix = capability_matrix(connection_type)
    assert matrix["confirmations"].availability == "available"
    assert matrix["confirmation_timeouts"].availability == "available"
    assert matrix["tunnel_sequence_errors"].availability == "not_exposed"
    assert matrix["pa_check"].availability == "available"


@pytest.mark.parametrize("connection_type", ["routing", "routing_secure"])
def test_routing_confirmations_are_local_and_unavailable(connection_type):
    matrix = capability_matrix(connection_type)
    assert matrix["confirmations"].availability == "unavailable"
    assert matrix["connection_losses"].availability == "limited"
    assert matrix["pa_check"].availability == "interface_dependent"


def test_unknown_connection_type_counts_as_tunneling():
    assert capability_matrix("whatever")["confirmations"].availability == "available"


def test_physical_bus_values_are_never_available_and_nothing_is_lab_verified():
    matrix = full_matrix()
    assert set(matrix) == set(CONNECTION_TYPES)
    for cells in matrix.values():
        assert list(cells) == list(CAPABILITY_KEYS)
        for key in ("collisions", "bit_errors", "bus_voltage", "bus_load_percent"):
            assert cells[key].availability == "unavailable"
        assert cells["repeat_flag"].availability == "interface_dependent"
        assert not any(cell.lab_verified for cell in cells.values())


# ---------------------------------------------------------------------------
# Hysteresis
# ---------------------------------------------------------------------------


def _outcome(kind: OutcomeKind, code: str = "ok", response_ms: float | None = None) -> CheckOutcome:
    return CheckOutcome(kind=kind, method=MonitoringMethod.PA_CHECK, code=code, response_ms=response_ms, params={"x": 1})


CONFIG = MonitoringConfig(method="pa_check", enabled=True, fail_threshold=3, recover_threshold=2)


def test_first_success_makes_reachable():
    state = CheckState()
    transition = apply_outcome(state, _outcome(OutcomeKind.SUCCESS, response_ms=12.5), CONFIG, NOW)
    assert state.state is ActiveState.REACHABLE
    assert state.response_ms == 12.5
    assert state.last_success_at == NOW and state.last_checked_at == NOW
    assert transition.changed and not transition.alarm_raised and not transition.alarm_cleared


def test_single_timeout_is_only_suspect_and_the_alarm_needs_the_threshold():
    state = CheckState(state=ActiveState.REACHABLE)
    first = apply_outcome(state, _outcome(OutcomeKind.FAILURE, "noResponse"), CONFIG, NOW)
    assert state.state is ActiveState.SUSPECT and not first.alarm_raised
    assert state.last_error_code == "noResponse" and state.last_error_params == {"x": 1}
    apply_outcome(state, _outcome(OutcomeKind.FAILURE, "noResponse"), CONFIG, NOW)
    third = apply_outcome(state, _outcome(OutcomeKind.FAILURE, "noResponse"), CONFIG, NOW)
    assert state.state is ActiveState.UNREACHABLE and state.alarm_active
    assert third.alarm_raised and state.consecutive_fail == 3


def test_recovery_needs_the_recover_threshold():
    state = CheckState(state=ActiveState.UNREACHABLE, alarm_active=True, consecutive_fail=3)
    first = apply_outcome(state, _outcome(OutcomeKind.SUCCESS), CONFIG, NOW)
    assert state.state is ActiveState.UNREACHABLE and not first.changed
    # A failure while recovering keeps the alarm and does not drop to suspect.
    apply_outcome(state, _outcome(OutcomeKind.FAILURE, "noResponse"), CONFIG, NOW)
    assert state.state is ActiveState.UNREACHABLE and state.alarm_active
    apply_outcome(state, _outcome(OutcomeKind.SUCCESS), CONFIG, NOW)
    second = apply_outcome(state, _outcome(OutcomeKind.SUCCESS), CONFIG, NOW)
    assert state.state is ActiveState.REACHABLE and not state.alarm_active
    assert second.alarm_cleared and state.last_error_code is None


@pytest.mark.parametrize("kind,expected", [(OutcomeKind.BLOCKED, ActiveState.BLOCKED), (OutcomeKind.UNSUPPORTED, ActiveState.UNSUPPORTED)])
def test_blocked_and_unsupported_never_count_as_failure(kind, expected):
    state = CheckState(state=ActiveState.SUSPECT, consecutive_fail=2, consecutive_ok=0)
    apply_outcome(state, _outcome(kind, "dataSecure"), CONFIG, NOW)
    assert state.state is expected
    assert state.consecutive_fail == 2
    assert state.last_error_code == "dataSecure"


def test_blocked_keeps_an_active_alarm():
    state = CheckState(state=ActiveState.UNREACHABLE, alarm_active=True)
    transition = apply_outcome(state, _outcome(OutcomeKind.BLOCKED, "busy"), CONFIG, NOW)
    assert state.state is ActiveState.UNREACHABLE and state.alarm_active and not transition.changed


def test_threshold_one_alarms_immediately():
    config = MonitoringConfig(method="pa_check", fail_threshold=1, recover_threshold=1)
    state = CheckState()
    assert apply_outcome(state, _outcome(OutcomeKind.FAILURE, "noResponse"), config, NOW).alarm_raised
    assert apply_outcome(state, _outcome(OutcomeKind.SUCCESS), config, NOW).alarm_cleared


# ---------------------------------------------------------------------------
# Scheduling rules
# ---------------------------------------------------------------------------


def test_jitter_is_bounded():
    rng = random.Random(1)
    assert all(0 <= jitter_s(100, rng) <= 10 for _ in range(50))
    assert all(0 <= jitter_s(7 * 86400, rng) <= MAX_JITTER_S for _ in range(50))
    assert 0 <= jitter_s(100) <= 10


def test_next_due_counts_from_now_without_catch_up():
    config = MonitoringConfig(interval_s=600)
    due = next_due(NOW, config, random.Random(2))
    assert NOW + timedelta(seconds=600) <= due <= NOW + timedelta(seconds=660)


def test_first_due_after_connect_is_staggered_after_the_startup_delay():
    config = MonitoringConfig(method="pa_check", interval_s=600)
    due = first_due_after_connect(NOW, config, random.Random(3))
    assert NOW <= due <= NOW + timedelta(seconds=STARTUP_SPREAD_S)
    assert NOW <= first_due_after_connect(NOW, config) <= NOW + timedelta(seconds=STARTUP_SPREAD_S)


def test_first_passive_evaluation_waits_a_full_window():
    config = GroupAddressMonitoringConfig(method="ga_passive", passive_window_s=900, interval_s=600)
    due = first_due_after_connect(NOW, config, random.Random(4))
    assert NOW + timedelta(seconds=900) <= due <= NOW + timedelta(seconds=900 + STARTUP_SPREAD_S)
    # Observed long enough already (a new watch on a running bus): no extra wait.
    due = first_due_after_connect(NOW, config, random.Random(4), observing_since=NOW - timedelta(hours=1))
    assert NOW <= due <= NOW + timedelta(seconds=STARTUP_SPREAD_S)
    # Observed for a part of the window: the rest of it.
    due = first_due_after_connect(NOW, config, random.Random(4), observing_since=NOW - timedelta(seconds=300))
    assert NOW + timedelta(seconds=600) <= due <= NOW + timedelta(seconds=600 + STARTUP_SPREAD_S)


def test_a_passive_watch_is_evaluated_once_per_window():
    passive = GroupAddressMonitoringConfig(method="ga_passive", passive_window_s=900, interval_s=60)
    assert period_s(passive) == 900
    assert NOW + timedelta(seconds=900) <= next_due(NOW, passive, random.Random(2)) <= NOW + timedelta(seconds=990)
    assert period_s(GroupAddressMonitoringConfig(method="ga_read", interval_s=120)) == 120
    assert period_s(GroupAddressMonitoringConfig.model_construct(method=MonitoringMethod.GA_PASSIVE, passive_window_s=None, interval_s=60)) == 60


def test_rate_limiter_spacing():
    limiter = RateLimiter(6)
    assert limiter.spacing_s == 10
    assert limiter.allows(NOW) and limiter.wait_s(NOW) == 0
    limiter.note(NOW)
    assert not limiter.allows(NOW + timedelta(seconds=5))
    assert limiter.wait_s(NOW + timedelta(seconds=4)) == 6
    assert limiter.wait_s(NOW + timedelta(seconds=40)) == 0
    assert limiter.allows(NOW + timedelta(seconds=10))


def test_passive_state():
    assert passive_state(None, 60, NOW) is PassiveState.UNKNOWN
    assert passive_state(NOW - timedelta(seconds=60), 60, NOW) is PassiveState.SEEN
    assert passive_state(NOW - timedelta(seconds=61), 60, NOW) is PassiveState.STALE

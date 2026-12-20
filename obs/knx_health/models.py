"""Typed models of the KNX health and bus diagnostics (#1474).

Kept apart from ``DataValueEvent`` on purpose: diagnostic states and events are
no datapoint values and never travel over the EventBus value path.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from obs.adapters.knx.group_address import normalize_ga, try_normalize_ga

# ---------------------------------------------------------------------------
# States
# ---------------------------------------------------------------------------


class PassiveState(StrEnum):
    """Passive observation of a device. ``stale`` is no proof of a failure."""

    UNKNOWN = "unknown"
    SEEN = "seen"
    STALE = "stale"


class ActiveState(StrEnum):
    """Result of active checks, with hysteresis (see ``monitoring.apply_outcome``)."""

    UNKNOWN = "unknown"
    REACHABLE = "reachable"
    SUSPECT = "suspect"
    UNREACHABLE = "unreachable"
    BLOCKED = "blocked"
    UNSUPPORTED = "unsupported"


class MonitoringMethod(StrEnum):
    NONE = "none"
    PA_CHECK = "pa_check"
    GA_READ = "ga_read"
    GA_PASSIVE = "ga_passive"


class OutcomeKind(StrEnum):
    """What a single check produced.

    ``success``/``failure`` feed the hysteresis. ``blocked``/``unsupported`` mean
    the check could not be carried out reliably — they never count as a failure
    of the device.
    """

    SUCCESS = "success"
    FAILURE = "failure"
    BLOCKED = "blocked"
    UNSUPPORTED = "unsupported"


# Bounds of the per-device configuration.
INTERVAL_MIN_S = 60
INTERVAL_MAX_S = 7 * 86400
TIMEOUT_MIN_S = 1.0
TIMEOUT_MAX_S = 30.0
THRESHOLD_MAX = 20
PASSIVE_WINDOW_MIN_S = 60
PASSIVE_WINDOW_MAX_S = 7 * 86400


_PA_RE = re.compile(r"^\s*(\d{1,2})\.(\d{1,2})\.(\d{1,3})\s*$")


def try_normalize_pa(value: Any) -> str | None:
    """Physical address ``area.line.device`` without leading zeros, or None if invalid."""
    match = _PA_RE.match(str(value or ""))
    if match is None:
        return None
    area, line, device = (int(part) for part in match.groups())
    if area > 15 or line > 15 or device > 255:
        return None
    return f"{area}.{line}.{device}"


class MonitoringConfig(BaseModel):
    """Settings every active monitoring shares: scheduling, timeout and hysteresis.

    Off by default (#1474: no extra bus load after an update).
    """

    method: MonitoringMethod = MonitoringMethod.NONE
    enabled: bool = False
    adapter_instance_id: str | None = None
    interval_s: int = Field(default=3600, ge=INTERVAL_MIN_S, le=INTERVAL_MAX_S)
    timeout_s: float = Field(default=3.0, ge=TIMEOUT_MIN_S, le=TIMEOUT_MAX_S)
    fail_threshold: int = Field(default=3, ge=1, le=THRESHOLD_MAX)
    recover_threshold: int = Field(default=2, ge=1, le=THRESHOLD_MAX)

    @property
    def active(self) -> bool:
        return self.enabled and self.method is not MonitoringMethod.NONE


DEVICE_METHODS = frozenset({MonitoringMethod.NONE, MonitoringMethod.PA_CHECK})
GROUP_ADDRESS_METHODS = frozenset({MonitoringMethod.NONE, MonitoringMethod.GA_READ, MonitoringMethod.GA_PASSIVE})


class DeviceMonitoringConfig(MonitoringConfig):
    """Monitoring of a device, keyed by its physical address: only the PA check addresses a device."""

    stale_after_s: int | None = Field(default=None, ge=PASSIVE_WINDOW_MIN_S, le=PASSIVE_WINDOW_MAX_S)

    @field_validator("method")
    @classmethod
    def _device_method(cls, value: MonitoringMethod) -> MonitoringMethod:
        if value not in DEVICE_METHODS:
            raise ValueError("a device is monitored with the method none or pa_check")
        return value


class GroupAddressMonitoringConfig(MonitoringConfig):
    """Monitoring of a group address: does the function still answer or send?

    Any device may answer a read or send on a group address, so a sender is no
    target here but an optional expectation (``expected_source``).
    """

    passive_window_s: int | None = Field(default=None, ge=PASSIVE_WINDOW_MIN_S, le=PASSIVE_WINDOW_MAX_S)
    expected_source: str | None = None

    @field_validator("method")
    @classmethod
    def _group_address_method(cls, value: MonitoringMethod) -> MonitoringMethod:
        if value not in GROUP_ADDRESS_METHODS:
            raise ValueError("a group address is monitored with the method none, ga_read or ga_passive")
        return value

    @field_validator("expected_source")
    @classmethod
    def _normalize_expected_source(cls, value: str | None) -> str | None:
        if value is None or not str(value).strip():
            return None
        normalized = try_normalize_pa(value)
        if normalized is None:
            raise ValueError("expected_source is no valid physical address")
        return normalized

    @model_validator(mode="after")
    def _check_method_requirements(self) -> GroupAddressMonitoringConfig:
        if self.method is MonitoringMethod.GA_PASSIVE and self.passive_window_s is None:
            raise ValueError("passive_window_s is required for the method ga_passive")
        return self


class GroupAddressMonitoringIn(GroupAddressMonitoringConfig):
    """Request body: the monitored group address travels in the body (it contains slashes)."""

    group_address: str

    # Entrance (#1296): every ETS notation → internal three-level notation.
    @field_validator("group_address")
    @classmethod
    def _normalize_group_address(cls, value: str) -> str:
        normalized = try_normalize_ga(value)
        if normalized is None:
            raise ValueError("group_address is no valid KNX group address")
        return normalized

    def config(self) -> GroupAddressMonitoringConfig:
        return GroupAddressMonitoringConfig.model_validate(self.model_dump(exclude={"group_address"}))


class InstanceSettings(BaseModel):
    """Per adapter-instance settings of the diagnostics and the monitoring scheduler."""

    maintenance: bool = False
    # Global rate limit of active checks (PA check / GA read) per instance.
    max_checks_per_minute: int = Field(default=6, ge=1, le=60)
    # Wait after OBS start and after every (re)connect before the first active check.
    startup_delay_s: int = Field(default=120, ge=0, le=3600)
    # Default window after which a passively observed device counts as stale.
    passive_stale_after_s: int = Field(default=86400, ge=PASSIVE_WINDOW_MIN_S, le=PASSIVE_WINDOW_MAX_S)
    # Bus health thresholds over the rolling 5-minute window.
    repeat_ratio_threshold: float = Field(default=0.2, gt=0.0, le=1.0)
    repeat_min_frames: int = Field(default=50, ge=1, le=100000)
    confirmation_error_threshold: int = Field(default=5, ge=1, le=100000)


# ---------------------------------------------------------------------------
# Check outcome
# ---------------------------------------------------------------------------


class Responder(BaseModel):
    individual_address: str
    response_ms: float | None = None


class CheckOutcome(BaseModel):
    kind: OutcomeKind
    method: MonitoringMethod
    code: str  # i18n key suffix under knxHealth.cause.*
    response_ms: float | None = None
    responders: list[Responder] = Field(default_factory=list)
    params: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# API output
# ---------------------------------------------------------------------------


class ObservationOut(BaseModel):
    adapter_instance_id: str
    adapter_instance_name: str | None = None
    individual_address: str
    first_seen_at: str
    last_seen_at: str
    last_group_address: str | None = None
    last_destination_individual: str | None = None
    last_apci: str = ""
    last_data_secure: bool = False
    last_repeated: bool = False
    frame_count: int = 0


class CheckStateOut(BaseModel):
    state: ActiveState = ActiveState.UNKNOWN
    alarm_active: bool = False
    last_checked_at: str | None = None
    last_success_at: str | None = None
    response_ms: float | None = None
    consecutive_ok: int = 0
    consecutive_fail: int = 0
    last_method: MonitoringMethod | None = None
    last_error_code: str | None = None
    last_error_params: dict[str, Any] = Field(default_factory=dict)
    next_check_at: str | None = None


class DeviceHealthOut(BaseModel):
    individual_address: str
    known: bool = True
    name: str = ""
    passive_state: PassiveState = PassiveState.UNKNOWN
    stale_after_s: int
    last_seen_at: str | None = None
    observations: list[ObservationOut] = Field(default_factory=list)
    monitoring: DeviceMonitoringConfig = Field(default_factory=DeviceMonitoringConfig)
    check: CheckStateOut = Field(default_factory=CheckStateOut)


class DeviceHealthPage(BaseModel):
    items: list[DeviceHealthOut]
    unknown_sources: int = 0


class DatapointRefOut(BaseModel):
    id: str
    name: str


class GroupAddressHealthOut(BaseModel):
    group_address: str
    name: str = ""
    datapoints: list[DatapointRefOut] = Field(default_factory=list)
    monitoring: GroupAddressMonitoringConfig = Field(default_factory=GroupAddressMonitoringConfig)
    check: CheckStateOut = Field(default_factory=CheckStateOut)
    last_seen_at: str | None = None
    last_source: str | None = None

    # Entrance (#1296): every reader hands out the internal notation.
    @field_validator("group_address")
    @classmethod
    def _normalize_group_address(cls, value: str) -> str:
        return normalize_ga(value)


class UnknownSourceOut(BaseModel):
    individual_address: str
    last_seen_at: str
    observations: list[ObservationOut]


EventSeverity = Literal["info", "warning", "error"]


class DiagnosticEventOut(BaseModel):
    id: int
    ts: str
    adapter_instance_id: str | None = None
    kind: str
    severity: EventSeverity
    individual_address: str | None = None
    group_address: str | None = None
    code: str
    params: dict[str, Any] = Field(default_factory=dict)

    # Stored internal already (trigger-protected); tolerant like every other reader (#1296).
    @field_validator("group_address")
    @classmethod
    def _normalize_group_address(cls, value: str | None) -> str | None:
        return try_normalize_ga(value)


class TalkerOut(BaseModel):
    source: str
    destination: str | None = None
    frames: int
    repeated: int


class BusBucketOut(BaseModel):
    bucket_start: str
    frames_in: int = 0
    repeated_in: int = 0
    logical_in: int = 0
    frames_out: int = 0
    diagnostic_out: int = 0
    confirmations: int = 0
    confirmation_errors: int = 0
    confirmation_timeouts: int = 0
    send_errors: int = 0
    parse_errors: int = 0
    unsupported_frames: int = 0
    secure_undecodable: int = 0
    connection_losses: int = 0


class BusSummaryOut(BaseModel):
    window_s: int
    frames_in: int = 0
    repeated_in: int = 0
    logical_in: int = 0
    repeat_ratio: float | None = None
    frames_per_s: float = 0.0
    logical_per_s: float = 0.0
    frames_out: int = 0
    diagnostic_out: int = 0
    confirmation_errors: int = 0
    confirmation_timeouts: int = 0
    parse_errors: int = 0
    unsupported_frames: int = 0
    secure_undecodable: int = 0
    connection_losses: int = 0
    hop_counts: dict[str, int] = Field(default_factory=dict)
    priorities: dict[str, int] = Field(default_factory=dict)
    top_sources_frames: list[TalkerOut] = Field(default_factory=list)
    top_sources_repeated: list[TalkerOut] = Field(default_factory=list)
    top_pairs_repeated: list[TalkerOut] = Field(default_factory=list)


class CapabilityCell(BaseModel):
    availability: Literal["available", "limited", "interface_dependent", "not_exposed", "unavailable"]
    lab_verified: bool = False


class InstanceDiagnosticsOut(BaseModel):
    adapter_instance_id: str
    name: str
    connection_type: str
    running: bool
    connected: bool
    observer_installed: bool
    diagnosis_depth: Literal["telegram", "cemi", "busmonitor"]
    capabilities: dict[str, CapabilityCell]
    evidence: dict[str, int]
    settings: InstanceSettings
    bus_state: dict[str, bool]
    summary_1m: BusSummaryOut
    summary_5m: BusSummaryOut
    startup_gate_until: str | None = None


class BusHistoryOut(BaseModel):
    adapter_instance_id: str
    buckets: list[BusBucketOut]

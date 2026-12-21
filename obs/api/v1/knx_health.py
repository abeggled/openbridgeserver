"""KNX device health and bus diagnostics API (#1474, KNX-BUS-03).

Device health follows the KNX device authorization of ``knxproj``: a non-admin
principal sees exactly the devices the device list shows it. Everything that
cannot be attributed to an authorized device — bus statistics, unknown source
addresses, group address monitoring, instance settings, instance-level events —
is admin-only. Checks and configuration put telegrams on the bus or change the
scheduler, so they are admin-only as well.

Device health and group address health are separate: a device is checked by
its physical address, a group address by a read or a passive watch — any
device may answer or send on it.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator

from obs.adapters import registry as adapter_registry
from obs.adapters.knx.group_address import try_normalize_ga
from obs.api.audit import contract_audit
from obs.api.auth import Principal, get_admin_user, get_current_principal
from obs.api.v1.knxproj import _authorized_knx_device_scope, _is_admin_principal, _knx_device_schema_ready, _principal_from_dependency
from obs.db.database import Database, get_db
from obs.knx_health import store
from obs.knx_health.capabilities import full_matrix
from obs.knx_health.models import (
    BusHistoryOut,
    CapabilityCell,
    CheckOutcome,
    CheckStateOut,
    DatapointRefOut,
    DeviceHealthOut,
    DeviceHealthPage,
    DeviceMonitoringConfig,
    DiagnosticEventOut,
    GroupAddressHealthOut,
    GroupAddressMonitoringConfig,
    GroupAddressMonitoringIn,
    InstanceDiagnosticsOut,
    InstanceSettings,
    UnknownSourceOut,
    try_normalize_pa,
)
from obs.knx_health.monitoring import DEVICE, GROUP_ADDRESS, passive_state
from obs.knx_health.service import KnxHealthService, try_get_knx_health
from obs.knx_health.store import parse_ts

router = APIRouter(tags=["knx-health"])

HISTORY_MAX_MINUTES = 7 * 24 * 60
# Bound of the group addresses one overview request may ask for.
MAX_GROUP_ADDRESSES_PER_REQUEST = 200


def normalize_pa(value: str) -> str:
    """Physical address ``area.line.device`` without leading zeros; 422 for anything else."""
    normalized = try_normalize_pa(value)
    if normalized is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Ungültige physikalische Adresse")
    return normalized


def normalize_group_address(value: str) -> str:
    """Entrance (#1296): every ETS notation → internal notation; 422 for anything else."""
    normalized = try_normalize_ga(value)
    if normalized is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Ungültige Gruppenadresse")
    return normalized


def _service() -> KnxHealthService:
    service = try_get_knx_health()
    if service is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "KNX-Diagnose nicht verfügbar")
    return service


async def _visible_devices(db: Database, principal: Principal) -> dict[str, str]:
    """PA → name of the imported devices the principal may see."""
    if not await _knx_device_schema_ready(db):
        return {}
    rows = await db.fetchall("SELECT id, individual_address, name FROM knx_devices")
    if _is_admin_principal(principal):
        return {row["individual_address"]: row["name"] or "" for row in rows}
    allowed_device_ids, _ = await _authorized_knx_device_scope(db, principal)
    return {row["individual_address"]: row["name"] or "" for row in rows if row["id"] in allowed_device_ids}


def _device_health(service: KnxHealthService, pa: str, name: str, *, known: bool) -> DeviceHealthOut:
    observations = service.observations_for(pa)
    last_seen = observations[0].last_seen_at if observations else None
    stale_after_s = service.stale_after_s(pa)
    return DeviceHealthOut(
        individual_address=pa,
        known=known,
        name=name,
        passive_state=passive_state(parse_ts(last_seen), stale_after_s, service.now()),
        stale_after_s=stale_after_s,
        last_seen_at=last_seen,
        observations=observations,
        monitoring=service.monitoring_for(pa),
        check=service.check_state_out((DEVICE, pa)),
    )


@router.get("/devices", response_model=DeviceHealthPage)
async def list_device_health(
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> DeviceHealthPage:
    service = _service()
    principal = _principal_from_dependency(_user)
    devices = await _visible_devices(db, principal)
    # Admins see every imported device, so the difference is exactly the unknown sources.
    unknown = len(service.observed_addresses() - set(devices)) if _is_admin_principal(principal) else 0
    return DeviceHealthPage(
        items=[_device_health(service, pa, name, known=True) for pa, name in sorted(devices.items())],
        unknown_sources=unknown,
    )


class DeviceHealthDetailOut(DeviceHealthOut):
    events: list[DiagnosticEventOut] = Field(default_factory=list)


@router.get("/devices/{pa}", response_model=DeviceHealthDetailOut)
async def get_device_health(
    pa: str,
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> DeviceHealthDetailOut:
    service = _service()
    principal = _principal_from_dependency(_user)
    pa = normalize_pa(pa)
    devices = await _visible_devices(db, principal)
    known = pa in devices
    if not known and not (_is_admin_principal(principal) and pa in service.observed_addresses()):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"KNX Gerät {pa} nicht gefunden")
    health = _device_health(service, pa, devices.get(pa, ""), known=known)
    events = await store.list_events(
        db,
        individual_addresses={pa},
        include_instance_events=False,
        include_bus_events=_is_admin_principal(principal),
        limit=50,
    )
    return DeviceHealthDetailOut(**health.model_dump(), events=events)


async def _knx_instance_ids(db: Database) -> dict[str, str]:
    rows = await db.fetchall("SELECT id, name FROM adapter_instances WHERE UPPER(adapter_type) = 'KNX' ORDER BY name")
    return {row["id"]: row["name"] for row in rows}


@router.put(
    "/devices/{pa}/monitoring",
    response_model=DeviceMonitoringConfig,
    dependencies=[Depends(contract_audit("PUT", "/api/v1/knx/health/devices/{pa}/monitoring"))],
)
async def set_device_monitoring(
    pa: str,
    body: DeviceMonitoringConfig,
    _user: Any = Depends(get_admin_user),
    db: Database = Depends(get_db),
) -> DeviceMonitoringConfig:
    service = _service()
    pa = normalize_pa(pa)
    if body.adapter_instance_id and body.adapter_instance_id not in await _knx_instance_ids(db):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unbekannte KNX-Adapterinstanz")
    return await service.set_monitoring(pa, body)


class CheckResponse(BaseModel):
    outcome: CheckOutcome
    check: CheckStateOut


@router.post(
    "/devices/{pa}/check",
    response_model=CheckResponse,
    dependencies=[Depends(contract_audit("POST", "/api/v1/knx/health/devices/{pa}/check"))],
)
async def check_device_now(
    pa: str,
    _user: Any = Depends(get_admin_user),
) -> CheckResponse:
    service = _service()
    outcome, check = await service.check_now(normalize_pa(pa))
    return CheckResponse(outcome=outcome, check=check)


# ---------------------------------------------------------------------------
# Group address health
# ---------------------------------------------------------------------------


async def _group_address_names(db: Database, addresses: list[str]) -> dict[str, str]:
    if not addresses:
        return {}
    placeholders = ",".join("?" for _ in addresses)
    rows = await db.fetchall(f"SELECT address, name FROM knx_group_addresses WHERE address IN ({placeholders})", tuple(addresses))
    return {row["address"]: row["name"] or "" for row in rows}


async def _group_address_datapoints(db: Database, addresses: set[str]) -> dict[str, list[DatapointRefOut]]:
    """Datapoints whose KNX binding uses the group address as main or state address."""
    rows = await db.fetchall(
        """SELECT b.config, d.id, d.name FROM adapter_bindings b JOIN datapoints d ON d.id = b.datapoint_id
           WHERE UPPER(b.adapter_type) = 'KNX' ORDER BY d.name"""
    )
    result: dict[str, list[DatapointRefOut]] = {}
    for row in rows:
        # json_valid(config) is a CHECK constraint of adapter_bindings.
        config = json.loads(row["config"] or "{}")
        for key in ("group_address", "state_group_address"):
            # Stored internal already; tolerant like every other reader (#1296).
            address = try_normalize_ga(config.get(key))
            if address in addresses and all(ref.id != row["id"] for ref in result.get(address, [])):
                result.setdefault(address, []).append(DatapointRefOut(id=row["id"], name=row["name"] or ""))
    return result


@router.get("/group-addresses", response_model=list[GroupAddressHealthOut])
async def list_group_address_health(
    ga: list[str] | None = Query(None, max_length=MAX_GROUP_ADDRESSES_PER_REQUEST),
    _user: Any = Depends(get_admin_user),
    db: Database = Depends(get_db),
) -> list[GroupAddressHealthOut]:
    """Monitored group addresses; with ``ga`` exactly those, monitored or not."""
    service = _service()
    addresses = sorted({normalize_group_address(value) for value in ga}) if ga else service.monitored_group_addresses()
    names = await _group_address_names(db, addresses)
    datapoints = await _group_address_datapoints(db, set(addresses))
    result = []
    for address in addresses:
        seen = service.ga_last_seen(address)
        result.append(
            GroupAddressHealthOut(
                group_address=address,
                name=names.get(address, ""),
                datapoints=datapoints.get(address, []),
                monitoring=service.ga_monitoring_for(address),
                check=service.check_state_out((GROUP_ADDRESS, address)),
                last_seen_at=seen[0] if seen else None,
                last_source=seen[1] if seen else None,
            )
        )
    return result


@router.put(
    "/group-addresses/monitoring",
    response_model=GroupAddressMonitoringConfig,
    dependencies=[Depends(contract_audit("PUT", "/api/v1/knx/health/group-addresses/monitoring"))],
)
async def set_group_address_monitoring(
    body: GroupAddressMonitoringIn,
    _user: Any = Depends(get_admin_user),
    db: Database = Depends(get_db),
) -> GroupAddressMonitoringConfig:
    """Method ``none`` and disabled removes the monitoring of the group address."""
    service = _service()
    if body.adapter_instance_id and body.adapter_instance_id not in await _knx_instance_ids(db):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unbekannte KNX-Adapterinstanz")
    return await service.set_ga_monitoring(body.group_address, body.config())


class GroupAddressCheckRequest(BaseModel):
    group_address: str

    # Entrance (#1296): every ETS notation → internal three-level notation.
    @field_validator("group_address")
    @classmethod
    def _normalize_group_address(cls, value: str) -> str:
        normalized = try_normalize_ga(value)
        if normalized is None:
            raise ValueError("group_address is no valid KNX group address")
        return normalized


@router.post(
    "/group-addresses/check",
    response_model=CheckResponse,
    dependencies=[Depends(contract_audit("POST", "/api/v1/knx/health/group-addresses/check"))],
)
async def check_group_address_now(
    body: GroupAddressCheckRequest,
    _user: Any = Depends(get_admin_user),
) -> CheckResponse:
    service = _service()
    outcome, check = await service.check_ga_now(body.group_address)
    return CheckResponse(outcome=outcome, check=check)


@router.get("/unknown-sources", response_model=list[UnknownSourceOut])
async def list_unknown_sources(
    _user: Any = Depends(get_admin_user),
    db: Database = Depends(get_db),
) -> list[UnknownSourceOut]:
    service = _service()
    imported = (
        {row["individual_address"] for row in await db.fetchall("SELECT individual_address FROM knx_devices")}
        if await _knx_device_schema_ready(db)
        else set()
    )
    result = []
    for pa in service.observed_addresses() - imported:
        observations = service.observations_for(pa)
        result.append(UnknownSourceOut(individual_address=pa, last_seen_at=observations[0].last_seen_at, observations=observations))
    result.sort(key=lambda item: item.last_seen_at, reverse=True)
    return result


def _instance_out(service: KnxHealthService, instance_id: str, name: str) -> InstanceDiagnosticsOut:
    now = service.now()
    diag = service.instance(instance_id)
    adapter = adapter_registry.get_instance_by_id(instance_id)
    connection_type = str((getattr(adapter, "_config", None) or {}).get("connection_type") or "tunneling")
    settings = service.settings_for(instance_id)
    if diag is None:
        from obs.knx_health.bus_stats import BusAggregator
        from obs.knx_health.capabilities import capability_matrix

        empty = BusAggregator(now)
        return InstanceDiagnosticsOut(
            adapter_instance_id=instance_id,
            name=name,
            connection_type=connection_type,
            running=False,
            connected=False,
            observer_installed=False,
            diagnosis_depth="telegram",
            capabilities=capability_matrix(connection_type),
            evidence={},
            settings=settings,
            bus_state={},
            summary_1m=empty.summary(now, 1),
            summary_5m=empty.summary(now, 5),
        )
    summary_5m = diag.aggregator.summary(now, 5)
    return InstanceDiagnosticsOut(
        adapter_instance_id=instance_id,
        name=name,
        connection_type=diag.connection_type,
        running=diag.running,
        connected=diag.bus_connected(),
        observer_installed=diag.observer_installed,
        diagnosis_depth="cemi" if diag.observer_installed else "telegram",
        capabilities=service.capabilities_for(diag),
        evidence=dict(diag.evidence),
        settings=settings,
        bus_state={
            "repeat_ratio_high": diag.thresholds.repeat_high,
            "confirmation_errors_high": diag.thresholds.confirmation_high,
            # Every frame flagged as repeated is implausible: the interface likely passes on request semantics.
            "repeat_flag_implausible": summary_5m.frames_in >= settings.repeat_min_frames and summary_5m.repeated_in == summary_5m.frames_in,
        },
        summary_1m=diag.aggregator.summary(now, 1),
        summary_5m=summary_5m,
        startup_gate_until=diag.ready_at.isoformat() if diag.ready_at and diag.ready_at > now else None,
    )


@router.get("/instances", response_model=list[InstanceDiagnosticsOut])
async def list_instance_diagnostics(
    _user: Any = Depends(get_admin_user),
    db: Database = Depends(get_db),
) -> list[InstanceDiagnosticsOut]:
    service = _service()
    return [_instance_out(service, instance_id, name) for instance_id, name in (await _knx_instance_ids(db)).items()]


@router.get("/instances/{instance_id}/history", response_model=BusHistoryOut)
async def get_bus_history(
    instance_id: str,
    minutes: int = Query(60, ge=1, le=HISTORY_MAX_MINUTES),
    _user: Any = Depends(get_admin_user),
    db: Database = Depends(get_db),
) -> BusHistoryOut:
    service = _service()
    if instance_id not in await _knx_instance_ids(db):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "KNX-Adapterinstanz nicht gefunden")
    now = service.now()
    since = now - timedelta(minutes=minutes)
    buckets = await store.bus_history(db, instance_id, since)
    persisted = {bucket.bucket_start for bucket in buckets}
    diag = service.instance(instance_id)
    if diag is not None:
        # Closed buckets not yet flushed plus the running minute.
        for bucket in [*diag.aggregator.window(minutes), *diag.aggregator.pending_persist]:
            out = bucket.to_out()
            if bucket.start >= since and out.bucket_start not in persisted:
                buckets.append(out)
                persisted.add(out.bucket_start)
    buckets.sort(key=lambda bucket: bucket.bucket_start)
    return BusHistoryOut(adapter_instance_id=instance_id, buckets=buckets)


@router.put(
    "/instances/{instance_id}/settings",
    response_model=InstanceSettings,
    dependencies=[Depends(contract_audit("PUT", "/api/v1/knx/health/instances/{instance_id}/settings"))],
)
async def set_instance_settings(
    instance_id: str,
    body: InstanceSettings,
    _user: Any = Depends(get_admin_user),
    db: Database = Depends(get_db),
) -> InstanceSettings:
    service = _service()
    if instance_id not in await _knx_instance_ids(db):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "KNX-Adapterinstanz nicht gefunden")
    return await service.set_instance_settings(instance_id, body)


@router.get("/events", response_model=list[DiagnosticEventOut])
async def list_diagnostic_events(
    instance_id: str | None = Query(None),
    pa: str | None = Query(None),
    group_address: str | None = Query(None, max_length=32),
    kind: str | None = Query(None, max_length=64),
    limit: int = Query(200, ge=1, le=1000),
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> list[DiagnosticEventOut]:
    _service()
    principal = _principal_from_dependency(_user)
    addresses = {normalize_pa(pa)} if pa else None
    if _is_admin_principal(principal):
        return await store.list_events(
            db,
            adapter_instance_id=instance_id,
            individual_addresses=addresses,
            group_address=normalize_group_address(group_address) if group_address else None,
            kind=kind,
            limit=limit,
        )
    visible = set(await _visible_devices(db, principal))
    addresses = visible if addresses is None else addresses & visible
    return await store.list_events(
        db,
        adapter_instance_id=instance_id,
        individual_addresses=addresses,
        include_instance_events=False,
        include_bus_events=False,
        kind=kind,
        limit=limit,
    )


@router.get("/capabilities", response_model=dict[str, dict[str, CapabilityCell]])
async def get_capability_matrix(_user: Any = Depends(get_admin_user)) -> dict[str, dict[str, CapabilityCell]]:
    return full_matrix()

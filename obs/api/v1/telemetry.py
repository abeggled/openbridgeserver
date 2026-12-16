"""Telemetry API (issue #1237) — opt-in usage statistics, administrators only.

GET  /api/v1/system/telemetry              consent, installation ID, time of the last ping
PUT  /api/v1/system/telemetry              give or withdraw the consents
GET  /api/v1/system/telemetry/preview      exactly the JSON a ping contains
POST /api/v1/system/telemetry/reset-id     replace the installation ID
POST /api/v1/system/telemetry/prompt-seen  the one-time question has been shown
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi import status as http_status
from pydantic import BaseModel

from obs.api.audit import AuditLogWriter, build_audit_context
from obs.api.auth import get_admin_user
from obs.db.database import Database, get_db
from obs.telemetry.scheduler import TelemetryService, get_optional_telemetry_service

router = APIRouter(tags=["system"])


class TelemetryStatusOut(BaseModel):
    # telemetry.enabled = false in the configuration: nothing can be switched on here.
    config_locked: bool
    basic_consent: bool | None
    features_consent: bool | None
    # The one-time question after login is still to be asked.
    consent_prompt_due: bool
    installation_id: str | None
    last_sent_at: datetime | None
    endpoint: str


class TelemetryConsentIn(BaseModel):
    basic_consent: bool
    features_consent: bool = False


def _service() -> TelemetryService:
    service = get_optional_telemetry_service()
    if service is None:
        raise HTTPException(status_code=http_status.HTTP_503_SERVICE_UNAVAILABLE, detail="Telemetry not initialized")
    return service


def _changeable_service(service: TelemetryService = Depends(_service)) -> TelemetryService:
    if service.config_locked:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail="Telemetry is disabled by configuration (telemetry.enabled = false)")
    return service


def _status_out(service: TelemetryService) -> TelemetryStatusOut:
    state = service.state
    return TelemetryStatusOut(
        config_locked=service.config_locked,
        basic_consent=state.basic_consent,
        features_consent=state.features_consent,
        consent_prompt_due=service.consent_prompt_due,
        installation_id=state.installation_id,
        last_sent_at=state.last_sent_at,
        endpoint=service.endpoint,
    )


@router.get("/telemetry", response_model=TelemetryStatusOut)
async def get_telemetry(
    _admin: str = Depends(get_admin_user),
    service: TelemetryService = Depends(_service),
) -> TelemetryStatusOut:
    return _status_out(service)


@router.put("/telemetry", response_model=TelemetryStatusOut)
async def set_telemetry_consent(
    body: TelemetryConsentIn,
    request: Request,
    _admin: str = Depends(get_admin_user),
    service: TelemetryService = Depends(_changeable_service),
    db: Database = Depends(get_db),
) -> TelemetryStatusOut:
    """Give or withdraw the consents. Withdrawing the basic one also deletes the data on the server."""
    before = service.state
    after = await service.set_consent(basic=body.basic_consent, features=body.features_consent)
    await AuditLogWriter(db, build_audit_context(request, _admin)).write_contract(
        "PUT",
        "/api/v1/system/telemetry",
        resource_id="global",
        details={
            "before": {"basic_consent": before.basic_consent, "features_consent": before.features_consent},
            "after": {"basic_consent": after.basic_consent, "features_consent": after.features_consent},
        },
    )
    return _status_out(service)


@router.get("/telemetry/preview")
async def preview_telemetry(
    features: bool | None = None,
    _admin: str = Depends(get_admin_user),
    service: TelemetryService = Depends(_service),
) -> dict[str, Any]:
    """The payload of the next ping. Without consent there is no ID yet: ``installation_id`` is null.

    ``features`` shows the payload with or without feature usage before that is decided; the
    default follows the stored consent. Nothing is sent or saved either way.
    """
    return await service.build_payload(features)


@router.post("/telemetry/reset-id", response_model=TelemetryStatusOut)
async def reset_telemetry_id(
    request: Request,
    _admin: str = Depends(get_admin_user),
    service: TelemetryService = Depends(_changeable_service),
    db: Database = Depends(get_db),
) -> TelemetryStatusOut:
    if service.state.installation_id is None:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail="No installation ID exists without consent")
    await service.reset_id()
    await AuditLogWriter(db, build_audit_context(request, _admin)).write_contract("POST", "/api/v1/system/telemetry/reset-id", resource_id="global")
    return _status_out(service)


@router.post("/telemetry/prompt-seen", response_model=TelemetryStatusOut)
async def mark_telemetry_prompt_seen(
    request: Request,
    _admin: str = Depends(get_admin_user),
    service: TelemetryService = Depends(_changeable_service),
    db: Database = Depends(get_db),
) -> TelemetryStatusOut:
    await service.mark_prompt_seen()
    await AuditLogWriter(db, build_audit_context(request, _admin)).write_contract(
        "POST", "/api/v1/system/telemetry/prompt-seen", resource_id="global"
    )
    return _status_out(service)

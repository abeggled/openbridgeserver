"""DataPoints API — Phase 4

GET    /api/v1/datapoints            paginated list
POST   /api/v1/datapoints            create
POST   /api/v1/datapoints/{id}/duplicate duplicate (+ adapter bindings)
GET    /api/v1/datapoints/{id}       get one (+ current value)
PATCH  /api/v1/datapoints/{id}       update
DELETE /api/v1/datapoints/{id}       delete
GET    /api/v1/datapoints/{id}/value current value only
POST   /api/v1/datapoints/{id}/value write value (fires DataValueEvent)
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, field_serializer

from obs.api.audit import contract_audit, set_contract_audit_details, set_contract_audit_resource_id
from obs.api.auth import Principal, get_admin_user, get_current_principal
from obs.api.authz import AuthzAction, AuthzTarget, RoleGrant, authorize
from obs.api.authz_service import (
    _datapoint_read_grants,
    filter_authorized_datapoints,
    load_role_grants,
    resolve_datapoint_targets,
)
from obs.api.capabilities import ConfigCapability, audit_config_capability_use, require_config_capability
from obs.api.v1.application_audit import audit_application_contract, write_application_success
from obs.api.v1.datapoint_config import collect_datapoint_ids_from_config
from obs.api.v1.mqtt_alias import conflict_error, find_binding_reading_alias
from obs.api.v1.services.knx_traceability import KnxDatapointContextOut, build_datapoint_knx_context
from obs.api.v1.sessions import validate_session
from obs.core.event_bus import DataValueEvent, get_event_bus
from obs.core.json import exceeds_nesting
from obs.core.registry import _row_to_datapoint, get_registry
from obs.core.system_datapoints import is_system_datapoint
from obs.db.database import Database, get_db
from obs.models.datapoint import DataPointCreate, DataPointUpdate
from obs.models.visu import PageConfig

router = APIRouter(tags=["datapoints"])
logger = logging.getLogger(__name__)

_AUDITABLE_METADATA_FIELDS = (
    "name",
    "data_type",
    "unit",
    "tags",
    "mqtt_alias",
    "persist_value",
    "record_history",
    "control_class",
    "external_write_enabled",
)


def _audit_metadata_snapshot(datapoint: Any) -> dict[str, Any]:
    return {field: getattr(datapoint, field, "room_local" if field == "control_class" else None) for field in _AUDITABLE_METADATA_FIELDS}


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class NodePathSegment(BaseModel):
    node_id: str
    node_name: str


class HierarchyNodeRef(BaseModel):
    node_id: str
    node_name: str
    tree_id: str
    tree_name: str
    # Upstream PR #462 introduced the object form (node_id + node_name per
    # segment) and a display_depth hint per tree; the epic's earlier flat
    # `path: list[str]` is dropped in favour of this richer schema — IDs in
    # each segment make path-elements addressable (clickable drill-down,
    # stable identity across renames).
    node_path: list[NodePathSegment] = []
    display_depth: int = 0


class DataPointDiagnostic(BaseModel):
    type: str
    expected: str | None = None
    got: str | None = None
    source_adapter: str | None = None
    count: int = 1
    last_value: Any = None
    updated_at: str | None = None


class DataPointOut(BaseModel):
    id: uuid.UUID
    name: str
    data_type: str
    unit: str | None
    tags: list[str]
    mqtt_topic: str
    mqtt_alias: str | None
    persist_value: bool
    record_history: bool
    control_class: Literal["room_local", "central_plant"] = "room_local"
    external_write_enabled: bool = False
    # Backend-managed and read-only (#1370): no edit, duplicate, delete or value write.
    system: bool = False
    created_at: str
    updated_at: str
    # Runtime
    value: Any = None
    quality: str | None = None
    diagnostics: list[DataPointDiagnostic] = []
    # Hierarchy (populated by search endpoint, empty elsewhere)
    hierarchy_nodes: list[HierarchyNodeRef] = []

    model_config = {"from_attributes": True}

    @field_serializer("value")
    def _serialize_value(self, v: Any) -> Any:
        if isinstance(v, (bytes, bytearray)):
            return v.hex()
        if exceeds_nesting(v):
            # Not serializable; the DataPoint must stay editable to repair it (#1556).
            return None
        return v


class DataPointPage(BaseModel):
    items: list[DataPointOut]
    total: int
    page: int
    size: int
    pages: int


class ValueOut(BaseModel):
    id: uuid.UUID
    value: Any
    unit: str | None
    quality: str
    ts: str | None

    @field_serializer("value")
    def _serialize_value(self, v: Any) -> Any:
        return None if exceeds_nesting(v) else v


class WriteValueIn(BaseModel):
    value: Any


class DataPointDuplicateIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)

    model_config = {"str_strip_whitespace": True}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _coerce_value_for_type(value: Any, data_type: str) -> Any:
    """Thin alias for the shared coercion helper (see ``obs.models.types``)."""
    from obs.models.types import coerce_value_for_type

    return coerce_value_for_type(value, data_type)


def _enrich(dp: Any) -> DataPointOut:
    """Add current value/quality from registry ValueState."""
    reg = get_registry()
    state = reg.get_value(dp.id)
    return DataPointOut(
        id=dp.id,
        name=dp.name,
        data_type=dp.data_type,
        unit=dp.unit,
        tags=dp.tags,
        mqtt_topic=dp.mqtt_topic,
        mqtt_alias=dp.mqtt_alias,
        persist_value=dp.persist_value,
        record_history=dp.record_history,
        control_class=getattr(dp, "control_class", "room_local"),
        external_write_enabled=getattr(dp, "external_write_enabled", False),
        system=is_system_datapoint(dp.id),
        created_at=dp.created_at.isoformat(),
        updated_at=dp.updated_at.isoformat(),
        value=state.value if state else None,
        quality=state.quality if state else None,
        diagnostics=list(state.diagnostics.values()) if state else [],
    )


async def _reject_alias_read_by_binding(db: Database, alias: str) -> None:
    """422 when an MQTT binding reads the alias OBS publishes to (#1556)."""
    conflict = await find_binding_reading_alias(db, get_registry(), alias)
    if conflict is not None:
        raise conflict_error(conflict)


_SYSTEM_DATAPOINT_DETAIL = "System DataPoint is read-only"


def _reject_system_datapoint(dp_id: uuid.UUID) -> None:
    if is_system_datapoint(dp_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, _SYSTEM_DATAPOINT_DETAIL)


def _principal_from_dependency(value: Principal | str) -> Principal:
    if isinstance(value, Principal):
        return value
    return Principal(
        subject=value,
        type="api_key" if value.startswith("api_key:") else "user",
        is_admin=value == "admin",
    )


async def _optional_current_principal(
    request: Request,
    db: Database = Depends(get_db),
) -> Principal | None:
    auth_header = request.headers.get("Authorization")
    api_key = request.headers.get("X-API-Key")
    credentials: HTTPAuthorizationCredentials | None = None
    if auth_header:
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() == "bearer" and token:
            credentials = HTTPAuthorizationCredentials(scheme=scheme, credentials=token)

    if credentials is None and not api_key:
        return None

    try:
        return await get_current_principal(credentials=credentials, api_key=api_key, db=db)
    except HTTPException:
        return None


async def _readable_datapoint_ids(db: Database, principal: Principal, dps: list[Any]) -> list[str]:
    ordered_ids = [str(dp.id) for dp in dps]
    if principal.type == "user" and principal.is_admin:
        return ordered_ids
    return await filter_authorized_datapoints(db, principal, ordered_ids, action=AuthzAction.READ)


async def _can_read_datapoint(db: Database, principal: Principal, dp_id: uuid.UUID) -> bool:
    if principal.type == "user" and principal.is_admin:
        return True
    allowed = await filter_authorized_datapoints(db, principal, [str(dp_id)], action=AuthzAction.READ)
    return bool(allowed)


async def _has_explicit_datapoint_read_deny(db: Database, principal: Principal, dp_id: uuid.UUID) -> bool:
    return await _has_explicit_datapoint_deny(db, principal, dp_id, action=AuthzAction.READ)


async def _has_explicit_datapoint_deny(
    db: Database,
    principal: Principal,
    dp_id: uuid.UUID,
    *,
    action: AuthzAction,
    grants: list[RoleGrant] | None = None,
) -> bool:
    dp_id_str = str(dp_id)
    resolved_grants = grants if grants is not None else await load_role_grants(db, principal)
    targets_by_dp = await resolve_datapoint_targets(db, [dp_id_str])
    direct_grant_ids = {grant.node_id for grant in resolved_grants if grant.node_type == "datapoint" and grant.node_id == dp_id_str}
    for direct_dp_id in direct_grant_ids:
        targets = targets_by_dp.setdefault(direct_dp_id, [])
        if not any(target.node_type == "datapoint" and target.node_id == direct_dp_id for target in targets):
            targets.append(AuthzTarget(node_type="datapoint", node_id=direct_dp_id))
    targets = targets_by_dp.get(dp_id_str, [])
    decision = authorize(
        principal=principal,
        action=action,
        targets=targets,
        grants=_datapoint_read_grants(resolved_grants, targets) if action == AuthzAction.READ else resolved_grants,
    )
    return decision.reason == "explicit_deny"


async def _page_context_allows_datapoint_read(
    db: Database,
    request: Request,
    dp_id: uuid.UUID,
    principal: Principal | None = None,
) -> bool:
    page_id = request.headers.get("X-Page-Id")
    if not page_id or not await _page_has_datapoint(db, page_id, dp_id):
        return False

    from obs.api.v1.visu import _check_user_access, _resolve_access_with_node

    access, defining_node_id = await _resolve_access_with_node(db, page_id)
    if access in ("public", "readonly"):
        return True
    if access == "protected":
        if principal is not None and principal.type == "user":
            return True
        session_token = request.headers.get("X-Session-Token")
        validate_id = defining_node_id or page_id
        return bool(session_token and validate_session(session_token, validate_id))
    if access == "user" and principal is not None and principal.type == "user":
        return await _check_user_access(db, page_id, principal.subject) and await _can_read_datapoint(db, principal, dp_id)
    return False


async def _reload_duplicate_bindings(duplicate_id: uuid.UUID, instance_ids: list[str], db: Database) -> None:
    from obs.api.v1.bindings import _reload_adapter_instance

    for instance_id in instance_ids:
        try:
            await _reload_adapter_instance(instance_id, db)
        except Exception:
            logger.exception(
                "DataPoint %s duplicated successfully, but adapter instance %s failed to reload bindings",
                duplicate_id,
                instance_id,
            )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

_SORT_KEYS = {
    "name": lambda dp: dp.name.lower(),
    "data_type": lambda dp: dp.data_type.lower(),
    "created_at": lambda dp: dp.created_at.isoformat(),
    "updated_at": lambda dp: dp.updated_at.isoformat(),
}


@router.get("/tags", response_model=list[str])
async def list_tags(
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> list[str]:
    reg = get_registry()
    all_dps = reg.all()
    principal = _principal_from_dependency(_user)
    allowed_ids = set(await _readable_datapoint_ids(db, principal, all_dps))
    return sorted({t for dp in all_dps if str(dp.id) in allowed_ids for t in dp.tags})


@router.get("/", response_model=DataPointPage)
async def list_datapoints(
    page: int = Query(0, ge=0),
    size: int = Query(50, ge=1, le=10000),
    sort: str = Query("created_at", pattern="^(name|data_type|created_at|updated_at)$"),
    order: str = Query("asc", pattern="^(asc|desc)$"),
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> DataPointPage:
    principal = _principal_from_dependency(_user)
    reg = get_registry()
    all_dps = sorted(reg.all(), key=_SORT_KEYS[sort], reverse=(order == "desc"))
    allowed_ids = set(await _readable_datapoint_ids(db, principal, all_dps))
    readable_dps = [dp for dp in all_dps if str(dp.id) in allowed_ids]
    total = len(readable_dps)
    offset = page * size
    items = [_enrich(dp) for dp in readable_dps[offset : offset + size]]
    return DataPointPage(
        items=items,
        total=total,
        page=page,
        size=size,
        pages=max(1, (total + size - 1) // size),
    )


@router.post(
    "/",
    response_model=DataPointOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(contract_audit("POST", "/api/v1/datapoints/"))],
)
async def create_datapoint(
    body: DataPointCreate,
    _user: str = Depends(get_admin_user),
    request: Request = None,
) -> DataPointOut:
    from obs.models.types import DataTypeRegistry

    if not DataTypeRegistry.is_registered(body.data_type):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Unknown data_type '{body.data_type}'. Available: {DataTypeRegistry.names()}",
        )
    reg = get_registry()
    # Checked and stored under the lock binding create/update check their topic
    # under, so neither slips in between (#1556).
    async with _maybe_lock(reg.external_write_lock, bool(body.mqtt_alias)):
        if body.mqtt_alias:
            await _reject_alias_read_by_binding(get_db(), body.mqtt_alias)
        dp = await reg.create(body)
    if request is not None:
        set_contract_audit_resource_id(request, dp.id)
    return _enrich(dp)


@router.post("/{dp_id}/duplicate", response_model=DataPointOut, status_code=status.HTTP_201_CREATED)
@audit_application_contract(
    "POST",
    "/api/v1/datapoints/{dp_id}/duplicate",
    principal_param="_user",
    resource_param="dp_id",
)
async def duplicate_datapoint(
    dp_id: uuid.UUID,
    body: DataPointDuplicateIn,
    request: Request = None,  # type: ignore[assignment]
    _user: str = Depends(get_admin_user),
    db: Database = Depends(get_db),
) -> DataPointOut:
    _reject_system_datapoint(dp_id)
    registry = get_registry()
    now = datetime.datetime.now(datetime.UTC).isoformat()
    cancelled_after_commit: asyncio.CancelledError | None = None
    committed = False
    try:
        async with db.isolated_transaction() as transaction:
            try:
                # Acquire the SQLite write reservation before taking the binding
                # snapshot, so deleting an adapter instance cannot interleave and
                # leave copied bindings pointing at an instance that no longer exists.
                await transaction.execute("BEGIN IMMEDIATE")
                source_row = await transaction.fetchone(
                    "SELECT * FROM datapoints WHERE id=?",
                    (str(dp_id),),
                )
                if source_row is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, f"DataPoint {dp_id} not found")
                source = _row_to_datapoint(source_row)
                duplicate = registry.prepare_create(
                    DataPointCreate(
                        name=body.name,
                        data_type=source.data_type,
                        unit=source.unit,
                        tags=list(source.tags),
                        mqtt_alias=source.mqtt_alias,
                        persist_value=source.persist_value,
                        record_history=source.record_history,
                    )
                )
                binding_rows = await transaction.fetchall(
                    # A webhook binding is the public name (slug) and bearer secret
                    # (token) of one endpoint for one DataPoint. Copying it would
                    # either clone the secret or leave a dead twin that loses the
                    # slug on reload, so the duplicate gets a fresh binding instead.
                    "SELECT * FROM adapter_bindings WHERE datapoint_id=? AND adapter_type != 'WEBHOOK' ORDER BY created_at",
                    (str(dp_id),),
                )
                await registry.insert(duplicate, connection=transaction)
                if binding_rows:
                    await transaction.executemany(
                        """INSERT INTO adapter_bindings
                           (id, datapoint_id, adapter_type, adapter_instance_id, direction, config, enabled,
                            send_throttle_ms, send_on_change, send_min_delta, send_min_delta_pct,
                            value_formula, value_map, created_at, updated_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        [
                            (
                                str(uuid.uuid4()),
                                str(duplicate.id),
                                row["adapter_type"],
                                row["adapter_instance_id"],
                                row["direction"],
                                row["config"],
                                row["enabled"],
                                row["send_throttle_ms"],
                                row["send_on_change"],
                                row["send_min_delta"],
                                row["send_min_delta_pct"],
                                row["value_formula"],
                                row["value_map"],
                                now,
                                now,
                            )
                            for row in binding_rows
                        ],
                    )
            except asyncio.CancelledError:
                await asyncio.shield(transaction.rollback())
                raise
            except Exception:
                await transaction.rollback()
                raise

            commit_task = asyncio.create_task(transaction.commit())
            try:
                await asyncio.shield(commit_task)
            except asyncio.CancelledError as exc:
                try:
                    await commit_task
                except Exception:
                    await asyncio.shield(transaction.rollback())
                    raise
                cancelled_after_commit = exc
            except Exception:
                await transaction.rollback()
                raise
            committed = True
            registry.publish(duplicate)
    except asyncio.CancelledError as exc:
        if not committed:
            raise
        cancelled_after_commit = cancelled_after_commit or exc

    instance_ids = sorted({row["adapter_instance_id"] for row in binding_rows if row["enabled"] and row["adapter_instance_id"]})
    if instance_ids:
        reload_task = asyncio.create_task(_reload_duplicate_bindings(duplicate.id, instance_ids, db))
        try:
            await asyncio.shield(reload_task)
        except asyncio.CancelledError as exc:
            await reload_task
            cancelled_after_commit = cancelled_after_commit or exc
    if isinstance(db, Database):
        await write_application_success(
            db,
            request,
            _user,
            "POST",
            "/api/v1/datapoints/{dp_id}/duplicate",
            resource_id=str(duplicate.id),
            commit=True,
        )
    if cancelled_after_commit is not None:
        raise cancelled_after_commit

    return _enrich(duplicate)


@router.get("/{dp_id}", response_model=DataPointOut)
async def get_datapoint(
    dp_id: uuid.UUID,
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> DataPointOut:
    principal = _principal_from_dependency(_user)
    dp = get_registry().get(dp_id)
    if dp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"DataPoint {dp_id} not found")
    if not await _can_read_datapoint(db, principal, dp_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"DataPoint {dp_id} not found")
    return _enrich(dp)


@router.get("/{dp_id}/knx-context", response_model=KnxDatapointContextOut)
async def get_datapoint_knx_context(
    dp_id: uuid.UUID,
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> KnxDatapointContextOut:
    principal = _principal_from_dependency(_user)
    if get_registry().get(dp_id) is None or not await _can_read_datapoint(db, principal, dp_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"DataPoint {dp_id} not found")
    return await build_datapoint_knx_context(dp_id, db)


async def _has_write_semantic_binding(db: Database, dp_id: uuid.UUID) -> bool:
    """Mirrors WriteRouter's has_write_semantic_bindings (obs/core/write_router.py):
    any enabled, non-MESSAGE adapter binding, regardless of direction."""
    row = await db.fetchone(
        "SELECT 1 FROM adapter_bindings WHERE datapoint_id=? AND enabled=1 AND adapter_type != 'MESSAGE' LIMIT 1",
        (str(dp_id),),
    )
    return row is not None


async def _reject_incompatible_binding(db: Database, dp_id: uuid.UUID, data_type: str) -> None:
    """422 for a type change that an existing binding of the object cannot follow (#1548).

    Without it the binding would survive the change, and every later save of it
    from the Admin GUI, as well as restoring a JSON export, would fail on the
    type check.
    """
    from obs.api.v1.bindings import find_binding_rejecting_data_type

    message = await find_binding_rejecting_data_type(db, dp_id, data_type)
    if message is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, message)


@asynccontextmanager
async def _maybe_lock(lock: asyncio.Lock, condition: bool):
    """Only serializes via `lock` when `condition` is true — an enable-PATCH
    not touching external_write_enabled has nothing to race with
    create_binding()/update_binding()'s opt-in cleanup and shouldn't
    contend with unrelated concurrent PATCHes on other DataPoints."""
    if condition:
        async with lock:
            yield
    else:
        yield


@router.patch(
    "/{dp_id}",
    response_model=DataPointOut,
    dependencies=[Depends(contract_audit("PATCH", "/api/v1/datapoints/{dp_id}"))],
)
async def update_datapoint(
    dp_id: uuid.UUID,
    body: DataPointUpdate,
    request: Request,
    _user: Principal | str = Depends(get_current_principal),
    db: Database = Depends(get_db),
) -> DataPointOut:
    principal = _principal_from_dependency(_user)
    used_capability = False
    if principal.type == "api_key":
        used_capability = await require_config_capability(
            db,
            principal,
            ConfigCapability.DATAPOINT_METADATA_WRITE,
            target_type="datapoint",
            target_id=str(dp_id),
            request=request,
        )
    elif not principal.is_admin:
        allowed = await filter_authorized_datapoints(db, principal, [str(dp_id)], action=AuthzAction.WRITE)
        if not allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Datapoint write scope required")
    reg = get_registry()
    current_dp = reg.get(dp_id)
    if current_dp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"DataPoint {dp_id} not found")
    _reject_system_datapoint(dp_id)
    before = _audit_metadata_snapshot(current_dp)

    # `body.external_write_enabled` can only be truthy if the field was
    # explicitly submitted (its default is None), so no separate
    # `model_fields_set` check is needed here.
    can_set_external_write_true = principal.type == "user" and principal.is_admin
    enabling_external_write = bool(body.external_write_enabled) and not getattr(current_dp, "external_write_enabled", False)

    # Authorization must be resolved before any check that queries this
    # target's internal state (the binding-topology check below): otherwise
    # a principal with the metadata capability but no WRITE grant for this
    # specific target would get a different status code (422 vs 403) purely
    # depending on whether the target happens to have a binding, leaking
    # that internal state to a caller who isn't authorized to see it at all
    # (Codex review).
    if used_capability:
        allowed = await filter_authorized_datapoints(db, principal, [str(dp_id)], action=AuthzAction.WRITE)
        if not allowed or "value" in body.model_fields_set or enabling_external_write:
            # API-key principals are never administrative (see obs/api/authz.py),
            # so an API key attempting a false-to-true external_write_enabled
            # transition is always denied here — same admin-only rule as the
            # plain-user branch below, but funneled through this audit trail
            # instead of a bare HTTPException, so repeated attempts to cross
            # this gate stay visible in the capability-use audit log rather
            # than only the generic route/request logs.
            await audit_config_capability_use(
                db,
                principal,
                ConfigCapability.DATAPOINT_METADATA_WRITE,
                target_type="datapoint",
                target_id=str(dp_id),
                allowed=False,
                request=request,
            )
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Datapoint write scope required")
    elif enabling_external_write and not can_set_external_write_true:
        # Enabling this flag opens the DataPoint to any MQTT-broker-capable
        # client (see obs/core/write_router.py), a broader trust boundary than
        # ordinary datapoint WRITE authorization covers — require admin,
        # unlike other metadata fields (e.g. control_class) that a delegated
        # WRITE grant may already change. Disabling it, and re-submitting an
        # already-true value unchanged (the GUI form always resends the full
        # state on save), both stay unrestricted — only a false-to-true
        # transition needs admin. The `used_capability` branch above handles
        # the equivalent case for API keys, with its own audit trail.
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Enabling external_write_enabled requires admin")

    # Held across the binding check and the persist below — not just the
    # check alone — so a concurrent create_binding()/update_binding() can't
    # commit a new write-semantic binding in between: either that binding
    # commits first (and this check below then sees it, correctly rejecting
    # the enable) or this whole section commits first (and the binding
    # route's own opt-in cleanup then sees the now-true flag and clears it).
    # Without this, each side's check could observe the other's
    # not-yet-committed state and both changes could land together
    # (Codex review).
    # A request carrying a type takes the lock too: creating or editing a binding
    # checks the object's type under it, so neither can slip in between the binding
    # check below and the persist. Whether the type changes is decided under the
    # lock, against the type stored then (#1548).
    # A new alias takes the lock as well: binding create/update check their topic
    # against the aliases under it (#1556).
    async with _maybe_lock(reg.external_write_lock, enabling_external_write or body.data_type is not None or bool(body.mqtt_alias)):
        if enabling_external_write and await _has_write_semantic_binding(db, dp_id):
            # A DataPoint with any enabled, non-MESSAGE adapter binding already
            # has an authoritative external source/sink — a SOURCE-only binding
            # in particular means the value is meant to be a passive read-out of
            # a real device, and WriteRouter's existing non-writable-binding
            # guard (obs/core/write_router.py) rejects the MQTT set for it
            # regardless of this flag, silently making the toggle a no-op. Only
            # a genuinely bindingless DataPoint may opt in (Codex review).
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "external_write_enabled can only be set on a DataPoint with no adapter binding",
            )

        # --- Validation phase (no side effects) ---
        if body.data_type is not None:
            from obs.models.types import DataTypeRegistry

            if not DataTypeRegistry.is_registered(body.data_type):
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    f"Unknown data_type '{body.data_type}'",
                )
            if body.data_type != (reg.get(dp_id) or current_dp).data_type:
                await _reject_incompatible_binding(db, dp_id, body.data_type)

        if body.mqtt_alias and body.mqtt_alias != (reg.get(dp_id) or current_dp).mqtt_alias:
            await _reject_alias_read_by_binding(db, body.mqtt_alias)

        coerced: Any = None
        quality: str | None = None
        if "value" in body.model_fields_set:
            if body.value is not None:
                # Use the incoming data_type when it changes in the same request.
                effective_type = body.data_type if body.data_type is not None else current_dp.data_type
                try:
                    coerced = _coerce_value_for_type(body.value, effective_type)
                except ValueError as exc:
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
                quality = "good"
            else:
                quality = "uncertain"

        # --- Mutation phase (all validation passed) ---
        # value=None in model_copy keeps value updates out of DataPoint metadata;
        # DataPoint has no value field. external_write_enabled is neutralized
        # here too — at the latest possible point, using the principal's own
        # (request-invariant) authorization instead of the `enabling_external_write`
        # snapshot computed above — so a non-admin's already-gate-passed PATCH
        # (submitted while the flag already read true) can never persist a stale
        # `true` and silently revert a concurrent admin PATCH that disabled it in
        # between (Codex review: TOCTOU between the check above and this write).
        persisted_body = body
        if body.external_write_enabled and not can_set_external_write_true:
            persisted_body = persisted_body.model_copy(update={"external_write_enabled": None})
        dp = await reg.update(dp_id, persisted_body.model_copy(update={"value": None}))
    after = _audit_metadata_snapshot(dp)
    details: dict[str, Any] = {
        "before": before,
        "after": after,
        "changed_fields": [field for field in _AUDITABLE_METADATA_FIELDS if before[field] != after[field]],
    }
    if used_capability:
        details["capability"] = ConfigCapability.DATAPOINT_METADATA_WRITE.value
    if request is not None:
        set_contract_audit_details(request, details)

    if "value" in body.model_fields_set:
        await get_event_bus().publish(
            DataValueEvent(
                datapoint_id=dp_id,
                value=coerced,
                quality=quality,
                source_adapter="api",
            )
        )

    result = _enrich(dp)
    if used_capability:
        await audit_config_capability_use(
            db,
            principal,
            ConfigCapability.DATAPOINT_METADATA_WRITE,
            target_type="datapoint",
            target_id=str(dp_id),
            allowed=True,
            request=request,
        )
    return result


@router.delete(
    "/{dp_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(contract_audit("DELETE", "/api/v1/datapoints/{dp_id}"))],
)
async def delete_datapoint(
    dp_id: uuid.UUID,
    _user: str = Depends(get_admin_user),
) -> None:
    reg = get_registry()
    if reg.get(dp_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"DataPoint {dp_id} not found")
    _reject_system_datapoint(dp_id)
    await reg.delete(dp_id)


@router.get("/{dp_id}/value", response_model=ValueOut)
async def get_value(
    dp_id: uuid.UUID,
    request: Request,
    user: Principal | str | None = Depends(_optional_current_principal),
    db: Database = Depends(get_db),
) -> ValueOut:
    reg = get_registry()
    dp = reg.get(dp_id)
    if dp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"DataPoint {dp_id} not found")

    if user is None:
        # Unauthentisiert: Seitenkontext prüfen (analog zum POST-Handler)
        page_id = request.headers.get("X-Page-Id")
        if not page_id:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
        if not await _page_has_datapoint(db, page_id, dp_id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Datapoint is not part of the page")

        from obs.api.v1.visu import _resolve_access_with_node

        access, defining_node_id = await _resolve_access_with_node(db, page_id)
        if access == "protected":
            session_token = request.headers.get("X-Session-Token")
            validate_id = defining_node_id or page_id
            if not session_token or not validate_session(session_token, validate_id):
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Valid session token required")
        elif access == "user" or access not in ("public", "readonly"):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    else:
        principal = _principal_from_dependency(user)
        if not await _can_read_datapoint(db, principal, dp_id):
            if await _has_explicit_datapoint_read_deny(db, principal, dp_id):
                raise HTTPException(status.HTTP_404_NOT_FOUND, f"DataPoint {dp_id} not found")
            if not await _page_context_allows_datapoint_read(db, request, dp_id, principal):
                raise HTTPException(status.HTTP_404_NOT_FOUND, f"DataPoint {dp_id} not found")

    state = reg.get_value(dp_id)
    return ValueOut(
        id=dp_id,
        value=state.value if state else None,
        unit=dp.unit,
        quality=state.quality if state else "uncertain",
        ts=state.ts.isoformat() if state else None,
    )


async def _page_has_datapoint(db: Database, page_id: str, dp_id: uuid.UUID) -> bool:
    """Return True if the page contains a widget bound to this datapoint.

    Checks both the formal datapoint_id / status_datapoint_id fields and any
    additional datapoint IDs stored inside widget.config (used by Rolladen,
    Licht, RTR and other multi-channel widgets).
    """
    row = await db.fetchone("SELECT page_config FROM visu_nodes WHERE id = ? AND type = 'PAGE'", (page_id,))
    if not row:
        return False

    raw = row["page_config"]
    if not raw:
        return False

    try:
        page = PageConfig.model_validate_json(raw)
    except ValueError:
        return False

    dp_id_str = str(dp_id)
    for widget in page.widgets:
        if widget.datapoint_id == dp_id_str or widget.status_datapoint_id == dp_id_str:
            return True
        config_dp_ids: set[str] = set()
        collect_datapoint_ids_from_config(widget.config, config_dp_ids)
        if dp_id_str in config_dp_ids:
            return True
    return False


@router.post("/{dp_id}/value", status_code=status.HTTP_204_NO_CONTENT)
async def write_value(
    dp_id: uuid.UUID,
    body: WriteValueIn,
    request: Request,
    user: Principal | str | None = Depends(_optional_current_principal),
    db: Database = Depends(get_db),
) -> None:
    """Write a value to a DataPoint via the internal EventBus.

    Zugriffslogik:
    - Authentifizierter Principal → WRITE-Grant erforderlich (Admin-Bridge bleibt erhalten)
    - X-Page-Id Header + Seite ist 'public' → erlaubt
    - X-Page-Id Header + Seite ist 'protected' + gültiger X-Session-Token → erlaubt
    - Seite ist 'readonly' → 403 (auch mit Page-Header)
    - Seite ist 'private' ohne JWT → 401
    - Kein Auth-Kontext → 401
    """
    reg = get_registry()
    dp = reg.get(dp_id)
    if dp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"DataPoint {dp_id} not found")
    _reject_system_datapoint(dp_id)

    principal: Principal | None = None
    authenticated_write_allowed = False
    if user is not None:
        principal = _principal_from_dependency(user)
        if principal.type == "user" and principal.is_admin:
            authenticated_write_allowed = True
        else:
            grants = await load_role_grants(db, principal)
            if await _has_explicit_datapoint_deny(
                db,
                principal,
                dp_id,
                action=AuthzAction.WRITE,
                grants=grants,
            ):
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Zugriff verweigert")
            allowed = await filter_authorized_datapoints(
                db,
                principal,
                [str(dp_id)],
                action=AuthzAction.WRITE,
                grants=grants,
            )
            authenticated_write_allowed = bool(allowed)
            if not authenticated_write_allowed and getattr(dp, "control_class", "room_local") == "central_plant":
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Zugriff verweigert")
    if not authenticated_write_allowed:
        page_id = request.headers.get("X-Page-Id")
        if not page_id:
            if user is not None:
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Zugriff verweigert")
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
        if not await _page_has_datapoint(db, page_id, dp_id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Datapoint is not part of the page")

        from obs.api.v1.visu import _check_user_access, _resolve_access_with_node

        access, defining_node_id = await _resolve_access_with_node(db, page_id)
        if access == "readonly":
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Page is read-only")
        if access == "protected":
            session_token = request.headers.get("X-Session-Token")
            validate_id = defining_node_id or page_id
            if not session_token or not validate_session(session_token, validate_id):
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Valid session token required")
        elif access == "user":
            if principal is None or principal.type != "user" or not await _check_user_access(db, page_id, principal.subject):
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Zugriff verweigert")
        elif access not in ("public",):
            if user is not None:
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Zugriff verweigert")
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
        if dp.control_class == "central_plant":
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Zugriff verweigert")

    try:
        value = _coerce_value_for_type(body.value, dp.data_type)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))

    event = DataValueEvent(
        datapoint_id=dp_id,
        value=value,
        quality="good",
        source_adapter="api",
    )
    await get_event_bus().publish(event)

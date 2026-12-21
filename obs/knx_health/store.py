"""Persistence of the KNX health and bus diagnostics (#1474).

Everything here is bounded: observations are one row per (instance, PA),
monitoring and check state one row per monitored PA or group address, bus statistics are minute
aggregates kept for :data:`BUS_STATS_RETENTION_DAYS`, diagnostic events at most
:data:`EVENT_RETENTION_DAYS` days and :data:`EVENT_MAX_ROWS` rows. No raw frame
is ever stored.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any

from obs.adapters.knx.group_address import normalize_ga
from obs.knx_health.bus_stats import Bucket, top_talkers
from obs.knx_health.models import (
    ActiveState,
    BusBucketOut,
    DeviceMonitoringConfig,
    DiagnosticEventOut,
    GroupAddressMonitoringConfig,
    InstanceSettings,
    MonitoringConfig,
    MonitoringMethod,
)
from obs.knx_health.monitoring import DEVICE, GROUP_ADDRESS, CheckState, Target

logger = logging.getLogger(__name__)

BUS_STATS_RETENTION_DAYS = 7
EVENT_RETENTION_DAYS = 30
EVENT_MAX_ROWS = 10000


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def parse_ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


# ---------------------------------------------------------------------------
# Observations
# ---------------------------------------------------------------------------


async def load_observations(db: Any) -> list[dict[str, Any]]:
    rows = await db.fetchall("SELECT * FROM knx_device_observations")
    return [dict(row) for row in rows]


async def upsert_observations(db: Any, observations: list[dict[str, Any]]) -> None:
    if not observations:
        return
    async with db.transaction():
        await db.executemany(
            """INSERT INTO knx_device_observations (
                   adapter_instance_id, individual_address, first_seen_at, last_seen_at, last_group_address,
                   last_destination_individual, last_apci, last_data_secure, last_repeated, frame_count)
               SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
               WHERE EXISTS (SELECT 1 FROM adapter_instances WHERE id = ?)
               ON CONFLICT (adapter_instance_id, individual_address) DO UPDATE SET
                   last_seen_at = excluded.last_seen_at,
                   last_group_address = excluded.last_group_address,
                   last_destination_individual = excluded.last_destination_individual,
                   last_apci = excluded.last_apci,
                   last_data_secure = excluded.last_data_secure,
                   last_repeated = excluded.last_repeated,
                   frame_count = excluded.frame_count""",
            [
                (
                    obs["adapter_instance_id"],
                    obs["individual_address"],
                    obs["first_seen_at"],
                    obs["last_seen_at"],
                    obs.get("last_group_address"),
                    obs.get("last_destination_individual"),
                    obs.get("last_apci") or "",
                    int(bool(obs.get("last_data_secure"))),
                    int(bool(obs.get("last_repeated"))),
                    int(obs.get("frame_count") or 0),
                    obs["adapter_instance_id"],
                )
                for obs in observations
            ],
        )


# ---------------------------------------------------------------------------
# Monitoring configuration and check state
# ---------------------------------------------------------------------------


_STATE_TABLES = {DEVICE: ("knx_device_check_state", "individual_address"), GROUP_ADDRESS: ("knx_ga_check_state", "group_address")}


def _shared_fields(row: Any) -> dict[str, Any]:
    return {
        "method": MonitoringMethod(row["method"]),
        "enabled": bool(row["enabled"]),
        "adapter_instance_id": row["adapter_instance_id"],
        "interval_s": int(row["interval_s"]),
        "timeout_s": float(row["timeout_s"]),
        "fail_threshold": int(row["fail_threshold"]),
        "recover_threshold": int(row["recover_threshold"]),
    }


async def load_monitoring(db: Any) -> dict[Target, MonitoringConfig]:
    result: dict[Target, MonitoringConfig] = {}
    for row in await db.fetchall("SELECT * FROM knx_device_monitoring"):
        result[(DEVICE, row["individual_address"])] = DeviceMonitoringConfig.model_construct(
            **_shared_fields(row), stale_after_s=row["stale_after_s"]
        )
    for row in await db.fetchall("SELECT * FROM knx_ga_monitoring"):
        result[(GROUP_ADDRESS, normalize_ga(row["group_address"]))] = GroupAddressMonitoringConfig.model_construct(
            **_shared_fields(row), passive_window_s=row["passive_window_s"], expected_source=row["expected_source"]
        )
    return result


def _shared_values(config: MonitoringConfig) -> tuple[Any, ...]:
    return (
        config.adapter_instance_id,
        config.method.value,
        int(config.enabled),
        config.interval_s,
        config.timeout_s,
        config.fail_threshold,
        config.recover_threshold,
    )


_SHARED_UPDATE = """adapter_instance_id = excluded.adapter_instance_id,
                   method = excluded.method,
                   enabled = excluded.enabled,
                   interval_s = excluded.interval_s,
                   timeout_s = excluded.timeout_s,
                   fail_threshold = excluded.fail_threshold,
                   recover_threshold = excluded.recover_threshold,
                   updated_at = excluded.updated_at"""


async def save_device_monitoring(db: Any, individual_address: str, config: DeviceMonitoringConfig, now: datetime) -> None:
    async with db.transaction():
        await db.execute(
            f"""INSERT INTO knx_device_monitoring (
                   individual_address, adapter_instance_id, method, enabled, interval_s, timeout_s,
                   fail_threshold, recover_threshold, stale_after_s, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (individual_address) DO UPDATE SET
                   stale_after_s = excluded.stale_after_s,
                   {_SHARED_UPDATE}""",
            (individual_address, *_shared_values(config), config.stale_after_s, now.isoformat()),
        )


async def save_ga_monitoring(db: Any, group_address: str, config: GroupAddressMonitoringConfig, now: datetime) -> None:
    async with db.transaction():
        await db.execute(
            f"""INSERT INTO knx_ga_monitoring (
                   group_address, adapter_instance_id, method, enabled, interval_s, timeout_s,
                   fail_threshold, recover_threshold, passive_window_s, expected_source, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (group_address) DO UPDATE SET
                   passive_window_s = excluded.passive_window_s,
                   expected_source = excluded.expected_source,
                   {_SHARED_UPDATE}""",
            (group_address, *_shared_values(config), config.passive_window_s, config.expected_source, now.isoformat()),
        )


async def delete_ga_monitoring(db: Any, group_address: str) -> None:
    """A group address without monitoring keeps no rows: the overview lists monitored addresses only."""
    async with db.transaction():
        await db.execute("DELETE FROM knx_ga_monitoring WHERE group_address = ?", (group_address,))
        await db.execute("DELETE FROM knx_ga_check_state WHERE group_address = ?", (group_address,))


def _state_from_row(row: Any) -> CheckState:
    return CheckState(
        state=ActiveState(row["state"]),
        alarm_active=bool(row["alarm_active"]),
        last_checked_at=parse_ts(row["last_checked_at"]),
        last_success_at=parse_ts(row["last_success_at"]),
        response_ms=row["response_ms"],
        consecutive_ok=int(row["consecutive_ok"]),
        consecutive_fail=int(row["consecutive_fail"]),
        last_method=MonitoringMethod(row["last_method"]) if row["last_method"] else None,
        last_error_code=row["last_error_code"],
        last_error_params=json.loads(row["last_error_params"] or "{}"),
        next_check_at=parse_ts(row["next_check_at"]),
    )


async def load_check_states(db: Any) -> dict[Target, CheckState]:
    result: dict[Target, CheckState] = {}
    for kind, (table, key) in _STATE_TABLES.items():
        for row in await db.fetchall(f"SELECT * FROM {table}"):
            result[(kind, row[key])] = _state_from_row(row)
    return result


async def save_check_states(db: Any, states: dict[Target, CheckState], now: datetime) -> None:
    if not states:
        return
    async with db.transaction():
        for kind, (table, key) in _STATE_TABLES.items():
            rows = [
                (
                    address,
                    state.state.value,
                    int(state.alarm_active),
                    _iso(state.last_checked_at),
                    _iso(state.last_success_at),
                    state.response_ms,
                    state.consecutive_ok,
                    state.consecutive_fail,
                    state.last_method.value if state.last_method else None,
                    state.last_error_code,
                    json.dumps(state.last_error_params, default=str),
                    _iso(state.next_check_at),
                    now.isoformat(),
                )
                for (target_kind, address), state in states.items()
                if target_kind == kind
            ]
            if not rows:
                continue
            await db.executemany(
                f"""INSERT INTO {table} (
                       {key}, state, alarm_active, last_checked_at, last_success_at, response_ms,
                       consecutive_ok, consecutive_fail, last_method, last_error_code, last_error_params, next_check_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT ({key}) DO UPDATE SET
                       state = excluded.state,
                       alarm_active = excluded.alarm_active,
                       last_checked_at = excluded.last_checked_at,
                       last_success_at = excluded.last_success_at,
                       response_ms = excluded.response_ms,
                       consecutive_ok = excluded.consecutive_ok,
                       consecutive_fail = excluded.consecutive_fail,
                       last_method = excluded.last_method,
                       last_error_code = excluded.last_error_code,
                       last_error_params = excluded.last_error_params,
                       next_check_at = excluded.next_check_at,
                       updated_at = excluded.updated_at""",
                rows,
            )


# ---------------------------------------------------------------------------
# Instance settings
# ---------------------------------------------------------------------------


async def load_instance_settings(db: Any) -> dict[str, InstanceSettings]:
    rows = await db.fetchall("SELECT adapter_instance_id, settings FROM knx_health_instance_settings")
    result: dict[str, InstanceSettings] = {}
    for row in rows:
        try:
            result[row["adapter_instance_id"]] = InstanceSettings.model_validate(json.loads(row["settings"] or "{}"))
        except (ValueError, TypeError):
            logger.warning("KNX diagnostics: invalid stored settings for instance %s — defaults used", row["adapter_instance_id"])
    return result


async def save_instance_settings(db: Any, instance_id: str, settings: InstanceSettings, now: datetime) -> None:
    async with db.transaction():
        await db.execute(
            """INSERT INTO knx_health_instance_settings (adapter_instance_id, settings, updated_at) VALUES (?, ?, ?)
               ON CONFLICT (adapter_instance_id) DO UPDATE SET settings = excluded.settings, updated_at = excluded.updated_at""",
            (instance_id, settings.model_dump_json(), now.isoformat()),
        )


# ---------------------------------------------------------------------------
# Bus statistics
# ---------------------------------------------------------------------------


def _talkers_json(table: dict[str, list[int]], *, pairs: bool) -> str:
    talkers = top_talkers(table, by_repeated=pairs, pairs=pairs)
    return json.dumps([talker.model_dump() for talker in talkers])


async def insert_buckets(db: Any, instance_id: str, buckets: list[Bucket]) -> None:
    if not buckets:
        return
    async with db.transaction():
        await db.executemany(
            """INSERT OR REPLACE INTO knx_bus_stats (
                   adapter_instance_id, bucket_start, frames_in, repeated_in, frames_out, diagnostic_out, confirmations,
                   confirmation_errors, confirmation_timeouts, send_errors, parse_errors, unsupported_frames,
                   secure_undecodable, connection_losses, top_sources, top_repeat_pairs, hop_counts, priorities)
               SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
               WHERE EXISTS (SELECT 1 FROM adapter_instances WHERE id = ?)""",
            [
                (
                    instance_id,
                    bucket.start.isoformat(),
                    *(int(bucket.counters.get(name, 0)) for name in _BUCKET_COLUMNS),
                    _talkers_json(bucket.sources, pairs=False),
                    _talkers_json(bucket.pairs, pairs=True),
                    json.dumps(dict(bucket.hop_counts)),
                    json.dumps(dict(bucket.priorities)),
                    instance_id,
                )
                for bucket in buckets
            ],
        )


_BUCKET_COLUMNS = (
    "frames_in",
    "repeated_in",
    "frames_out",
    "diagnostic_out",
    "confirmations",
    "confirmation_errors",
    "confirmation_timeouts",
    "send_errors",
    "parse_errors",
    "unsupported_frames",
    "secure_undecodable",
    "connection_losses",
)


async def bus_history(db: Any, instance_id: str, since: datetime) -> list[BusBucketOut]:
    rows = await db.fetchall(
        f"""SELECT bucket_start, {", ".join(_BUCKET_COLUMNS)} FROM knx_bus_stats
            WHERE adapter_instance_id = ? AND bucket_start >= ? ORDER BY bucket_start""",
        (instance_id, since.isoformat()),
    )
    return [
        BusBucketOut(
            bucket_start=row["bucket_start"],
            logical_in=int(row["frames_in"]) - int(row["repeated_in"]),
            **{name: int(row[name]) for name in _BUCKET_COLUMNS},
        )
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Diagnostic events
# ---------------------------------------------------------------------------


async def insert_event(db: Any, event: DiagnosticEventOut) -> int:
    async with db.transaction():
        cursor = await db.execute(
            """INSERT INTO knx_diagnostic_events (ts, adapter_instance_id, kind, severity, individual_address, group_address, code, params)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event.ts,
                event.adapter_instance_id,
                event.kind,
                event.severity,
                event.individual_address,
                event.group_address,
                event.code,
                json.dumps(event.params, default=str),
            ),
        )
        return int(cursor.lastrowid or 0)


async def list_events(
    db: Any,
    *,
    adapter_instance_id: str | None = None,
    individual_addresses: set[str] | None = None,
    include_instance_events: bool = True,
    include_bus_events: bool = True,
    group_address: str | None = None,
    kind: str | None = None,
    limit: int = 200,
) -> list[DiagnosticEventOut]:
    where: list[str] = []
    params: list[Any] = []
    if adapter_instance_id:
        where.append("adapter_instance_id = ?")
        params.append(adapter_instance_id)
    if individual_addresses is not None:
        placeholders = ",".join("?" for _ in individual_addresses)
        clause = f"individual_address IN ({placeholders})" if individual_addresses else "0"
        if include_instance_events:
            # Instance events (connection, bus) name neither a device nor a group address.
            clause = f"({clause} OR (individual_address IS NULL AND group_address IS NULL))"
        where.append(clause)
        params.extend(sorted(individual_addresses))
    if not include_bus_events:
        # Bus threshold events name a hotspot source but carry bus-wide figures and a foreign destination.
        where.append("kind NOT LIKE 'bus\\_%' ESCAPE '\\'")
    if group_address:
        where.append("group_address = ?")
        params.append(group_address)
    if kind:
        where.append("kind = ?")
        params.append(kind)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    rows = await db.fetchall(
        f"SELECT * FROM knx_diagnostic_events {where_sql} ORDER BY id DESC LIMIT ?",
        (*params, limit),
    )
    return [
        DiagnosticEventOut(
            id=row["id"],
            ts=row["ts"],
            adapter_instance_id=row["adapter_instance_id"],
            kind=row["kind"],
            severity=row["severity"],
            individual_address=row["individual_address"],
            group_address=row["group_address"],
            code=row["code"],
            params=json.loads(row["params"] or "{}"),
        )
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------


async def prune(db: Any, now: datetime) -> None:
    """Apply the retention of bus statistics and diagnostic events."""
    async with db.transaction():
        await db.execute(
            "DELETE FROM knx_bus_stats WHERE bucket_start < ?",
            ((now - timedelta(days=BUS_STATS_RETENTION_DAYS)).isoformat(),),
        )
        await db.execute(
            "DELETE FROM knx_diagnostic_events WHERE ts < ?",
            ((now - timedelta(days=EVENT_RETENTION_DAYS)).isoformat(),),
        )
        await db.execute(
            "DELETE FROM knx_diagnostic_events WHERE id <= (SELECT id FROM knx_diagnostic_events ORDER BY id DESC LIMIT 1 OFFSET ?)",
            (EVENT_MAX_ROWS,),
        )

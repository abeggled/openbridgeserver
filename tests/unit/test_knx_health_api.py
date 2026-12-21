"""KNX health API: authorization of non-admin principals and edge cases (#1474)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from obs.api.auth import Principal
from obs.api.v1 import knx_health as api
from obs.db.database import Database
from obs.knx_health import store
from obs.knx_health.models import DiagnosticEventOut
from obs.knx_health.observer import FrameInfo
from obs.knx_health.service import KnxHealthService

INSTANCE = "11111111-1111-1111-1111-111111111111"
T0 = datetime(2026, 12, 20, 12, 0, 30, tzinfo=UTC)
USER = Principal(subject="viewer", type="user", is_admin=False)
ADMIN = Principal(subject="admin", type="user", is_admin=True)


def _frame(source: str) -> FrameInfo:
    return FrameInfo(source, "1/2/3", None, False, "GroupValueWrite", False, 6, "low", False)


@pytest.fixture
async def env(monkeypatch):
    db = Database(":memory:")
    await db.connect()
    now = T0.isoformat()
    await db.execute(
        "INSERT INTO adapter_instances (id, adapter_type, name, config, enabled, created_at, updated_at) VALUES (?, 'KNX', 'A', '{}', 1, ?, ?)",
        (INSTANCE, now, now),
    )
    for device_id, pa in (("dev-1", "1.1.1"), ("dev-2", "1.1.2")):
        await db.execute(
            """INSERT INTO knx_devices (id, individual_address, name, description, product_name, product_refid, hardware2program_refid, imported_at)
               VALUES (?, ?, ?, '', '', '', '', ?)""",
            (device_id, pa, f"Device {pa}", now),
        )
    await db.commit()
    clock = SimpleNamespace(value=T0)
    service = KnxHealthService(db, now=lambda: clock.value)
    await service.load()
    adapter = SimpleNamespace(_instance_id=uuid.UUID(INSTANCE), _instance_name="A", _bus_connected=lambda: True)
    diag = service.attach(adapter, SimpleNamespace(cemi_handler=None), "tunneling")
    for pa in ("1.1.1", "1.1.2", "1.1.9"):
        diag.on_frame_in(_frame(pa))

    async def scope(db_, principal):
        return {"dev-1"}, {"1/2/3"}

    monkeypatch.setattr(api, "try_get_knx_health", lambda: service)
    monkeypatch.setattr(api, "_authorized_knx_device_scope", scope)
    yield SimpleNamespace(db=db, service=service, diag=diag, clock=clock)
    await db.disconnect()


async def test_non_admin_sees_only_authorized_devices(env):
    page = await api.list_device_health(_user=USER, db=env.db)
    assert [item.individual_address for item in page.items] == ["1.1.1"]
    assert page.unknown_sources == 0
    admin_page = await api.list_device_health(_user=ADMIN, db=env.db)
    assert [item.individual_address for item in admin_page.items] == ["1.1.1", "1.1.2"]
    assert admin_page.unknown_sources == 1


async def test_non_admin_device_detail(env):
    assert (await api.get_device_health("1.1.1", _user=USER, db=env.db)).known is True
    for pa in ("1.1.2", "1.1.9"):
        with pytest.raises(HTTPException) as exc:
            await api.get_device_health(pa, _user=USER, db=env.db)
        assert exc.value.status_code == 404


async def test_non_admin_events_are_limited_to_authorized_devices(env):
    for pa in ("1.1.1", "1.1.2", None):
        await store.insert_event(
            env.db,
            DiagnosticEventOut(id=0, ts=T0.isoformat(), kind="k", severity="info", individual_address=pa, code="k"),
        )
    events = await api.list_diagnostic_events(instance_id=None, pa=None, group_address=None, kind=None, limit=50, _user=USER, db=env.db)
    assert [event.individual_address for event in events] == ["1.1.1"]
    filtered = await api.list_diagnostic_events(instance_id=None, pa="1.1.2", group_address=None, kind=None, limit=50, _user=USER, db=env.db)
    assert filtered == []
    everything = await api.list_diagnostic_events(instance_id=None, pa=None, group_address=None, kind=None, limit=50, _user=ADMIN, db=env.db)
    assert len(everything) == 3


async def test_bus_events_stay_admin_only(env):
    """A bus threshold event names a hotspot source, but carries bus-wide figures and a foreign destination."""
    for kind in ("bus_repeat_ratio_high", "address_conflict"):
        await store.insert_event(
            env.db,
            DiagnosticEventOut(
                id=0,
                ts=T0.isoformat(),
                kind=kind,
                severity="warning",
                individual_address="1.1.1",
                code=kind,
                params={"destination": "1.1.9"},
            ),
        )
    events = await api.list_diagnostic_events(instance_id=None, pa=None, group_address=None, kind=None, limit=50, _user=USER, db=env.db)
    assert [event.kind for event in events] == ["address_conflict"]
    detail = await api.get_device_health("1.1.1", _user=USER, db=env.db)
    assert [event.kind for event in detail.events] == ["address_conflict"]
    admin_events = await api.list_diagnostic_events(instance_id=None, pa=None, group_address=None, kind=None, limit=50, _user=ADMIN, db=env.db)
    assert [event.kind for event in admin_events] == ["address_conflict", "bus_repeat_ratio_high"]
    admin_detail = await api.get_device_health("1.1.1", _user=ADMIN, db=env.db)
    assert [event.kind for event in admin_detail.events] == ["address_conflict", "bus_repeat_ratio_high"]


async def test_without_imported_devices_schema(env, monkeypatch):
    async def not_ready(db_):
        return False

    monkeypatch.setattr(api, "_knx_device_schema_ready", not_ready)
    page = await api.list_device_health(_user=ADMIN, db=env.db)
    assert page.items == [] and page.unknown_sources == 3
    unknown = await api.list_unknown_sources(_user="admin", db=env.db)
    assert {entry.individual_address for entry in unknown} == {"1.1.1", "1.1.2", "1.1.9"}


async def test_history_merges_memory_and_store_without_duplicates(env):
    env.clock.value = T0 + timedelta(minutes=1)
    env.diag.aggregator.roll(env.clock.value)
    await env.service.flush()  # the first minute is persisted and still in memory
    env.diag.on_frame_in(_frame("1.1.1"))
    env.clock.value = T0 + timedelta(minutes=2)
    env.diag.aggregator.roll(env.clock.value)  # the second minute is closed but not persisted yet
    history = await api.get_bus_history(INSTANCE, minutes=60, _user="admin", db=env.db)
    starts = [bucket.bucket_start for bucket in history.buckets]
    assert starts == sorted(set(starts)) and len(starts) == 3
    assert history.buckets[0].frames_in == 3
    # A short window drops the older in-memory buckets.
    short = await api.get_bus_history(INSTANCE, minutes=1, _user="admin", db=env.db)
    assert [bucket.bucket_start for bucket in short.buckets] == [starts[-1]]


def test_normalize_pa():
    assert api.normalize_pa(" 01.02.003 ") == "1.2.3"

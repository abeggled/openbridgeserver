"""Concrete event source in the Monitor: persisted, live and exported (#1472)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from obs.api.v1.ringbuffer import _CSV_EXPORT_HEADERS, RingBufferEntryOut, RingBufferMultiEntryOut, _entry_to_csv_row
from obs.api.v1.websocket import WebSocketManager
from obs.core.event_bus import ORIGIN_KNX_INDIVIDUAL_ADDRESS, ORIGIN_LOCAL, DataValueEvent, EventOrigin
from obs.ringbuffer.ringbuffer import RingBuffer, describe_event_source, entry_source, resolve_event_source

KNX_PA = EventOrigin(kind=ORIGIN_KNX_INDIVIDUAL_ADDRESS, address="1.1.42")


class _DbStub:
    """knx_devices catalog with one named device; everything else is empty."""

    def __init__(self, devices: dict[str, str] | None = None) -> None:
        self.devices = {"1.1.42": "Taster Küche"} if devices is None else devices
        self.device_lookups: list[tuple] = []

    async def fetchone(self, query, params):
        assert "FROM knx_devices" in query
        self.device_lookups.append(params)
        name = self.devices.get(params[0])
        return {"name": name} if name else None

    async def fetchall(self, _query, _params):
        return []


def _use_db(monkeypatch, db) -> None:
    monkeypatch.setattr("obs.db.database.get_db", lambda: db)


def _no_db(monkeypatch) -> None:
    def _raise():
        raise RuntimeError("Database not initialized")

    monkeypatch.setattr("obs.db.database.get_db", _raise)


# ---------------------------------------------------------------------------
# describe_event_source
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_event_without_origin_falls_back_to_adapter(monkeypatch):
    _no_db(monkeypatch)
    assert await describe_event_source("API") == {"adapter": "API"}


@pytest.mark.asyncio
async def test_knx_origin_resolves_device_name_and_keeps_address(monkeypatch):
    _use_db(monkeypatch, _DbStub())

    assert await describe_event_source("KNX", KNX_PA) == {
        "adapter": "KNX",
        "kind": ORIGIN_KNX_INDIVIDUAL_ADDRESS,
        "address": "1.1.42",
        "label": "Taster Küche",
    }


@pytest.mark.asyncio
async def test_knx_origin_of_unknown_device_has_no_label(monkeypatch):
    db = _DbStub()
    _use_db(monkeypatch, db)

    source = await describe_event_source("KNX", EventOrigin(kind=ORIGIN_KNX_INDIVIDUAL_ADDRESS, address="2.2.2"))

    assert source == {"adapter": "KNX", "kind": ORIGIN_KNX_INDIVIDUAL_ADDRESS, "address": "2.2.2"}
    assert db.device_lookups == [("2.2.2",)]


@pytest.mark.asyncio
async def test_preset_label_is_not_looked_up(monkeypatch):
    db = _DbStub()
    _use_db(monkeypatch, db)

    source = await describe_event_source("KNX", EventOrigin(kind=ORIGIN_KNX_INDIVIDUAL_ADDRESS, address="1.1.42", label="Given"))

    assert source["label"] == "Given"
    assert db.device_lookups == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        (EventOrigin(kind=ORIGIN_LOCAL), {"adapter": "KNX", "kind": ORIGIN_LOCAL}),
        (EventOrigin(kind=ORIGIN_KNX_INDIVIDUAL_ADDRESS), {"adapter": "KNX", "kind": ORIGIN_KNX_INDIVIDUAL_ADDRESS}),
        (EventOrigin(kind="other_id", address="x-1"), {"adapter": "KNX", "kind": "other_id", "address": "x-1"}),
    ],
)
async def test_origins_without_catalog_are_not_looked_up(monkeypatch, origin, expected):
    db = _DbStub()
    _use_db(monkeypatch, db)

    assert await describe_event_source("KNX", origin) == expected
    assert db.device_lookups == []


@pytest.mark.asyncio
async def test_label_lookup_without_database_keeps_address(monkeypatch):
    _no_db(monkeypatch)

    source = await describe_event_source("KNX", KNX_PA)

    assert source == {"adapter": "KNX", "kind": ORIGIN_KNX_INDIVIDUAL_ADDRESS, "address": "1.1.42"}


@pytest.mark.asyncio
async def test_failing_label_lookup_is_logged_and_keeps_address(monkeypatch, caplog):
    class _BrokenDb:
        async def fetchone(self, _query, _params):
            raise ValueError("boom")

    _use_db(monkeypatch, _BrokenDb())

    with caplog.at_level(logging.ERROR, logger="obs.ringbuffer.ringbuffer"):
        source = await describe_event_source("KNX", KNX_PA)

    assert source == {"adapter": "KNX", "kind": ORIGIN_KNX_INDIVIDUAL_ADDRESS, "address": "1.1.42"}
    assert "origin label" in caplog.text


# ---------------------------------------------------------------------------
# entry_source — reading stored entries, old ones included
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        (None, {"adapter": "KNX"}),
        ({}, {"adapter": "KNX"}),
        ({"source": "KNX"}, {"adapter": "KNX"}),
        ({"source": {"adapter": "KNX"}}, {"adapter": "KNX"}),
        (
            {"source": {"adapter": "stale", "kind": "local", "address": "", "label": 7, "extra": "x"}},
            {"adapter": "KNX", "kind": "local"},
        ),
        (
            {"source": {"adapter": "KNX", "kind": "knx_individual_address", "address": "1.1.42", "label": "Taster"}},
            {"adapter": "KNX", "kind": "knx_individual_address", "address": "1.1.42", "label": "Taster"},
        ),
    ],
)
def test_entry_source(metadata, expected):
    assert entry_source("KNX", metadata) == expected


def _entry_out(metadata: dict) -> RingBufferEntryOut:
    return RingBufferEntryOut(
        id=1,
        ts="2026-12-21T10:00:00.000Z",
        datapoint_id="dp-1",
        name="Licht",
        topic="dp/dp-1/value",
        old_value=False,
        new_value=True,
        source_adapter="KNX",
        quality="good",
        metadata_version=1,
        metadata=metadata,
    )


def test_query_entry_exposes_source_and_survives_multi_entry_copy():
    stored = {"source": {"adapter": "KNX", "kind": "knx_individual_address", "address": "1.1.42", "label": "Taster"}}
    entry = _entry_out(stored)

    assert entry.model_dump()["source"] == stored["source"]
    multi = RingBufferMultiEntryOut(**entry.model_dump(), matched_set_ids=["set-1"])
    assert multi.source == stored["source"]


def test_old_query_entry_falls_back_to_adapter():
    assert _entry_out({}).model_dump()["source"] == {"adapter": "KNX"}


def test_csv_row_carries_source_columns():
    assert ("source_kind", "source_address", "source_label") == _CSV_EXPORT_HEADERS[8:11]
    row = _entry_to_csv_row(_entry_out({"source": {"adapter": "KNX", "kind": "knx_individual_address", "address": "1.1.42", "label": "Taster"}}))
    assert (row["source_kind"], row["source_address"], row["source_label"]) == ("knx_individual_address", "1.1.42", "Taster")

    old = _entry_to_csv_row(_entry_out({}))
    assert (old["source_adapter"], old["source_kind"], old["source_address"], old["source_label"]) == ("KNX", "", "", "")


# ---------------------------------------------------------------------------
# Persisted entry and live push carry the same structure
# ---------------------------------------------------------------------------


class _Registry:
    def get(self, _dp_id):
        return SimpleNamespace(name="Licht", unit=None, data_type="BOOLEAN", tags=[], mqtt_topic="dp/licht/value")

    def get_value(self, _dp_id):
        return SimpleNamespace(old_value=False)


class _FakeWebSocket:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def accept(self, subprotocol: str | None = None) -> None:
        pass

    async def send_json(self, msg: dict) -> None:
        self.messages.append(msg)


async def _persist_and_push(monkeypatch, event: DataValueEvent, *, ringbuffer_metadata: bool):
    _use_db(monkeypatch, _DbStub())
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry())
    rb = RingBuffer(storage="memory", max_entries=10)
    await rb.start()
    try:
        await rb.handle_value_event(event)
        stored = await rb.query(limit=1)
    finally:
        await rb.stop()
    ws = _FakeWebSocket()
    manager = WebSocketManager()
    await manager.connect(ws, ringbuffer_metadata=ringbuffer_metadata)
    monkeypatch.setattr("obs.ringbuffer.ringbuffer.is_ringbuffer_enabled", lambda: True)
    await manager.handle_value_event(event)
    live = next(m["entry"] for m in ws.messages if m.get("action") == "ringbuffer_entry")
    return stored[0], live


def _event(origin: EventOrigin | None) -> DataValueEvent:
    return DataValueEvent(
        datapoint_id=uuid4(),
        value=True,
        quality="good",
        source_adapter="KNX",
        ts=datetime(2026, 12, 21, 10, 0, tzinfo=UTC),
        origin=origin,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        (KNX_PA, {"adapter": "KNX", "kind": "knx_individual_address", "address": "1.1.42", "label": "Taster Küche"}),
        (EventOrigin(kind=ORIGIN_LOCAL), {"adapter": "KNX", "kind": "local"}),
        (None, {"adapter": "KNX"}),
    ],
)
async def test_persisted_and_live_entries_carry_the_same_source(monkeypatch, origin, expected):
    stored, live = await _persist_and_push(monkeypatch, _event(origin), ringbuffer_metadata=True)

    assert stored.metadata["source"] == expected
    assert _entry_out(stored.metadata).model_dump()["source"] == expected
    assert live["source"] == expected
    assert live["metadata"]["source"] == expected


@pytest.mark.asyncio
async def test_live_entry_for_anonymous_connection_names_no_source(monkeypatch):
    """A public Visu page must not leak hosts, topics or device names."""
    _stored, live = await _persist_and_push(monkeypatch, _event(KNX_PA), ringbuffer_metadata=False)

    assert "metadata" not in live
    assert "source" not in live
    assert live["source_adapter"] == "KNX"


# ---------------------------------------------------------------------------
# One resolution per event, shared by persistence and live push (PR #1589 review)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_source_is_resolved_once_per_event(monkeypatch):
    db = _DbStub()
    _use_db(monkeypatch, db)
    event = _event(KNX_PA)

    first = await resolve_event_source(event)
    second = await resolve_event_source(event)

    assert first == second == {"adapter": "KNX", "kind": "knx_individual_address", "address": "1.1.42", "label": "Taster Küche"}
    assert db.device_lookups == [("1.1.42",)]
    # Every consumer gets its own copy of the shared snapshot.
    first["label"] = "changed"
    assert (await resolve_event_source(event))["label"] == "Taster Küche"


@pytest.mark.asyncio
async def test_event_without_name_lookup_does_not_overtake(monkeypatch):
    """Only KNX senders need a name lookup; the next event of the object must wait for it."""
    import asyncio

    from obs.core.event_bus import EventBus

    class SlowLookupDb(_DbStub):
        async def fetchone(self, query, params):
            await asyncio.sleep(0.02)
            return await super().fetchone(query, params)

    _use_db(monkeypatch, SlowLookupDb())
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry())
    monkeypatch.setattr("obs.ringbuffer.ringbuffer.is_ringbuffer_enabled", lambda: True)
    first, second = _event(KNX_PA), _event(EventOrigin(kind=ORIGIN_LOCAL))
    second.datapoint_id = first.datapoint_id
    first.value, second.value = "A", "B"
    ws = _FakeWebSocket()
    manager = WebSocketManager()
    await manager.connect(ws, ringbuffer_metadata=True)
    rb = RingBuffer(storage="memory", max_entries=10)
    await rb.start()
    bus = EventBus()
    bus.subscribe(DataValueEvent, rb.handle_value_event)
    bus.subscribe(DataValueEvent, manager.handle_value_event)
    try:
        await asyncio.gather(bus.publish(first), bus.publish(second))
        stored = await rb.query(limit=2)
    finally:
        await rb.stop()

    assert [(e.old_value, e.new_value) for e in stored] == [("A", "B"), (None, "A")]
    assert [m["entry"]["new_value"] for m in ws.messages if m.get("action") == "ringbuffer_entry"] == ["A", "B"]


@pytest.mark.asyncio
async def test_live_and_history_keep_same_name_during_ets_update(monkeypatch):
    """Reviewer's reproducer: the ETS name changes while the live push is delayed."""
    import asyncio

    from obs.core.event_bus import EventBus
    from obs.db.database import Database

    entered, release = asyncio.Event(), asyncio.Event()

    class DelayedSocket(_FakeWebSocket):
        async def send_json(self, msg):
            if msg.get("id"):
                entered.set()
                await release.wait()
            await super().send_json(msg)

    db = Database(":memory:")
    await db.connect()
    _use_db(monkeypatch, db)
    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry())
    monkeypatch.setattr("obs.ringbuffer.ringbuffer.is_ringbuffer_enabled", lambda: True)
    await db.execute_and_commit(
        "INSERT INTO knx_devices (id, individual_address, name, imported_at) VALUES (?, ?, ?, ?)",
        ("device", "1.1.42", "Taster Küche", "2026-12-21T10:00:00Z"),
    )
    event = _event(KNX_PA)
    manager = WebSocketManager()
    ws = DelayedSocket()
    conn = await manager.connect(ws, ringbuffer_metadata=True)
    await manager.subscribe(conn, [str(event.datapoint_id)])
    rb = RingBuffer(storage="memory", max_entries=10)
    await rb.start()
    bus = EventBus()
    bus.subscribe(DataValueEvent, rb.handle_value_event)
    bus.subscribe(DataValueEvent, manager.handle_value_event)
    task = asyncio.create_task(bus.publish(event))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        async with asyncio.timeout(1):
            while not (stored := await rb.query(limit=1)):
                await asyncio.sleep(0.01)
        assert stored[0].metadata["source"]["label"] == "Taster Küche"
        await db.execute_and_commit("UPDATE knx_devices SET name = ? WHERE individual_address = ?", ("Taster Eingang", "1.1.42"))
        release.set()
        await asyncio.wait_for(task, 1)
        live = next(m["entry"]["source"] for m in ws.messages if m.get("action") == "ringbuffer_entry")
        assert live == stored[0].metadata["source"]
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await rb.stop()
        await db.disconnect()

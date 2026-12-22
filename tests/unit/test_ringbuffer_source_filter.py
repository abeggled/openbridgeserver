"""Monitor filter by concrete event source (#1472).

The ``sources`` criterion matches ``metadata.source.address`` exactly and
case-insensitively (Unicode, as the live filter), and brings a KNX individual
address into its stored form only for KNX sources, on every read path: the legacy single-file query, the
segmented store (inline with a time window, capped without one) and the
Python post-filter of legacy segments.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from obs.api.v1 import ringbuffer as rb_api
from obs.ringbuffer.ringbuffer import RingBuffer, normalize_source_address_filters, source_address_of, source_match_key
from obs.ringbuffer.store.interface import StoreEvent, StoreQuery
from obs.ringbuffer.store.sqlite_backend import SqliteSegmentStore

# Entry recorded per source: (datapoint, adapter, metadata.source)
_SOURCES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("dp-knx", "KNX", {"adapter": "KNX", "kind": "knx_individual_address", "address": "1.1.42", "label": "Taster Küche"}),
    ("dp-ha", "HOMEASSISTANT", {"adapter": "HOMEASSISTANT", "kind": "ha_entity", "address": "Sensor.Temp"}),
    ("dp-local", "KNX", {"adapter": "KNX", "kind": "local"}),
    ("dp-old", "KNX", None),
]


def _ts(i: int) -> str:
    return f"2026-01-01T00:00:{i:02d}.000Z"


def _metadata(source: dict[str, Any] | None) -> dict[str, Any]:
    return {} if source is None else {"source": source}


async def _fill(rb: RingBuffer) -> None:
    for i, (dp, adapter, source) in enumerate(_SOURCES):
        await rb.record(
            ts=_ts(i),
            datapoint_id=dp,
            topic=f"dp/{dp}/value",
            old_value=None,
            new_value=i,
            source_adapter=adapter,
            quality="good",
            metadata_version=1,
            metadata=_metadata(source),
        )


def test_filter_values_become_match_keys():
    assert normalize_source_address_filters(["01.01.042", " Sensor.Temp ", "sensor.temp", "", "  ", "1.1.42", " 1.1.42", "Haus/KÜCHE"]) == [
        "raw:01.01.042",
        "pa:1.1.42",
        # Surrounding spaces stay in the raw key: an MQTT topic may carry them.
        "raw: sensor.temp ",
        "raw:sensor.temp",
        "raw:1.1.42",
        # Only the PA reading ignores them.
        "raw: 1.1.42",
        "raw:haus/küche",
    ]
    assert normalize_source_address_filters(None) == []


@pytest.mark.parametrize(
    ("kind", "address", "expected"),
    [
        ("knx_individual_address", "1.1.42", "pa:1.1.42"),
        ("mqtt_topic", "Haus/KÜCHE", "raw:haus/küche"),
        (None, "Sensor.Temp", "raw:sensor.temp"),
        ("mqtt_topic", "", None),
        ("mqtt_topic", None, None),
    ],
)
def test_source_match_key(kind, address, expected):
    assert source_match_key(kind, address) == expected


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"source": {"address": "Sensor.Temp"}}, "raw:sensor.temp"),
        ({"source": {"kind": "knx_individual_address", "address": "1.1.42"}}, "pa:1.1.42"),
        ({"source": {"kind": "local"}}, None),
        ({"source": {"address": 7}}, None),
        ({"source": "KNX"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_source_address_of(metadata, expected):
    assert source_address_of(metadata) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("segmented", [False, True], ids=["legacy", "segmented"])
@pytest.mark.parametrize("windowed", [False, True], ids=["capped", "windowed"])
async def test_query_matches_the_source_address_on_every_store(tmp_path: Path, segmented: bool, windowed: bool):
    rb = RingBuffer(storage="file", disk_path=str(tmp_path / "rb.db"), segmented=segmented)
    await rb.start()
    try:
        await _fill(rb)
        window = {"from_ts": "2025-12-31T00:00:00.000Z"} if windowed else {}

        rows = await rb.query_v2(metadata_source_addresses_any_of=["01.01.042", "SENSOR.TEMP"], **window)
        assert sorted(row.datapoint_id for row in rows) == ["dp-ha", "dp-knx"]

        # Combines with the other metadata criteria (AND across criteria).
        rows = await rb.query_v2(metadata_source_addresses_any_of=["1.1.42"], adapter_any_of=["HOMEASSISTANT"], **window)
        assert rows == []

        # A local origin and an entry from before #1472 have no address to match.
        assert await rb.query_v2(metadata_source_addresses_any_of=["1.1.99"], **window) == []
    finally:
        await rb.stop()


@pytest.mark.asyncio
async def test_capped_segment_sql_reads_the_address_from_the_candidate_row(tmp_path: Path):
    store = SqliteSegmentStore(tmp_path / "root")
    await store.open()
    try:
        query = StoreQuery(limit=10, candidate_cap=5, metadata_source_addresses_any_of=["1.1.42"])
        sql, params = store._build_segment_sql(query)
        assert "json_extract(capped.metadata, '$.source.address')" in sql
        assert "obs_source_key(" in sql
        assert 5 in params
    finally:
        await store.close()


@pytest.mark.parametrize(
    ("metadata", "matches"),
    [
        ({"source": {"kind": "knx_individual_address", "address": "1.1.42"}}, True),
        ({"source": {"kind": "mqtt_topic", "address": "1.1.42"}}, False),
        ({"source": {"kind": "mqtt_topic", "address": "01.01.042"}}, True),
        ({"source": {"kind": "knx_individual_address", "address": "1.1.43"}}, False),
        ({}, False),
    ],
)
def test_legacy_segment_post_filter_matches_the_source_address(tmp_path: Path, metadata, matches):
    store = SqliteSegmentStore(tmp_path / "root")
    query = StoreQuery(metadata_source_addresses_any_of=normalize_source_address_filters(["01.01.042"]))

    assert store._has_metadata_filter(query)
    assert store._legacy_metadata_matches({"metadata": metadata}, query) is matches


@pytest.mark.asyncio
async def test_legacy_segment_store_query_filters_by_source(tmp_path: Path):
    store = SqliteSegmentStore(tmp_path / "root")
    await store.open()
    try:
        await store.append(
            [
                StoreEvent(
                    ts=_ts(i),
                    datapoint_id=dp,
                    topic=f"dp/{dp}/value",
                    old_value=None,
                    new_value=i,
                    source_adapter=adapter,
                    quality="good",
                    metadata=_metadata(source),
                )
                for i, (dp, adapter, source) in enumerate(_SOURCES)
            ]
        )
        rows = await store.query(StoreQuery(limit=10, metadata_source_addresses_any_of=normalize_source_address_filters(["SENSOR.TEMP"])))
        assert [row["datapoint_id"] for row in rows] == ["dp-ha"]
    finally:
        await store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("segmented", [False, True], ids=["legacy", "segmented"])
@pytest.mark.parametrize("windowed", [False, True], ids=["capped", "windowed"])
@pytest.mark.parametrize(
    ("kind", "address", "typed", "found"),
    [
        # SQLite's lower() leaves Ü alone; the filter folds it like Python and JS.
        ("mqtt_topic", "Haus/KÜCHE/Temperatur", "Haus/KÜCHE/Temperatur", True),
        ("mqtt_topic", "Haus/KÜCHE/Temperatur", "haus/küche/temperatur", True),
        # Leading zeros stay for a topic; only a KNX source gets the PA form.
        ("mqtt_topic", "01.01.042", "01.01.042", True),
        ("mqtt_topic", "1.1.42", "01.01.042", False),
        ("knx_individual_address", "1.1.42", "01.01.042", True),
        # A topic with a trailing space is a topic of its own.
        ("mqtt_topic", "site/a ", "site/a ", True),
        ("mqtt_topic", "site/a", "site/a ", False),
        ("mqtt_topic", "site/a ", "site/a", False),
        # A numeric topic too long for a PA stays findable as typed.
        ("mqtt_topic", "9" * 4301 + ".1.2", "9" * 4301 + ".1.2", True),
    ],
)
async def test_query_matches_the_displayed_address(tmp_path: Path, segmented, windowed, kind, address, typed, found):
    rb = RingBuffer(storage="file", disk_path=str(tmp_path / "rb.db"), segmented=segmented)
    await rb.start()
    try:
        await rb.record(
            ts=_ts(0),
            datapoint_id="dp-src",
            topic="dp/dp-src/value",
            old_value=None,
            new_value=21,
            source_adapter="MQTT",
            quality="good",
            metadata_version=1,
            metadata={"source": {"adapter": "MQTT", "kind": kind, "address": address}},
        )
        window = {"from_ts": "2025-12-31T00:00:00.000Z"} if windowed else {}
        rows = await rb.query_v2(metadata_source_addresses_any_of=[typed], **window)
        assert [row.datapoint_id for row in rows] == (["dp-src"] if found else [])
    finally:
        await rb.stop()


# ---------------------------------------------------------------------------
# API: v2 query and filterset criterion
# ---------------------------------------------------------------------------


class _Registry:
    def all(self):
        return [SimpleNamespace(id=dp, name=dp, data_type="INTEGER") for dp, _adapter, _source in _SOURCES]


@pytest.mark.asyncio
async def test_v2_query_passes_source_addresses_to_the_ringbuffer(monkeypatch):
    seen: dict[str, Any] = {}

    class _Rb:
        async def query_v2(self, **kwargs):
            seen.update(kwargs)
            return []

    monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry())
    monkeypatch.setattr(rb_api, "get_ringbuffer", lambda: _Rb())
    body = rb_api.RingBufferQueryV2(
        filters=rb_api.RingBufferFiltersV2(metadata=rb_api.RingBufferMetadataFilterV2(source_addresses_any_of=[" 1.1.42 ", " "]))
    )

    assert await rb_api._query_v2_entries(body) == []
    # Kept as typed (an MQTT topic may carry spaces); blank values are dropped.
    assert seen["metadata_source_addresses_any_of"] == [" 1.1.42 "]
    assert seen["metadata_tags_any_of"] is None


def test_filterset_sources_alone_are_a_criterion():
    assert rb_api._is_empty_criteria(rb_api.FilterCriteria(sources=["1.1.42"])) is False
    assert rb_api._is_empty_criteria(rb_api.FilterCriteria()) is True


def test_blank_filterset_sources_are_dropped():
    assert rb_api._is_empty_criteria(rb_api.FilterCriteria(sources=["", " "])) is True
    # A topic is kept as typed, including its trailing space.
    assert rb_api.FilterCriteria(sources=[" ", "site/a "]).sources == ["site/a "]


@pytest.mark.parametrize(
    ("criteria", "expected_metadata"),
    [
        ({"sources": ["1.1.42"]}, {"source_addresses_any_of": ["1.1.42"]}),
        ({"sources": ["1.1.42"], "tags": ["licht"]}, {"source_addresses_any_of": ["1.1.42"], "tags_any_of": ["licht"]}),
        ({"tags": ["licht"]}, {"tags_any_of": ["licht"]}),
        ({"adapters": ["KNX"]}, None),
    ],
)
def test_filterset_sources_become_a_metadata_filter(criteria, expected_metadata):
    query = rb_api._filter_to_query_v2(rb_api.FilterCriteria(**criteria), None)

    metadata = query.filters.metadata.model_dump(exclude_defaults=True) if query.filters.metadata else None
    assert metadata == expected_metadata


@pytest.mark.asyncio
async def test_filterset_multi_query_matches_entries_by_source(tmp_path: Path, monkeypatch):
    rb = RingBuffer(storage="file", disk_path=str(tmp_path / "rb.db"))
    await rb.start()
    try:
        await _fill(rb)
        monkeypatch.setattr("obs.core.registry.get_registry", lambda: _Registry())
        monkeypatch.setattr(rb_api, "get_ringbuffer", lambda: rb)

        query = await rb_api._build_query_from_filter_criteria(rb_api.FilterCriteria(sources=["1.1.42"]), time_filter=None, db=None)
        rows = await rb_api._query_v2_entries(query)
    finally:
        await rb.stop()

    assert [(row.datapoint_id, row.source["label"]) for row in rows] == [("dp-knx", "Taster Küche")]


@pytest.mark.asyncio
async def test_recorded_sources_are_found_as_shown():
    """Review of #1589: adapters → EventBus → ring buffer → v2 query, per source filter.

    An MQTT topic with a comma, a trailing space or 4301 digits, and a 1-Wire
    sensor offered under an OWFS alias, are each found by their own address.
    """
    import asyncio
    from unittest.mock import Mock, patch

    from obs.adapters.mqtt.adapter import MqttAdapter, MqttAdapterConfig
    from obs.core.event_bus import DataValueEvent, EventBus
    from tests.adapters.conftest import make_binding
    from tests.adapters.test_onewire import _connected_adapter

    bus, rb = EventBus(), RingBuffer(storage="memory")
    await rb.start()
    bus.subscribe(DataValueEvent, rb.handle_value_event)
    mqtt = MqttAdapter(event_bus=bus)
    mqtt._cfg = MqttAdapterConfig(host="broker.invalid")
    topics = ["site/a,b", "site/a", "b", "site/a ", "9" * 4300 + ".1.2", "9" * 4301 + ".1.2"]
    onewire = _connected_adapter(bus)
    rom = "28.4B057F0A1C10"
    onewire._proxy.dir.side_effect = [["/boiler/"], ["/boiler/temperature"]]
    onewire._proxy.read.side_effect = [rom.encode(), rom.encode(), b"21.5"]
    try:
        await mqtt.reload_bindings([make_binding({"topic": t}) for t in topics])
        for i, t in enumerate(topics):
            await mqtt._on_message(t, str(i).encode())
        (sensor,) = await onewire.browse_sensors()
        await onewire.reload_bindings([make_binding({"sensor_id": sensor["rom_id"]})])
        async with asyncio.timeout(2):
            while len(await rb.query(limit=7)) < 7:
                await asyncio.sleep(0.01)

        async def values(ids: list[str]) -> list[Any]:
            q = rb_api.RingBufferQueryV2(filters={"metadata": {"source_addresses_any_of": ids}})
            with (
                patch.object(rb_api, "get_ringbuffer", return_value=rb),
                patch("obs.core.registry.get_registry", return_value=Mock(**{"all.return_value": []})),
            ):
                return [row.new_value for row in await rb_api.query_ringbuffer_v2(q, _user="admin", db=None)]

        assert await values([topics[0]]) == [0]
        assert sorted(await values(topics[1:3])) == [1, 2]
        assert await values([topics[3]]) == [3]
        assert await values([rom]) == [21.5]
        assert await values(["boiler"]) == []
        assert await values([topics[4]]) == [4]
        assert await values([topics[5]]) == [5]
    finally:
        await onewire.disconnect()
        await rb.stop()

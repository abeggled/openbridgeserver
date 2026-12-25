"""KNX health and bus diagnostics API against the real app (#1474, KNX-BUS-03).

The KNX instance is created disabled; a fake adapter with a fake xknx is
attached to the real diagnostics service, so frames and checks run through the
same code paths as on a bus.
"""

from __future__ import annotations

import asyncio
import json
import random
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import pytest_asyncio

from obs.db.database import get_db
from obs.knx_health.observer import FrameInfo
from obs.knx_health.service import get_knx_health
from tests.knx_group_address_invariant import non_internal_group_addresses

pytestmark = pytest.mark.integration


class FakeChannel:
    def __init__(self, responses):
        self.responses = responses

    async def send(self, payload):
        return None

    async def receive(self, expected, timeout):
        for source in self.responses.pop(0) if self.responses else []:
            yield SimpleNamespace(source_address=source)


class FakeManagement:
    def __init__(self):
        self.responses: list[list[str]] = []

    @asynccontextmanager
    async def connectionless(self, address):
        yield FakeChannel(self.responses)


def _unique_pa() -> str:
    return f"{random.randint(1, 15)}.{random.randint(1, 15)}.{random.randint(1, 250)}"


def _frame(source: str, ga: str = "1/2/3", *, repeated: bool = False) -> FrameInfo:
    return FrameInfo(
        source=source,
        destination_group=ga,
        destination_individual=None,
        broadcast=False,
        apci="GroupValueWrite",
        repeated=repeated,
        hop_count=6,
        priority="low",
        data_secure=False,
    )


async def _seed_device(pa: str) -> None:
    db = get_db()
    now = datetime.now(UTC).isoformat()
    await db.execute(
        """INSERT INTO knx_devices (id, individual_address, name, description, product_name, product_refid, hardware2program_refid, imported_at)
           VALUES (?, ?, ?, '', 'Acme', 'ORD', 'APP', ?)""",
        (str(uuid.uuid4()), pa, f"Device {pa}", now),
    )
    await db.commit()


@pytest_asyncio.fixture
async def knx_instance(client, auth_headers):
    resp = await client.post(
        "/api/v1/adapters/instances",
        headers=auth_headers,
        json={"adapter_type": "KNX", "name": f"KnxHealth-{uuid.uuid4().hex[:8]}", "config": {}, "enabled": False},
    )
    assert resp.status_code in (200, 201), resp.text
    instance_id = resp.json()["id"]
    adapter = SimpleNamespace(_instance_id=uuid.UUID(instance_id), _instance_name="KNX health test", connected=True)
    adapter._bus_connected = lambda: adapter.connected
    xknx = SimpleNamespace(cemi_handler=None, management=FakeManagement(), telegrams=asyncio.Queue())
    service = get_knx_health()
    diag = service.attach(adapter, xknx, "tunneling")
    yield SimpleNamespace(id=instance_id, diag=diag, adapter=adapter, xknx=xknx, service=service)
    service.forget_instance(instance_id)


async def test_device_health_passive_state_and_unknown_sources(client, auth_headers, knx_instance):
    known, unknown = _unique_pa(), "15.15.251"
    await _seed_device(known)
    knx_instance.diag.on_frame_in(_frame(known, "1/2/3"))
    knx_instance.diag.on_frame_in(_frame(unknown, "1/2/4", repeated=True))

    resp = await client.get("/api/v1/knx/health/devices", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    item = next(i for i in body["items"] if i["individual_address"] == known)
    assert item["passive_state"] == "seen" and item["known"] is True
    assert item["observations"][0]["last_group_address"] == "1/2/3"
    assert item["monitoring"]["method"] == "none" and item["check"]["state"] == "unknown"
    assert body["unknown_sources"] >= 1

    unknown_list = (await client.get("/api/v1/knx/health/unknown-sources", headers=auth_headers)).json()
    assert unknown in {entry["individual_address"] for entry in unknown_list}

    detail = (await client.get(f"/api/v1/knx/health/devices/{known}", headers=auth_headers)).json()
    assert detail["name"] == f"Device {known}" and detail["events"] == []
    unknown_detail = await client.get(f"/api/v1/knx/health/devices/{unknown}", headers=auth_headers)
    assert unknown_detail.status_code == 200 and unknown_detail.json()["known"] is False

    assert (await client.get("/api/v1/knx/health/devices/0.0.250", headers=auth_headers)).status_code == 404
    for bad in ("abc", "16.1.1", "1.16.1", "1.1.256"):
        assert (await client.get(f"/api/v1/knx/health/devices/{bad}", headers=auth_headers)).status_code == 422


async def test_monitoring_configuration(client, auth_headers, knx_instance):
    pa = _unique_pa()
    url = f"/api/v1/knx/health/devices/{pa}/monitoring"
    resp = await client.put(url, headers=auth_headers, json={"method": "pa_check", "enabled": True, "adapter_instance_id": knx_instance.id})
    assert resp.status_code == 200, resp.text
    assert resp.json()["method"] == "pa_check"
    # A group address check belongs to the group address, not to a device.
    assert (await client.put(url, headers=auth_headers, json={"method": "ga_read"})).status_code == 422
    unknown_instance = await client.put(url, headers=auth_headers, json={"method": "pa_check", "adapter_instance_id": str(uuid.uuid4())})
    assert unknown_instance.status_code == 422
    # Reset so the scheduler of the shared session leaves the device alone.
    assert (await client.put(url, headers=auth_headers, json={})).status_code == 200


async def _seed_group_address_with_datapoint(address: str, name: str) -> str:
    db = get_db()
    now = datetime.now(UTC).isoformat()
    datapoint_id = str(uuid.uuid4())
    await db.execute("INSERT OR REPLACE INTO knx_group_addresses (address, name, imported_at) VALUES (?, ?, ?)", (address, name, now))
    await db.execute(
        "INSERT INTO datapoints (id, name, data_type, mqtt_topic, created_at, updated_at) VALUES (?, ?, 'FLOAT', ?, ?, ?)",
        (datapoint_id, f"DP {name}", f"dp/{datapoint_id}", now, now),
    )
    for config in ({"group_address": address}, {"state_group_address": address}, {"group_address": "31/6/1"}):
        await db.execute(
            "INSERT INTO adapter_bindings (id, datapoint_id, adapter_type, direction, config, created_at, updated_at) VALUES (?, ?, 'KNX', 'SOURCE', ?, ?, ?)",
            (str(uuid.uuid4()), datapoint_id, json.dumps(config), now, now),
        )
    await db.commit()
    return datapoint_id


async def test_group_address_monitoring_and_check(client, auth_headers, knx_instance):
    sub = random.randint(1, 250)
    address = f"31/7/{sub}"
    datapoint_id = await _seed_group_address_with_datapoint(address, "Aussentemperatur")
    knx_instance.diag.rate_limiter._last = None
    url = "/api/v1/knx/health/group-addresses"
    resp = await client.put(
        f"{url}/monitoring",
        headers=auth_headers,
        json={
            "group_address": f"31/{7 * 256 + sub}",  # two-level notation, stored internal (#1296)
            "method": "ga_passive",
            "passive_window_s": 600,
            "expected_source": "1.01.005",
            "adapter_instance_id": knx_instance.id,
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["expected_source"] == "1.1.5" and "group_address" not in resp.json()
    assert await non_internal_group_addresses(get_db(), binding_ids=set()) == []
    knx_instance.diag.on_frame_in(_frame("1.1.5", address))

    listed = (await client.get(url, headers=auth_headers)).json()
    mine = next(item for item in listed if item["group_address"] == address)
    assert mine["name"] == "Aussentemperatur" and mine["datapoints"] == [{"id": datapoint_id, "name": "DP Aussentemperatur"}]
    assert mine["monitoring"]["method"] == "ga_passive" and mine["last_source"] == "1.1.5"
    # Asked for explicitly: monitored or not.
    picked = (await client.get(f"{url}?ga={address}&ga=31/6/250", headers=auth_headers)).json()
    assert [item["group_address"] for item in picked] == sorted([address, "31/6/250"])
    assert picked[0]["monitoring"]["method"] == "none"
    assert (await client.get(f"{url}?ga=99/99/999", headers=auth_headers)).status_code == 422

    check = await client.post(f"{url}/check", headers=auth_headers, json={"group_address": address})
    assert check.status_code == 200, check.text
    assert check.json()["outcome"]["method"] == "ga_passive" and check.json()["check"]["state"] == "reachable"
    assert (await client.post(f"{url}/check", headers=auth_headers, json={"group_address": "nope"})).status_code == 422
    await asyncio.sleep(0.05)
    events = (await client.get(f"/api/v1/knx/health/events?group_address={address}", headers=auth_headers)).json()
    assert [e["kind"] for e in events] == ["ga_state_changed"]

    bad = await client.put(f"{url}/monitoring", headers=auth_headers, json={"group_address": address, "adapter_instance_id": str(uuid.uuid4())})
    assert bad.status_code == 422
    assert (await client.put(f"{url}/monitoring", headers=auth_headers, json={"group_address": address, "method": "pa_check"})).status_code == 422
    # Switched off: the overview forgets it.
    assert (await client.put(f"{url}/monitoring", headers=auth_headers, json={"group_address": address})).status_code == 200
    assert all(item["group_address"] != address for item in (await client.get(url, headers=auth_headers)).json())


async def test_check_now_and_events(client, auth_headers, knx_instance):
    pa = _unique_pa()
    await _seed_device(pa)
    knx_instance.diag.rate_limiter._last = None
    knx_instance.xknx.management.responses[:] = [[pa], []]
    resp = await client.post(f"/api/v1/knx/health/devices/{pa}/check", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["outcome"]["code"] == "ok" and body["check"]["state"] == "reachable"

    # Rate limit: a second check right away is refused without touching the state.
    again = (await client.post(f"/api/v1/knx/health/devices/{pa}/check", headers=auth_headers)).json()
    assert again["outcome"]["code"] == "rateLimited"

    await asyncio.sleep(0.05)
    events = (await client.get(f"/api/v1/knx/health/events?pa={pa}", headers=auth_headers)).json()
    assert [e["kind"] for e in events] == ["device_state_changed"]
    detail = (await client.get(f"/api/v1/knx/health/devices/{pa}", headers=auth_headers)).json()
    assert detail["events"][0]["params"]["current"] == "reachable"
    filtered = await client.get(f"/api/v1/knx/health/events?instance_id={knx_instance.id}&kind=device_state_changed&limit=5", headers=auth_headers)
    assert filtered.status_code == 200


async def test_instances_history_and_settings(client, auth_headers, knx_instance):
    knx_instance.diag.on_frame_in(_frame("1.1.1"))
    instances = (await client.get("/api/v1/knx/health/instances", headers=auth_headers)).json()
    mine = next(i for i in instances if i["adapter_instance_id"] == knx_instance.id)
    assert mine["observer_installed"] is True and mine["diagnosis_depth"] == "cemi"
    assert mine["capabilities"]["confirmations"]["availability"] == "available"
    assert mine["capabilities"]["bus_load_percent"]["availability"] == "unavailable"
    assert mine["summary_1m"]["frames_in"] >= 1
    assert mine["bus_state"]["repeat_flag_implausible"] is False

    history = await client.get(f"/api/v1/knx/health/instances/{knx_instance.id}/history?minutes=30", headers=auth_headers)
    assert history.status_code == 200 and history.json()["buckets"][-1]["frames_in"] >= 1
    assert (await client.get(f"/api/v1/knx/health/instances/{uuid.uuid4()}/history", headers=auth_headers)).status_code == 404
    assert (await client.get(f"/api/v1/knx/health/instances/{knx_instance.id}/history?minutes=0", headers=auth_headers)).status_code == 422

    settings_url = f"/api/v1/knx/health/instances/{knx_instance.id}/settings"
    resp = await client.put(settings_url, headers=auth_headers, json={"maintenance": True, "max_checks_per_minute": 3})
    assert resp.status_code == 200 and resp.json()["maintenance"] is True
    check = (await client.post("/api/v1/knx/health/devices/1.1.1/check", headers=auth_headers)).json()
    assert check["outcome"]["code"] == "maintenance"
    assert (await client.put(settings_url, headers=auth_headers, json={})).status_code == 200
    assert (await client.put(f"/api/v1/knx/health/instances/{uuid.uuid4()}/settings", headers=auth_headers, json={})).status_code == 404
    assert (await client.put(settings_url, headers=auth_headers, json={"max_checks_per_minute": 0})).status_code == 422


async def test_instance_without_diagnostics_and_capability_matrix(client, auth_headers):
    resp = await client.post(
        "/api/v1/adapters/instances",
        headers=auth_headers,
        json={"adapter_type": "KNX", "name": f"KnxIdle-{uuid.uuid4().hex[:8]}", "config": {"connection_type": "routing"}, "enabled": False},
    )
    instance_id = resp.json()["id"]
    instances = (await client.get("/api/v1/knx/health/instances", headers=auth_headers)).json()
    idle = next(i for i in instances if i["adapter_instance_id"] == instance_id)
    assert idle["running"] is False and idle["diagnosis_depth"] == "telegram"
    history = await client.get(f"/api/v1/knx/health/instances/{instance_id}/history", headers=auth_headers)
    assert history.status_code == 200 and history.json()["buckets"] == []
    matrix = (await client.get("/api/v1/knx/health/capabilities", headers=auth_headers)).json()
    assert matrix["routing"]["confirmations"]["availability"] == "unavailable"
    assert (await client.delete(f"/api/v1/adapters/instances/{instance_id}", headers=auth_headers)).status_code in (200, 204)


async def test_deleting_an_instance_forgets_its_diagnostics(client, auth_headers):
    resp = await client.post(
        "/api/v1/adapters/instances",
        headers=auth_headers,
        json={"adapter_type": "KNX", "name": f"KnxGone-{uuid.uuid4().hex[:8]}", "config": {}, "enabled": False},
    )
    instance_id = resp.json()["id"]
    adapter = SimpleNamespace(_instance_id=uuid.UUID(instance_id), _instance_name="gone", _bus_connected=lambda: True)
    service = get_knx_health()
    diag = service.attach(adapter, SimpleNamespace(cemi_handler=None), "tunneling")
    diag.on_frame_in(_frame("15.15.252"))
    assert (await client.delete(f"/api/v1/adapters/instances/{instance_id}", headers=auth_headers)).status_code in (200, 204)
    assert service.instance(instance_id) is None
    assert "15.15.252" not in service.observed_addresses()


async def test_service_unavailable(client, auth_headers, monkeypatch):
    from obs.api.v1 import knx_health as api

    monkeypatch.setattr(api, "try_get_knx_health", lambda: None)
    resp = await client.get("/api/v1/knx/health/devices", headers=auth_headers)
    assert resp.status_code == 503


# Both restore tests run on the session loop, where the lifespan started the service task:
# on a loop of their own, stopping that task fails and the service is left half stopped.
@pytest.mark.asyncio(loop_scope="session")
async def test_sqlite_restore_reloads_the_knx_monitoring(client, auth_headers):
    from obs.logic.manager import get_logic_manager

    route = "/api/v1/knx/health/group-addresses"
    ga = "14/6/150"
    # The restart after a restore loads every app setting into the logic engine; later tests
    # compare that config, so this test leaves it as it found it.
    app_config = dict(get_logic_manager()._app_config)
    backup = await client.get("/api/v1/config/export/db", headers=auth_headers)
    assert backup.status_code == 200, backup.text
    enabled = await client.put(
        route + "/monitoring",
        headers=auth_headers,
        json={"group_address": ga, "method": "ga_passive", "enabled": True, "passive_window_s": 600},
    )
    assert enabled.status_code == 200, enabled.text
    try:
        restored = await client.post(
            "/api/v1/config/import/db",
            headers=auth_headers,
            files={"file": ("backup.sqlite", backup.content, "application/octet-stream")},
        )
        assert restored.status_code == 200, restored.text
        current = await client.get(route, params={"ga": ga}, headers=auth_headers)
        assert current.status_code == 200, current.text
        assert current.json()[0]["monitoring"]["method"] == "none", current.json()[0]["monitoring"]
    finally:
        await client.put(route + "/monitoring", headers=auth_headers, json={"group_address": ga})
        get_logic_manager()._app_config.clear()
        get_logic_manager()._app_config.update(app_config)


@pytest.mark.asyncio(loop_scope="session")
async def test_a_failed_restore_resumes_the_knx_diagnostics(client, auth_headers):
    from obs.adapters import registry as adapter_registry
    from obs.core.event_bus import get_event_bus
    from obs.logic.manager import get_logic_manager

    service = get_knx_health()
    assert service._task is not None and not service._task.done()
    app_config = dict(get_logic_manager()._app_config)
    try:
        result = await client.post(
            "/api/v1/config/import/db",
            headers=auth_headers,
            files={"file": ("damaged.sqlite", b"SQLite format 3\x00" + b"x" * 1024, "application/octet-stream")},
        )
        assert result.status_code == 500, result.text
        status = await client.get("/api/v1/knx/health/group-addresses", headers=auth_headers)
        assert status.status_code == 200, status.text
        assert service._task is not None and not service._task.done()
    finally:
        if service._task is None or service._task.done():
            await service.start()
        # A failed restore leaves the logic engine and the adapters stopped; later tests need them.
        await get_logic_manager().start()
        get_logic_manager()._app_config.clear()
        get_logic_manager()._app_config.update(app_config)
        await adapter_registry.start_all(get_event_bus(), get_db())

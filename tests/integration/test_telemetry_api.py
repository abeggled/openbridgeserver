"""Telemetry API (issue #1237). The service under test talks to a mock transport, never to the network."""

from __future__ import annotations

import httpx
import pytest
import pytest_asyncio

from obs.api.auth import create_access_token
from obs.telemetry import scheduler
from obs.telemetry.scheduler import TelemetryService

pytestmark = pytest.mark.integration

BASE = "/api/v1/system/telemetry"


@pytest_asyncio.fixture
async def telemetry(app, monkeypatch):
    from obs.db.database import get_db

    db = get_db()
    requests = []

    def handle(request):
        requests.append((request.method, request.url.path))
        return httpx.Response(204)

    async def clear():
        await db.execute_and_commit("DELETE FROM app_settings WHERE key LIKE 'telemetry.%'")

    await clear()
    service = TelemetryService(
        db, endpoint="https://telemetry.example", config_locked=False, version="2026.12.0", transport=httpx.MockTransport(handle)
    )
    service.sent = requests
    await service.load()
    service.start()
    monkeypatch.setattr(scheduler, "_service", service)
    yield service
    await service.stop()
    await clear()


async def _audit(action):
    from obs.db.database import get_db

    return await get_db().fetchall("SELECT * FROM audit_log_entries WHERE action = ? ORDER BY id", (action,))


async def test_the_session_never_sends(app):
    """The app under test runs with the hard-off set in conftest."""
    assert scheduler.get_optional_telemetry_service().config_locked


async def test_administrators_only(client, auth_headers, telemetry):
    name = "telemetry-reader"
    user = {"username": name, "password": "reader-password-1", "is_admin": False}
    created = await client.post("/api/v1/auth/users", json=user, headers=auth_headers)
    assert created.status_code == 201, created.text
    try:
        # Not via /auth/login: its limit of 5/minute is shared with the rest of the session.
        headers = {"Authorization": f"Bearer {create_access_token(name)}"}
        for method, path in [("GET", ""), ("PUT", ""), ("GET", "/preview"), ("POST", "/reset-id"), ("POST", "/prompt-seen")]:
            body = {"basic_consent": True} if method == "PUT" else None
            assert (await client.request(method, BASE + path, json=body)).status_code == 401
            assert (await client.request(method, BASE + path, json=body, headers=headers)).status_code == 403
    finally:
        await client.delete(f"/api/v1/auth/users/{name}", headers=auth_headers)
    assert telemetry.state.basic_consent is None
    assert telemetry.state.consent_prompt_shown_at is None


async def test_consent_round_trip(client, auth_headers, telemetry):
    status = (await client.get(BASE, headers=auth_headers)).json()
    assert status == {
        "config_locked": False,
        "basic_consent": None,
        "features_consent": None,
        "consent_prompt_due": True,
        "installation_id": None,
        "last_sent_at": None,
        "endpoint": "https://telemetry.example",
    }
    assert (await client.get(f"{BASE}/preview", headers=auth_headers)).json()["installation_id"] is None
    assert (await client.post(f"{BASE}/reset-id", headers=auth_headers)).status_code == 409

    seen = await client.post(f"{BASE}/prompt-seen", headers=auth_headers)
    assert seen.json()["consent_prompt_due"] is False
    assert seen.json()["basic_consent"] is None

    on = (await client.put(BASE, json={"basic_consent": True}, headers=auth_headers)).json()
    assert (on["basic_consent"], on["features_consent"]) == (True, False)
    preview = (await client.get(f"{BASE}/preview", headers=auth_headers)).json()
    assert preview["installation_id"] == on["installation_id"]
    assert "features" not in preview
    with_features = (await client.get(f"{BASE}/preview", params={"features": True}, headers=auth_headers)).json()
    assert set(with_features["features"]) == {"adapters", "datapoints_bucket", "history_backend", "logic_graphs_bucket"}

    reset = (await client.post(f"{BASE}/reset-id", headers=auth_headers)).json()
    assert reset["installation_id"] not in (None, on["installation_id"])

    off = (await client.put(BASE, json={"basic_consent": False}, headers=auth_headers)).json()
    assert (off["basic_consent"], off["installation_id"]) == (False, None)

    assert len(await _audit("system.telemetry.updated")) >= 2
    assert await _audit("system.telemetry.id_reset")
    assert await _audit("system.telemetry.prompt_seen")


async def test_an_exported_database_brings_no_consent(client, auth_headers, telemetry, tmp_path):
    from obs.db.database import Database

    on = (await client.put(BASE, json={"basic_consent": True}, headers=auth_headers)).json()
    exported = await client.get("/api/v1/config/export/db", headers=auth_headers)
    assert exported.status_code == 200
    assert on["installation_id"].encode() not in exported.content
    path = tmp_path / "exported.sqlite"
    path.write_bytes(exported.content)
    db = Database(str(path))
    await db.connect()
    try:
        started = TelemetryService(db, endpoint="https://telemetry.example", config_locked=False, version="2026.12.0")
        await started.load()
        assert started.state == scheduler.TelemetryState()
    finally:
        await db.disconnect()
    assert telemetry.state.basic_consent is True


async def test_preview_names_the_running_history_backend(client, auth_headers, telemetry):
    from obs.db.database import get_db

    before = await get_db().fetchone("SELECT value FROM app_settings WHERE key = 'history.plugin'")
    document = {
        "obs_version": "test",
        "exported_at": "2026-12-16T00:00:00Z",
        "datapoints": [],
        "bindings": [],
        "app_settings": [{"key": "history.plugin", "value": "influxdb"}],
    }
    try:
        assert (await client.post("/api/v1/config/import", json=document, headers=auth_headers)).status_code == 200
        preview = await client.get(f"{BASE}/preview", params={"features": True}, headers=auth_headers)
        assert preview.json()["features"]["history_backend"] == "sqlite"
    finally:
        await get_db().execute_and_commit("DELETE FROM app_settings WHERE key = 'history.plugin'")
        if before is not None:
            await get_db().execute_and_commit("INSERT INTO app_settings (key, value) VALUES ('history.plugin', ?)", (before["value"],))


async def test_hard_off_refuses_changes(client, auth_headers, telemetry, monkeypatch):
    monkeypatch.setattr(telemetry, "config_locked", True)
    status = (await client.get(BASE, headers=auth_headers)).json()
    assert (status["config_locked"], status["consent_prompt_due"]) == (True, False)
    assert (await client.put(BASE, json={"basic_consent": True}, headers=auth_headers)).status_code == 409
    assert (await client.post(f"{BASE}/reset-id", headers=auth_headers)).status_code == 409
    assert (await client.post(f"{BASE}/prompt-seen", headers=auth_headers)).status_code == 409
    assert telemetry.state.basic_consent is None


async def test_without_service_is_503(client, auth_headers, monkeypatch):
    monkeypatch.setattr(scheduler, "_service", None)
    assert (await client.get(BASE, headers=auth_headers)).status_code == 503


async def test_an_import_brings_no_consent(client, auth_headers, telemetry):
    await client.put(BASE, json={"basic_consent": False}, headers=auth_headers)
    backup = {
        "obs_version": "test",
        "exported_at": "2026-12-16T00:00:00Z",
        "datapoints": [],
        "bindings": [],
        "app_settings": [{"key": "telemetry.basic_consent", "value": "true"}],
    }
    resp = await client.post("/api/v1/config/import", json=backup, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["app_settings_upserted"] == 0
    await telemetry.load()
    assert telemetry.state.basic_consent is False

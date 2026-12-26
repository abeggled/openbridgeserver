"""Profile catalog and test data of HTTP_API through the API (#1627)."""

from __future__ import annotations

import copy
import hashlib
import json
import time
import uuid

import httpx
import pytest

from obs.adapters.http_api import catalog
from obs.api.auth import create_access_token
from obs.db.database import get_db

pytestmark = pytest.mark.integration

BASE = "/api/v1/adapters/instances"
SETTINGS = "/api/v1/adapters/http-api/catalog-settings"
INDEX_URL = "https://catalog.example/index.json"
PROFILE_URL = "https://catalog.example/profiles/acme/heater/profile.json"
SECRET = "heater-key-4711"

PROFILE = {
    "schema": 1,
    "name": "Acme Heater",
    "version": "1.0",
    "author": "Beispiel",
    "instance_fields": {"key": {"secret": True, "required": False}},
    "capabilities": {"power": {"kind": "poll", "request": {"path": "/data.jsn"}, "value": "power", "interval_s": 60, "data_type": "FLOAT"}},
    "objects": {"power": {"capability": "power", "name": "Leistung", "data_type": "FLOAT", "unit": "W"}},
}


def _bytes(profile) -> bytes:
    return json.dumps(profile, indent=2).encode()


def _index(profile=PROFILE, **changes) -> dict:
    entry = {
        "id": "acme/heater",
        "name": profile["name"],
        "version": profile["version"],
        "author": "Beispiel",
        "description": "",
        "profile_schema": 1,
        "path": "profiles/acme/heater/profile.json",
        "sha256": hashlib.sha256(_bytes(profile)).hexdigest(),
    }
    entry.update(changes)
    return {"schema": 1, "profiles": [entry]}


@pytest.fixture
async def remote(monkeypatch):
    """The catalog server, and the catalog pointed at it."""
    files = {INDEX_URL: json.dumps(_index()).encode(), PROFILE_URL: _bytes(PROFILE)}

    def handler(request: httpx.Request) -> httpx.Response:
        body = files.get(str(request.url))
        return httpx.Response(404) if body is None else httpx.Response(200, content=body)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(catalog, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(catalog, "build_pinned_url_targets", lambda url, **kw: ([url], {}, {}))
    catalog.clear_cache()
    await get_db().execute_and_commit("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", (catalog.SETTING_URL, INDEX_URL))
    await get_db().execute_and_commit("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", (catalog.SETTING_ENABLED, "1"))
    yield files
    catalog.clear_cache()
    await get_db().execute_and_commit("DELETE FROM app_settings WHERE key IN (?, ?)", (catalog.SETTING_URL, catalog.SETTING_ENABLED))


async def _instance(client, auth_headers, profile=None) -> str:
    resp = await client.post(
        BASE,
        json={
            "adapter_type": "HTTP_API",
            "name": f"Heater {uuid.uuid4().hex[:8]}",
            "config": {"base_url": "http://heater.example", "profile": profile or {**PROFILE, "version": "0.9"}, "values": {"key": SECRET}},
            "enabled": False,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _config(instance_id) -> dict:
    row = await get_db().fetchone("SELECT config FROM adapter_instances WHERE id=?", (instance_id,))
    return json.loads(row["config"])


async def _user(client, auth_headers) -> dict:
    username = f"catalog-{uuid.uuid4().hex[:8]}"
    resp = await client.post("/api/v1/auth/users", json={"username": username, "password": "TestPass123!", "is_admin": False}, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {create_access_token(username)}"}


# ── settings ─────────────────────────────────────────────────────────────


async def test_the_settings_default_to_the_community_catalog(client, auth_headers):
    await get_db().execute_and_commit("DELETE FROM app_settings WHERE key IN (?, ?)", (catalog.SETTING_URL, catalog.SETTING_ENABLED))
    resp = await client.get(SETTINGS, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json() == {"enabled": True, "url": catalog.DEFAULT_CATALOG_URL}


async def test_an_admin_changes_the_settings_and_it_is_audited(client, auth_headers):
    try:
        resp = await client.put(SETTINGS, json={"enabled": False, "url": "https://intern.example/index.json"}, headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert (await client.get(SETTINGS, headers=auth_headers)).json() == {"enabled": False, "url": "https://intern.example/index.json"}
        audit = await get_db().fetchone(
            "SELECT details_json FROM audit_log_entries WHERE action='adapter.http_api.catalog_settings_updated' ORDER BY id DESC"
        )
        assert json.loads(audit["details_json"])["after"] == {"enabled": False, "url": "https://intern.example/index.json"}
    finally:
        await get_db().execute_and_commit("DELETE FROM app_settings WHERE key IN (?, ?)", (catalog.SETTING_URL, catalog.SETTING_ENABLED))


async def test_the_settings_refuse_a_url_that_is_not_https(client, auth_headers):
    resp = await client.put(SETTINGS, json={"enabled": True, "url": "http://intern.example/index.json"}, headers=auth_headers)
    assert resp.status_code == 422


async def test_a_stored_invalid_url_falls_back_to_the_default(client, auth_headers):
    await get_db().execute_and_commit("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", (catalog.SETTING_URL, "ftp://x"))
    try:
        assert (await client.get(SETTINGS, headers=auth_headers)).json()["url"] == catalog.DEFAULT_CATALOG_URL
    finally:
        await get_db().execute_and_commit("DELETE FROM app_settings WHERE key=?", (catalog.SETTING_URL,))


async def test_only_an_admin_sees_and_changes_the_settings(client, auth_headers):
    user = await _user(client, auth_headers)
    assert (await client.get(SETTINGS, headers=user)).status_code == 403
    assert (await client.put(SETTINGS, json={"enabled": False, "url": INDEX_URL}, headers=user)).status_code == 403


# ── catalog ──────────────────────────────────────────────────────────────


async def test_the_catalog_lists_its_profiles_for_an_instance(client, auth_headers, remote):
    instance_id = await _instance(client, auth_headers)
    resp = await client.get(f"{BASE}/{instance_id}/http-api/catalog", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["enabled"] is True and body["url"] == INDEX_URL
    assert [(e["id"], e["compatible"], e["installed_version"]) for e in body["entries"]] == [("acme/heater", True, None)]


async def test_a_switched_off_catalog_lists_nothing_and_loads_nothing(client, auth_headers, remote):
    await get_db().execute_and_commit("UPDATE app_settings SET value='0' WHERE key=?", (catalog.SETTING_ENABLED,))
    instance_id = await _instance(client, auth_headers)
    listing = await client.get(f"{BASE}/{instance_id}/http-api/catalog", headers=auth_headers)
    assert listing.json() == {"enabled": False, "url": INDEX_URL, "entries": []}
    entry = await client.get(f"{BASE}/{instance_id}/http-api/catalog-entry", params={"id": "acme/heater"}, headers=auth_headers)
    assert entry.status_code == 409 and entry.json()["detail"]["code"] == "catalogDisabled"


async def test_an_unreachable_catalog_is_a_bad_gateway(client, auth_headers, remote):
    del remote[INDEX_URL]
    instance_id = await _instance(client, auth_headers)
    resp = await client.get(f"{BASE}/{instance_id}/http-api/catalog", params={"refresh": True}, headers=auth_headers)
    assert resp.status_code == 502 and resp.json()["detail"]["code"] == "httpError"
    entry = await client.get(f"{BASE}/{instance_id}/http-api/catalog-entry", params={"id": "acme/heater"}, headers=auth_headers)
    assert entry.status_code == 502


async def test_an_entry_brings_its_checked_profile(client, auth_headers, remote):
    instance_id = await _instance(client, auth_headers)
    resp = await client.get(f"{BASE}/{instance_id}/http-api/catalog-entry", params={"id": "acme/heater"}, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["profile"] == PROFILE and resp.json()["entry"]["version"] == "1.0"
    remote[PROFILE_URL] = b"tampered"
    catalog.clear_cache()
    resp = await client.get(f"{BASE}/{instance_id}/http-api/catalog-entry", params={"id": "acme/heater"}, headers=auth_headers)
    assert resp.status_code == 502 and resp.json()["detail"]["code"] == "hashMismatch"


async def _apply(client, auth_headers, instance_id, profile=PROFILE, **body):
    return await client.post(f"{BASE}/{instance_id}/http-api/profile", json={"profile": profile, "objects": [], **body}, headers=auth_headers)


async def test_taking_an_entry_over_remembers_its_origin(client, auth_headers, remote):
    instance_id = await _instance(client, auth_headers)
    sha = _index()["profiles"][0]["sha256"]
    resp = await _apply(client, auth_headers, instance_id, catalog={"id": "acme/heater", "sha256": sha})
    assert resp.status_code == 200, resp.text
    origin = (await _config(instance_id))["profile_origin"]
    assert origin == {
        "catalog_url": INDEX_URL,
        "id": "acme/heater",
        "version": "1.0",
        "sha256": sha,
        "profile_digest": catalog.profile_digest(PROFILE),
    }
    listed = (await client.get(f"{BASE}/{instance_id}/http-api/catalog", headers=auth_headers)).json()["entries"][0]
    assert (listed["installed_version"], listed["update_available"], listed["modified"]) == ("1.0", False, False)

    # A newer version in the catalog is offered, never taken over on its own.
    newer = {**PROFILE, "version": "1.1"}
    remote[INDEX_URL] = json.dumps(_index(newer)).encode()
    remote[PROFILE_URL] = _bytes(newer)
    listed = (await client.get(f"{BASE}/{instance_id}/http-api/catalog", params={"refresh": True}, headers=auth_headers)).json()["entries"][0]
    assert (listed["version"], listed["installed_version"], listed["update_available"]) == ("1.1", "1.0", True)
    assert (await _config(instance_id))["profile"]["version"] == "1.0"

    # A profile from a file afterwards: the instance no longer comes from the catalog.
    resp = await _apply(client, auth_headers, instance_id, profile={**PROFILE, "version": "1.2"})
    assert resp.status_code == 200, resp.text
    assert "profile_origin" not in await _config(instance_id)


async def test_an_edited_profile_is_marked_modified(client, auth_headers, remote):
    instance_id = await _instance(client, auth_headers)
    sha = _index()["profiles"][0]["sha256"]
    assert (await _apply(client, auth_headers, instance_id, catalog={"id": "acme/heater", "sha256": sha})).status_code == 200
    config = await _config(instance_id)
    config["profile"] = {**config["profile"], "description": "lokal angepasst"}
    await get_db().execute_and_commit("UPDATE adapter_instances SET config=? WHERE id=?", (json.dumps(config), instance_id))
    listed = (await client.get(f"{BASE}/{instance_id}/http-api/catalog", headers=auth_headers)).json()["entries"][0]
    assert listed["modified"] is True


async def test_a_stored_origin_that_does_not_load_is_ignored(client, auth_headers, remote):
    instance_id = await _instance(client, auth_headers)
    config = await _config(instance_id)
    config["profile_origin"] = {"id": "broken"}
    await get_db().execute_and_commit("UPDATE adapter_instances SET config=? WHERE id=?", (json.dumps(config), instance_id))
    listed = await client.get(f"{BASE}/{instance_id}/http-api/catalog", headers=auth_headers)
    assert listed.status_code == 200 and listed.json()["entries"][0]["installed_version"] is None


@pytest.mark.parametrize(
    ("profile", "sha", "status_code", "code"),
    [
        (PROFILE, "0" * 64, 502, "entryChanged"),
        ({**PROFILE, "description": "nicht der Katalog"}, None, 422, "notTheCatalogProfile"),
    ],
)
async def test_an_origin_must_match_the_catalog(client, auth_headers, remote, profile, sha, status_code, code):
    instance_id = await _instance(client, auth_headers)
    sha = sha or _index()["profiles"][0]["sha256"]
    resp = await _apply(client, auth_headers, instance_id, profile=profile, catalog={"id": "acme/heater", "sha256": sha})
    assert resp.status_code == status_code, resp.text
    assert resp.json()["detail"]["code"] == code
    assert (await _config(instance_id))["profile"]["version"] == "0.9"


async def test_a_delegated_user_cannot_use_the_catalog(client, auth_headers, remote):
    instance_id = await _instance(client, auth_headers)
    user = await _user(client, auth_headers)
    assert (await client.get(f"{BASE}/{instance_id}/http-api/catalog", headers=user)).status_code in (403, 404)


# ── test data ────────────────────────────────────────────────────────────


async def _cache(instance_id, body: bytes) -> None:
    from obs.adapters.http_api.adapter import PollGroup
    from obs.adapters.http_api.profile import parse_profile

    capability = parse_profile(PROFILE).capabilities["power"]
    await get_db().execute_and_commit(
        "INSERT OR REPLACE INTO http_api_response_cache (instance_id, cache_key, fingerprint, fetched_at, body) VALUES (?, ?, ?, ?, ?)",
        (instance_id, PollGroup("power", capability, {}).key, "fp", time.time(), body),
    )


async def test_the_test_data_holds_only_what_the_profile_reads(client, auth_headers):
    instance_id = await _instance(client, auth_headers, copy.deepcopy(PROFILE))
    empty = await client.get(f"{BASE}/{instance_id}/http-api/fixtures", headers=auth_headers)
    assert empty.status_code == 200 and empty.json()["missing"] == ["power"]
    await _cache(instance_id, json.dumps({"power": 5813, "serial": "20012345678", "ip": "192.0.2.10"}).encode())
    resp = await client.get(f"{BASE}/{instance_id}/http-api/fixtures", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["missing"] == []
    assert [answer["body"] for answer in resp.json()["fixtures"]["answers"]] == [{"power": 5813}]


async def test_the_test_data_refuses_a_secret(client, auth_headers):
    instance_id = await _instance(client, auth_headers, copy.deepcopy(PROFILE))
    await _cache(instance_id, json.dumps({"power": f"key={SECRET}"}).encode())
    resp = await client.get(f"{BASE}/{instance_id}/http-api/fixtures", headers=auth_headers)
    assert resp.status_code == 422 and resp.json()["detail"]["code"] == "secretInFixtures"
    assert SECRET not in resp.text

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


@pytest.mark.parametrize("warm", [False, True], ids=["cold", "warm"])
async def test_a_refreshed_index_naming_another_version_of_the_same_file_is_refused(client, auth_headers, remote, warm):
    """Review #1629: with the file already loaded, the cache skipped the check of name and version."""
    route = "/api/v1/adapters/http-api/catalog-entry"
    params = {"id": "acme/heater"}
    if warm:
        old = await client.get(route, params=params, headers=auth_headers)
        assert old.status_code == 200, old.text
    remote[INDEX_URL] = json.dumps(_index(version="2.0")).encode()
    refresh = await client.get("/api/v1/adapters/http-api/catalog", params={"refresh": "true"}, headers=auth_headers)
    assert refresh.status_code == 200, refresh.text
    assert refresh.json()["entries"][0]["version"] == "2.0"
    result = await client.get(route, params=params, headers=auth_headers)
    assert result.status_code == 502, result.text
    assert result.json()["detail"]["code"] == "indexMismatch"


async def test_a_delegated_user_cannot_use_the_catalog(client, auth_headers, remote):
    instance_id = await _instance(client, auth_headers)
    user = await _user(client, auth_headers)
    assert (await client.get(f"{BASE}/{instance_id}/http-api/catalog", headers=user)).status_code in (403, 404)


# ── test data ────────────────────────────────────────────────────────────


async def _cache(instance_id, body: bytes) -> None:
    from obs.adapters.http_api.adapter import HttpApiAdapterConfig, PollGroup
    from obs.adapters.http_api.profile import parse_profile
    from obs.adapters.http_api.render import Context, render_request

    row = await get_db().fetchone("SELECT config FROM adapter_instances WHERE id=?", (instance_id,))
    parsed = HttpApiAdapterConfig(**json.loads(row["config"]))
    capability = parse_profile(PROFILE).capabilities["power"]
    # The fingerprint of the request the answer belongs to, as the poll stores it
    fingerprint = render_request(parsed.base_url, parsed.parsed_profile, capability, Context(parsed.resolved_values, {})).fingerprint()
    await get_db().execute_and_commit(
        "INSERT OR REPLACE INTO http_api_response_cache (instance_id, cache_key, fingerprint, fetched_at, body) VALUES (?, ?, ?, ?, ?)",
        (instance_id, PollGroup("power", capability, {}).key, fingerprint, time.time(), body),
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


# ── the instance form (#1627) ────────────────────────────────────────────


async def _create(client, auth_headers, **config) -> tuple[int, dict]:
    resp = await client.post(
        BASE,
        json={
            "adapter_type": "HTTP_API",
            "name": f"Heater {uuid.uuid4().hex[:8]}",
            "config": {"base_url": "http://heater.example", "profile": PROFILE, "values": {}, **config},
            "enabled": False,
        },
        headers=auth_headers,
    )
    return resp.status_code, resp.json()


async def test_the_form_lists_the_catalog_and_loads_an_entry(client, auth_headers, remote):
    listing = await client.get("/api/v1/adapters/http-api/catalog", params={"refresh": True}, headers=auth_headers)
    assert listing.status_code == 200, listing.text
    assert [(e["id"], e["installed_version"]) for e in listing.json()["entries"]] == [("acme/heater", None)]
    entry = await client.get("/api/v1/adapters/http-api/catalog-entry", params={"id": "acme/heater"}, headers=auth_headers)
    assert entry.status_code == 200 and entry.json()["profile"] == PROFILE


async def test_only_an_admin_uses_the_catalog_of_the_form(client, auth_headers, remote):
    user = await _user(client, auth_headers)
    assert (await client.get("/api/v1/adapters/http-api/catalog", headers=user)).status_code == 403
    assert (await client.get("/api/v1/adapters/http-api/catalog-entry", params={"id": "acme/heater"}, headers=user)).status_code == 403


async def test_creating_from_the_catalog_stores_the_checked_origin(client, auth_headers, remote):
    sha = _index()["profiles"][0]["sha256"]
    code, body = await _create(client, auth_headers, catalog_source={"id": "acme/heater", "sha256": sha})
    assert code == 201, body
    config = await _config(body["id"])
    assert "catalog_source" not in config
    assert config["profile_origin"]["id"] == "acme/heater" and config["profile_origin"]["sha256"] == sha
    listed = (await client.get(f"{BASE}/{body['id']}/http-api/catalog", headers=auth_headers)).json()["entries"][0]
    assert (listed["installed_version"], listed["modified"]) == ("1.0", False)


async def test_a_version_published_after_the_preview_is_noticed_on_save(client, auth_headers, remote):
    """Review #1629: the save reads the index fresh, not from the preview's five-minute cache."""
    entry = await client.get("/api/v1/adapters/http-api/catalog-entry", params={"id": "acme/heater"}, headers=auth_headers)
    assert entry.status_code == 200
    sha = _index()["profiles"][0]["sha256"]
    newer = {**PROFILE, "version": "2.0"}
    remote[INDEX_URL] = json.dumps(_index(newer)).encode()  # published in between, the cache still has 1.0
    remote[PROFILE_URL] = _bytes(newer)
    code, body = await _create(client, auth_headers, catalog_source={"id": "acme/heater", "sha256": sha})
    assert code == 502 and body["detail"]["code"] == "entryChanged"


async def test_a_sent_origin_is_never_trusted(client, auth_headers, remote):
    forged = {"catalog_url": INDEX_URL, "id": "acme/heater", "version": "9.9", "sha256": "0" * 64, "profile_digest": "0" * 64}
    code, body = await _create(client, auth_headers, profile_origin=forged)
    assert code == 201, body
    assert "profile_origin" not in await _config(body["id"])


@pytest.mark.parametrize(
    ("source", "changes", "code"),
    [
        ({"id": "acme/heater", "sha256": "0" * 64}, {}, 502),
        (None, {"profile": {**PROFILE, "description": "anders"}}, 422),
        ({"id": "Nope"}, {}, 422),
    ],
)
async def test_a_catalog_source_that_does_not_fit_is_refused(client, auth_headers, remote, source, changes, code):
    source = source or {"id": "acme/heater", "sha256": _index()["profiles"][0]["sha256"]}
    status_code, body = await _create(client, auth_headers, catalog_source=source, **changes)
    assert status_code == code, body


async def test_editing_keeps_the_origin_and_a_new_source_replaces_it(client, auth_headers, remote):
    sha = _index()["profiles"][0]["sha256"]
    _code, body = await _create(client, auth_headers, catalog_source={"id": "acme/heater", "sha256": sha})
    instance_id = body["id"]
    stored = await _config(instance_id)

    # The form sends the stored config back, with an edited profile and a forged origin.
    edited = {**stored, "profile": {**PROFILE, "description": "lokal"}, "profile_origin": {**stored["profile_origin"], "version": "9.9"}}
    resp = await client.patch(f"{BASE}/{instance_id}", json={"config": edited}, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert (await _config(instance_id))["profile_origin"] == stored["profile_origin"]
    listed = (await client.get(f"{BASE}/{instance_id}/http-api/catalog", headers=auth_headers)).json()["entries"][0]
    assert listed["modified"] is True

    # Picked again from the catalog: the origin is checked anew.
    resp = await client.patch(
        f"{BASE}/{instance_id}", json={"config": {**stored, "catalog_source": {"id": "acme/heater", "sha256": sha}}}, headers=auth_headers
    )
    assert resp.status_code == 200, resp.text
    listed = (await client.get(f"{BASE}/{instance_id}/http-api/catalog", headers=auth_headers)).json()["entries"][0]
    assert listed["modified"] is False


async def test_editing_an_instance_without_origin_adds_none(client, auth_headers):
    instance_id = await _instance(client, auth_headers)
    stored = await _config(instance_id)
    resp = await client.patch(f"{BASE}/{instance_id}", json={"config": {**stored, "profile": PROFILE}}, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert "profile_origin" not in await _config(instance_id)


# ── review #1629 ─────────────────────────────────────────────────────────


def _as_a_browser_writes_it(value):
    """``JSON.stringify(JSON.parse(...))``: a float holding a whole number comes back as an int."""
    if isinstance(value, dict):
        return {key: _as_a_browser_writes_it(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_as_a_browser_writes_it(item) for item in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


async def test_a_catalog_profile_with_1_0_survives_the_browser_round_trip(client, auth_headers, remote):
    """Review #1629: the form sends the entry back as the browser wrote it, ``1.0`` as ``1``."""
    profile = copy.deepcopy(PROFILE)
    profile["instance_fields"]["scale"] = {"type": "number", "default": 1.0}
    remote[INDEX_URL] = json.dumps(_index(profile)).encode()
    remote[PROFILE_URL] = _bytes(profile)
    loaded = await client.get("/api/v1/adapters/http-api/catalog-entry", params={"id": "acme/heater"}, headers=auth_headers)
    assert loaded.status_code == 200, loaded.text
    assert loaded.json()["profile"]["instance_fields"]["scale"]["default"] == 1.0
    chosen = _as_a_browser_writes_it(loaded.json())
    assert type(chosen["profile"]["instance_fields"]["scale"]["default"]) is int
    source = {key: chosen["entry"][key] for key in ("id", "sha256")}
    code, body = await _create(client, auth_headers, profile=chosen["profile"], catalog_source=source)
    assert code == 201, body
    assert (await _config(body["id"]))["profile_origin"]["id"] == "acme/heater"


async def test_the_test_data_keeps_an_item_a_negative_index_reads(client, auth_headers, tmp_path):
    """Review #1629: ``samples.-1.power`` reads the last item; the export must keep it, and the check read it."""
    from obs.adapters.http_api import check as check_cli
    from obs.adapters.http_api.adapter import HttpApiAdapterConfig, PollGroup
    from obs.adapters.http_api.render import Context, render_request

    profile = copy.deepcopy(PROFILE)
    profile["capabilities"]["power"]["value"] = "samples.-1.power"
    instance_id = await _instance(client, auth_headers, profile)
    row = await get_db().fetchone("SELECT config FROM adapter_instances WHERE id=?", (instance_id,))
    parsed = HttpApiAdapterConfig(**json.loads(row["config"]))
    capability = parsed.parsed_profile.capabilities["power"]
    fingerprint = render_request(parsed.base_url, parsed.parsed_profile, capability, Context(parsed.resolved_values, {})).fingerprint()
    body = json.dumps({"samples": [{"power": 12}, {"power": 23, "unused": 87}]}).encode()
    await get_db().execute_and_commit(
        "INSERT OR REPLACE INTO http_api_response_cache (instance_id, cache_key, fingerprint, fetched_at, body) VALUES (?, ?, ?, ?, ?)",
        (instance_id, PollGroup("power", capability, {}).key, fingerprint, time.time(), body),
    )
    resp = await client.get(f"{BASE}/{instance_id}/http-api/fixtures", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    fixtures = resp.json()["fixtures"]
    assert [answer["body"] for answer in fixtures["answers"]] == [{"samples": [None, {"power": 23}]}]
    (tmp_path / "profile.json").write_text(json.dumps(profile))
    (tmp_path / "fixtures.json").write_text(json.dumps(fixtures))
    assert check_cli.main([str(tmp_path / "profile.json"), "--fixtures", str(tmp_path / "fixtures.json")]) == 0


async def test_the_export_keeps_the_answer_of_a_poll_due_at_midnight(client, auth_headers, monkeypatch):
    """Review #1629: woken 4 ms before midnight, the poll asked for the new day but stored the old day's time."""
    import asyncio
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock

    from obs.adapters.http_api import adapter as runtime
    from obs.core.event_bus import DataValueEvent
    from tests.adapters.conftest import make_binding

    profile = copy.deepcopy(PROFILE)
    capability = profile["capabilities"]["power"]
    capability["interval_s"] = 3600
    capability["request"]["query"] = {"day": "${date.today}"}
    instance_id = await _instance(client, auth_headers, profile)
    midnight = datetime.fromisoformat("2026-12-26T00:00:00+00:00").timestamp()
    clock = {"now": midnight - 3600}
    days, values = [], []
    done = asyncio.Event()

    def upstream(request):
        days.append(request.url.params["day"])
        return httpx.Response(200, json={"power": int(days[-1][-2:])})

    async def sleep(delay):
        if len(days) == 2:
            done.set()
            await asyncio.Future()
        clock["now"] += delay - 0.004

    async def publish(event):
        if isinstance(event, DataValueEvent):
            values.append(event.value)

    bus = AsyncMock()
    bus.publish.side_effect = publish
    transport = httpx.MockTransport(upstream)
    monkeypatch.setattr(runtime, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(runtime, "build_pinned_url_targets", lambda url, **kw: ([url], {}, {}))
    monkeypatch.setattr(runtime, "_now", lambda: clock["now"])
    monkeypatch.setattr(runtime, "_sleep", sleep)
    monkeypatch.setattr(runtime, "server_timezone", AsyncMock(return_value=UTC))
    adapter = runtime.HttpApiAdapter(bus, await _config(instance_id), instance_id=instance_id)
    await adapter.connect()
    try:
        await adapter.reload_bindings([make_binding({"capability": "power"})])
        await asyncio.wait_for(done.wait(), 5)
    finally:
        await adapter.disconnect()
    assert days == ["2026-12-25", "2026-12-26"] and values == [25, 26]
    assert clock["now"] < midnight

    resp = await client.get(f"{BASE}/{instance_id}/http-api/fixtures", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert [answer["body"] for answer in resp.json()["fixtures"]["answers"]] == [{"power": 26}]
    assert resp.json()["missing"] == []


async def _poll_once(monkeypatch, instance_id, start, upstream):
    """One poll of the instance's binding on ``power`` from *start* on; the values it published."""
    import asyncio
    from datetime import datetime
    from unittest.mock import AsyncMock
    from zoneinfo import ZoneInfo

    from obs.adapters.http_api import adapter as runtime
    from obs.core.event_bus import DataValueEvent
    from tests.adapters.conftest import make_binding

    clock = [datetime.fromisoformat(start).timestamp()]
    values = []
    ready = asyncio.Event()

    def answer(request):
        clock[0] += 2  # the answer arrives two seconds after the request went out
        return upstream(request)

    async def publish(event):
        if isinstance(event, DataValueEvent):
            values.append((event.value, event.quality))

    async def sleep(_delay):
        ready.set()
        await asyncio.Future()

    bus = AsyncMock()
    bus.publish.side_effect = publish
    transport = httpx.MockTransport(answer)
    monkeypatch.setattr(runtime, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(runtime, "build_pinned_url_targets", lambda url, **kw: ([url], {}, {}))
    monkeypatch.setattr(runtime, "_now", lambda: clock[0])
    monkeypatch.setattr(runtime, "_sleep", sleep)
    monkeypatch.setattr(runtime, "server_timezone", AsyncMock(return_value=ZoneInfo("Europe/Zurich")))
    adapter = runtime.HttpApiAdapter(bus, await _config(instance_id), instance_id=instance_id)
    await adapter.connect()
    try:
        await adapter.reload_bindings([make_binding({"capability": "power"})])
        await asyncio.wait_for(ready.wait(), 3)
    finally:
        await adapter.disconnect()
    return values


def _check_file(tmp_path, profile, text):
    """The exit code of the check command on *profile* with the downloaded test data *text*."""
    from obs.adapters.http_api import check

    profile_file, fixtures_file = tmp_path / "profile.json", tmp_path / "fixtures.json"
    profile_file.write_text(json.dumps(profile))
    fixtures_file.write_text(text)
    return check.main([str(profile_file), "--fixtures", str(fixtures_file)])


async def test_the_export_reads_an_answer_for_the_time_the_poll_read_it(client, auth_headers, monkeypatch, tmp_path):
    """Review #1629: sent at 23:59:59 without a date, read at 00:00:01 for the new day, exported for the old one."""
    profile = copy.deepcopy(PROFILE)
    profile["capabilities"]["power"]["value"] = "days.${date.today}"
    instance_id = await _instance(client, auth_headers, profile)
    values = await _poll_once(
        monkeypatch, instance_id, "2026-12-25T23:59:59+01:00", lambda _r: httpx.Response(200, json={"days": {"2026-12-26": 26}})
    )
    assert values == [(26.0, "good")]

    resp = await client.get(f"{BASE}/{instance_id}/http-api/fixtures", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    (answer,) = resp.json()["fixtures"]["answers"]
    assert answer["body"] == {"days": {"2026-12-26": 26}}
    assert "evaluated_at" not in answer  # without a date in the request both times are one
    assert _check_file(tmp_path, profile, resp.json()["text"]) == 0


async def test_the_export_keeps_request_date_and_slot_time_of_a_dated_answer(client, auth_headers, monkeypatch, tmp_path):
    """Review #1629: a request for the 25th, sent at 23:59:59 and answered at 00:00:01, gives the slot after midnight."""
    from datetime import datetime

    profile = copy.deepcopy(PROFILE)
    power = profile["capabilities"]["power"]
    del power["value"]
    power["request"]["query"] = {"date": "${date.today}"}
    power["current_slot"] = {"series": "days.${date.today}", "value": "v", "slot": {"start": "s", "end": "e"}}
    instance_id = await _instance(client, auth_headers, profile)
    midnight = datetime.fromisoformat("2026-12-26T00:00:00+01:00").timestamp()
    dates = []

    def upstream(request):
        dates.append(request.url.params["date"])
        return httpx.Response(200, json={"days": {"2026-12-25": [{"s": midnight, "e": midnight + 3600, "v": 26}]}})

    values = await _poll_once(monkeypatch, instance_id, "2026-12-25T23:59:59+01:00", upstream)
    assert (dates, values) == (["2026-12-25"], [(26.0, "good")])

    resp = await client.get(f"{BASE}/{instance_id}/http-api/fixtures", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    (answer,) = resp.json()["fixtures"]["answers"]
    assert (answer["fetched_at"], answer["evaluated_at"]) == ("2026-12-25T23:59:59+01:00", "2026-12-26T00:00:01+01:00")
    assert _check_file(tmp_path, profile, resp.json()["text"]) == 0


async def test_the_export_reads_a_stored_series_for_the_slot_boundary_that_gave_its_value(client, auth_headers, monkeypatch, tmp_path):
    """Review #1629: the slot begins a minute after the fetch; the poll delivers it at the boundary without a request."""
    import asyncio
    from datetime import datetime
    from unittest.mock import AsyncMock
    from zoneinfo import ZoneInfo

    from obs.adapters.http_api import adapter as runtime
    from obs.core.event_bus import DataValueEvent
    from tests.adapters.conftest import make_binding

    profile = copy.deepcopy(PROFILE)
    power = profile["capabilities"]["power"]
    del power["value"]
    power["interval_s"] = 3600
    power["current_slot"] = {"series": "slots", "value": "v", "slot": {"start": "s", "end": "e"}}
    instance_id = await _instance(client, auth_headers, profile)
    fetched = datetime.fromisoformat("2026-12-25T10:00:00+00:00").timestamp()
    starts_at = fetched + 60
    now = fetched
    values, requests = [], []
    ready = asyncio.Event()

    def upstream(request):
        requests.append(str(request.url))
        return httpx.Response(200, json={"slots": [{"s": starts_at, "e": starts_at + 1800, "v": 26}]})

    async def sleep(delay):
        nonlocal now
        if values and values[-1] == (26.0, "good"):
            ready.set()
            await asyncio.Future()
        now += delay

    async def publish(event):
        if isinstance(event, DataValueEvent):
            values.append((event.value, event.quality))

    bus = AsyncMock()
    bus.publish.side_effect = publish
    transport = httpx.MockTransport(upstream)
    monkeypatch.setattr(runtime, "_client_factory", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(runtime, "build_pinned_url_targets", lambda url, **kw: ([url], {}, {}))
    monkeypatch.setattr(runtime, "_now", lambda: now)
    monkeypatch.setattr(runtime, "_sleep", sleep)
    monkeypatch.setattr(runtime, "server_timezone", AsyncMock(return_value=ZoneInfo("UTC")))
    adapter = runtime.HttpApiAdapter(bus, await _config(instance_id), instance_id=instance_id)
    await adapter.connect()
    try:
        await adapter.reload_bindings([make_binding({"capability": "power"})])
        await asyncio.wait_for(ready.wait(), 3)
        assert (now, len(requests), values[-1]) == (starts_at, 1, (26.0, "good"))

        resp = await client.get(f"{BASE}/{instance_id}/http-api/fixtures", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        (answer,) = resp.json()["fixtures"]["answers"]
        assert (answer["fetched_at"], answer["evaluated_at"]) == ("2026-12-25T10:00:00+00:00", "2026-12-25T10:01:00+00:00")
        assert _check_file(tmp_path, profile, resp.json()["text"]) == 0
    finally:
        await adapter.disconnect()


async def test_the_export_refuses_more_answers_than_the_check_takes(client, auth_headers):
    """Review #1629: 257 polled parameter sets gave a file the check refused as a whole."""
    from obs.adapters.http_api.adapter import HttpApiAdapterConfig, PollGroup
    from obs.adapters.http_api.fixtures import MAX_FIXTURES_ANSWERS
    from obs.adapters.http_api.render import Context, render_request
    from tests.integration.test_http_api_adapter_api import _create_dp

    profile = copy.deepcopy(PROFILE)
    profile["binding_fields"] = {"channel": {"type": "integer", "default": 0}}
    profile["capabilities"]["power"]["request"]["query"] = {"channel": "${binding.channel}"}
    instance_id = await _instance(client, auth_headers, profile)
    dp = await _create_dp(client, auth_headers)
    server_config = HttpApiAdapterConfig(**await _config(instance_id))
    parsed = server_config.parsed_profile
    capability = parsed.capabilities["power"]
    rows = []
    for channel in range(MAX_FIXTURES_ANSWERS + 1):
        params = {"channel": channel}
        binding = await client.post(
            f"/api/v1/datapoints/{dp['id']}/bindings",
            headers=auth_headers,
            json={"adapter_instance_id": instance_id, "direction": "SOURCE", "config": {"capability": "power", "params": params}},
        )
        assert binding.status_code == 201, binding.text
        request = render_request(server_config.base_url, parsed, capability, Context(server_config.resolved_values, params))
        rows.append((instance_id, PollGroup("power", capability, params).key, request.fingerprint(), time.time(), b'{"power": 42}'))
    db = get_db()
    async with db.transaction():
        await db.executemany(
            "INSERT INTO http_api_response_cache (instance_id, cache_key, fingerprint, fetched_at, body) VALUES (?, ?, ?, ?, ?)", rows
        )
    resp = await client.get(f"{BASE}/{instance_id}/http-api/fixtures", headers=auth_headers)
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "fixturesTooManyAnswers"
    assert resp.json()["detail"]["params"] == {"count": MAX_FIXTURES_ANSWERS + 1, "limit": MAX_FIXTURES_ANSWERS}


async def test_the_test_data_file_keeps_an_integer_beyond_2_53_exact(client, auth_headers):
    """Review #1629: the GUI wrote the file from a JavaScript number, which rounds 9007199254740993."""
    count = 9007199254740993
    profile = copy.deepcopy(PROFILE)
    profile["capabilities"]["power"]["data_type"] = "INTEGER"
    profile["objects"]["power"]["data_type"] = "INTEGER"
    instance_id = await _instance(client, auth_headers, profile)
    await _cache(instance_id, json.dumps({"power": count}).encode())
    resp = await client.get(f"{BASE}/{instance_id}/http-api/fixtures", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    text = resp.json()["text"]
    # The file the GUI saves as it is: the counter in its exact digits, and the same test data.
    assert f'"power": {count}' in text
    assert json.loads(text) == resp.json()["fixtures"]
    assert text.endswith("}\n")

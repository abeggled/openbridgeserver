"""HTTP_API adapter through the API (#1615): profile validation, secrets, bindings, support package."""

from __future__ import annotations

import uuid

import pytest

from obs.api.auth import create_access_token

pytestmark = pytest.mark.integration

SECRET = "the-real-key-0815"


def _profile(**changes) -> dict:
    profile = {
        "schema": 1,
        "name": "Demo API",
        "version": "1.0",
        "instance_fields": {"key": {"secret": True}, "site": {"required": False, "default": "home"}},
        "auth": {"type": "api_key", "location": "header", "name": "X-Key", "value": "${instance.key}"},
        "binding_fields": {"relay": {"type": "integer", "options": [1, 2], "default": 1}},
        "capabilities": {
            "price": {"kind": "poll", "request": {"path": "/sites/${instance.site}/price"}, "value": "price", "interval_s": 900},
            "open": {"kind": "command", "request": {"method": "POST", "path": "/relay/${binding.relay}", "body": {"on": "${value}"}}},
        },
    }
    profile.update(changes)
    return profile


async def _create_instance(client, auth_headers, **config) -> dict:
    resp = await client.post(
        "/api/v1/adapters/instances",
        json={
            "adapter_type": "HTTP_API",
            "name": f"HTTP API {uuid.uuid4().hex[:8]}",
            "config": {"base_url": "https://api.example", "profile": _profile(), "values": {"key": SECRET}, **config},
            "enabled": False,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_dp(client, auth_headers) -> dict:
    resp = await client.post("/api/v1/datapoints/", json={"name": f"HttpApi-{uuid.uuid4().hex[:8]}", "data_type": "FLOAT"}, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _non_admin(client, auth_headers) -> tuple[str, dict]:
    username = f"http-api-{uuid.uuid4().hex[:8]}"
    resp = await client.post("/api/v1/auth/users", json={"username": username, "password": "TestPass123!", "is_admin": False}, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return username, {"Authorization": f"Bearer {create_access_token(username)}"}


async def test_the_adapter_type_is_registered(client, auth_headers):
    resp = await client.get("/api/v1/adapters/HTTP_API/schema", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert {"base_url", "profile", "values"} <= set(resp.json()["properties"])


@pytest.mark.parametrize(
    ("change", "fragment"),
    [
        ({"profile": _profile(capabilities={"x": {"kind": "command", "request": {"path": "https://evil.example/"}}})}, "starts with '/'"),
        ({"profile": _profile(auth={"type": "bearer", "token": "literal-token"})}, "secret instance field"),
        ({"values": {}}, "key is required"),
        ({"base_url": "https://user:pw@api.example"}, "instance fields"),
        (
            {"profile": _profile(capabilities={"x": {"kind": "poll", "request": {"path": "/day/${date.today}"}, "interval_s": 900}})},
            "only allowed in query values and value paths",
        ),
    ],
)
async def test_an_invalid_profile_or_instance_is_refused(client, auth_headers, change, fragment):
    resp = await client.post(
        "/api/v1/adapters/instances",
        json={
            "adapter_type": "HTTP_API",
            "name": f"Invalid {uuid.uuid4().hex[:8]}",
            "config": {"base_url": "https://api.example", "profile": _profile(), "values": {"key": SECRET}, **change},
            "enabled": False,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 422, resp.text
    assert fragment in resp.text


async def test_a_time_series_profile_is_saved(client, auth_headers):
    series = {
        "kind": "poll",
        "request": {"path": "/tariffs", "query": {"date": "${date.today}"}},
        "current_slot": {"series": "prices", "value": "feed_in[0].value", "slot": {"start": "start_timestamp", "end": "end_timestamp"}},
        "interval_s": 3600,
    }
    instance = await _create_instance(client, auth_headers, profile=_profile(capabilities={"price": series}))
    assert instance["config"]["profile"]["capabilities"]["price"]["current_slot"]["series"] == "prices"


async def test_secrets_are_redacted_for_delegated_readers_and_kept_on_echo(client, auth_headers):
    instance = await _create_instance(client, auth_headers)
    instance_id = instance["id"]
    assert instance["config"]["values"]["key"] == SECRET  # admins configure the instance
    username, user_headers = await _non_admin(client, auth_headers)
    try:
        state = await client.get(f"/api/v1/authz/principals/user/{username}/grants", headers=auth_headers)
        granted = await client.put(
            f"/api/v1/authz/principals/user/{username}/grants",
            json={"grants": [{"node_type": "adapter_instance", "node_id": instance_id, "role": "operator", "effect": "allow"}]},
            headers={**auth_headers, "If-Match": state.headers["etag"]},
        )
        assert granted.status_code == 200, granted.text
        delegated = await client.get(f"/api/v1/adapters/instances/{instance_id}", headers=user_headers)
        assert delegated.status_code == 200, delegated.text
        assert delegated.json()["config"]["values"] == {"key": "[redacted]"}
        assert SECRET not in delegated.text

        echoed = await client.patch(
            f"/api/v1/adapters/instances/{instance_id}",
            json={"config": {**delegated.json()["config"], "values": {"key": "[redacted]", "site": "office"}}},
            headers=auth_headers,
        )
        assert echoed.status_code == 200, echoed.text
        assert echoed.json()["config"]["values"] == {"key": SECRET, "site": "office"}

        # A profile that no longer calls the field secret does not get the stored secret back.
        unmarked = _profile()
        unmarked["instance_fields"]["key"] = {}
        unmarked["auth"] = {"type": "none"}
        leaked = await client.patch(
            f"/api/v1/adapters/instances/{instance_id}",
            json={"config": {"base_url": "https://api.example", "profile": unmarked, "values": {"key": "[redacted]"}}},
            headers=auth_headers,
        )
        assert leaked.status_code == 200, leaked.text
        assert leaked.json()["config"]["values"]["key"] == "[redacted]"
    finally:
        await client.delete(f"/api/v1/adapters/instances/{instance_id}", headers=auth_headers)
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


async def test_a_config_without_values_passes_redaction(client, auth_headers):
    instance = await _create_instance(client, auth_headers)
    try:
        resp = await client.patch(
            f"/api/v1/adapters/instances/{instance['id']}",
            json={
                "config": {
                    "base_url": "https://api.example",
                    "profile": _profile(
                        instance_fields={}, auth={"type": "none"}, capabilities={"x": {"kind": "command", "request": {"path": "/x"}}}
                    ),
                }
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
    finally:
        await client.delete(f"/api/v1/adapters/instances/{instance['id']}", headers=auth_headers)


@pytest.mark.parametrize(
    ("direction", "config", "fragment"),
    [
        ("SOURCE", {"capability": "missing"}, "no capability"),
        ("DEST", {"capability": "price"}, "direction SOURCE"),
        ("SOURCE", {"capability": "open"}, "direction DEST"),
        ("BOTH", {"capability": "open"}, "direction DEST"),
        ("DEST", {"capability": "open", "params": {"relay": 3}}, "not one of the options"),
        ("DEST", {"capability": "open", "params": {"other": 1}}, "unknown field"),
    ],
)
async def test_a_binding_must_fit_the_profile(client, auth_headers, direction, config, fragment):
    instance = await _create_instance(client, auth_headers)
    dp = await _create_dp(client, auth_headers)
    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": instance["id"], "direction": direction, "config": config},
        headers=auth_headers,
    )
    assert resp.status_code == 422, resp.text
    assert fragment in resp.text


async def test_a_valid_binding_is_created_and_checked_on_update(client, auth_headers):
    instance = await _create_instance(client, auth_headers)
    dp = await _create_dp(client, auth_headers)
    created = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": instance["id"], "direction": "SOURCE", "config": {"capability": "price"}},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    binding_id = created.json()["id"]

    turned = await client.patch(f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}", json={"direction": "DEST"}, headers=auth_headers)
    assert turned.status_code == 422, turned.text
    assert "direction SOURCE" in turned.text

    moved = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}",
        json={"direction": "DEST", "config": {"capability": "open", "params": {"relay": 2}}},
        headers=auth_headers,
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["config"] == {"capability": "open", "params": {"relay": 2}}


async def test_the_support_package_redacts_profile_chosen_secret_names(client, auth_headers):
    instance = await _create_instance(client, auth_headers)
    resp = await client.post("/api/v1/support/package", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    adapter = next(entry for entry in resp.json()["adapters"] if entry["id"] == instance["id"])
    assert adapter["config"]["values"]["key"] == "[REDACTED]"
    assert SECRET not in resp.text


async def test_a_binding_whose_instance_is_gone_cannot_be_updated(client, auth_headers):
    from obs.db.database import get_db

    instance = await _create_instance(client, auth_headers)
    dp = await _create_dp(client, auth_headers)
    created = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": instance["id"], "direction": "SOURCE", "config": {"capability": "price"}},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    binding_id = created.json()["id"]
    db = get_db()
    await db.execute("UPDATE adapter_bindings SET adapter_instance_id=? WHERE id=?", (str(uuid.uuid4()), binding_id))
    await db.commit()
    resp = await client.patch(f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}", json={"enabled": False}, headers=auth_headers)
    assert resp.status_code == 422, resp.text
    assert "HTTP_API adapter instance not found" in resp.text

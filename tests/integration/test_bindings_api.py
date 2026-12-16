"""Integration Tests — Bindings API

Covers:
  GET    /api/v1/datapoints/{dp_id}/bindings             (404 dp, success)
  POST   /api/v1/datapoints/{dp_id}/bindings             (404 dp, 422 invalid instance, success)
  PATCH  /api/v1/datapoints/{dp_id}/bindings/{bid}       (404, success)
  DELETE /api/v1/datapoints/{dp_id}/bindings/{bid}       (404, success)
"""

from __future__ import annotations

import uuid

import pytest

from obs.api.auth import create_access_token

pytestmark = pytest.mark.integration

_MISSING_ID = "00000000-0000-0000-0000-000000000000"


async def _create_dp(client, auth_headers, suffix: str = "") -> dict:
    resp = await client.post(
        "/api/v1/datapoints/",
        json={
            "name": f"BindingsTest-{suffix or uuid.uuid4().hex[:8]}",
            "data_type": "FLOAT",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_instance(client, auth_headers, name: str = "") -> dict:
    resp = await client.post(
        "/api/v1/adapters/instances",
        json={
            "adapter_type": "ANWESENHEITSSIMULATION",
            "name": name or f"BindTest-{uuid.uuid4().hex[:6]}",
            "config": {},
            "enabled": False,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _message_instance_config() -> dict:
    return {
        "providers": {
            "pushover": {
                "enabled": True,
                "api_token": "app-token",
                "targets": {"default": {"user_key": "user-key"}},
            }
        }
    }


async def _create_message_instance(client, auth_headers, name: str = "", config: dict | None = None) -> dict:
    resp = await client.post(
        "/api/v1/adapters/instances",
        json={
            "adapter_type": "MESSAGE",
            "name": name or f"MsgBindTest-{uuid.uuid4().hex[:6]}",
            "config": config or {},
            "enabled": False,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_non_admin_headers(client, auth_headers) -> tuple[str, dict]:
    username = f"bind-user-{uuid.uuid4().hex[:8]}"
    resp = await client.post(
        "/api/v1/auth/users",
        json={"username": username, "password": "TestPass123!", "is_admin": False},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return username, {"Authorization": f"Bearer {create_access_token(username)}"}


# ---------------------------------------------------------------------------
# GET /{dp_id}/bindings
# ---------------------------------------------------------------------------


async def test_list_bindings_requires_auth(client):
    resp = await client.get(f"/api/v1/datapoints/{_MISSING_ID}/bindings")
    assert resp.status_code == 401


async def test_list_bindings_404_for_unknown_dp(client, auth_headers):
    resp = await client.get(f"/api/v1/datapoints/{_MISSING_ID}/bindings", headers=auth_headers)
    assert resp.status_code == 404


async def test_list_bindings_empty_for_new_dp(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    resp = await client.get(f"/api/v1/datapoints/{dp['id']}/bindings", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json() == []


async def test_list_bindings_shows_created_binding(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)

    await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )

    resp = await client.get(f"/api/v1/datapoints/{dp['id']}/bindings", headers=auth_headers)
    assert resp.status_code == 200
    bindings = resp.json()
    assert len(bindings) == 1
    assert bindings[0]["adapter_type"] == "ANWESENHEITSSIMULATION"
    assert bindings[0]["direction"] == "SOURCE"


# ---------------------------------------------------------------------------
# POST /{dp_id}/bindings
# ---------------------------------------------------------------------------


async def test_create_binding_requires_auth(client):
    resp = await client.post(
        f"/api/v1/datapoints/{_MISSING_ID}/bindings",
        json={"adapter_instance_id": _MISSING_ID, "direction": "SOURCE", "config": {}},
    )
    assert resp.status_code == 401


async def test_create_binding_non_admin_forbidden(client, auth_headers):
    username, user_headers = await _create_non_admin_headers(client, auth_headers)
    try:
        resp = await client.post(
            f"/api/v1/datapoints/{_MISSING_ID}/bindings",
            json={"adapter_instance_id": _MISSING_ID, "direction": "SOURCE", "config": {}},
            headers=user_headers,
        )
        assert resp.status_code == 403
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


async def test_create_binding_404_for_unknown_dp(client, auth_headers):
    inst = await _create_instance(client, auth_headers)
    resp = await client.post(
        f"/api/v1/datapoints/{_MISSING_ID}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )
    assert resp.status_code == 404


async def test_create_binding_422_for_unknown_instance(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": _MISSING_ID, "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )
    assert resp.status_code == 422


async def test_create_binding_success(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "DEST", "config": {}},
        headers=auth_headers,
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["adapter_type"] == "ANWESENHEITSSIMULATION"
    assert body["direction"] == "DEST"
    assert body["datapoint_id"] == dp["id"]
    assert body["instance_name"] == inst["name"]


async def test_create_binding_response_shape(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )
    body = resp.json()
    for field in ("id", "datapoint_id", "adapter_type", "direction", "config", "enabled", "created_at", "updated_at"):
        assert field in body, f"missing field: {field}"


async def test_create_binding_with_formula(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {},
            "value_formula": "x * 2",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201
    assert resp.json()["value_formula"] == "x * 2"


async def test_create_disabled_message_binding_allows_no_targets(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_message_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"providers": []},
            "enabled": False,
        },
        headers=auth_headers,
    )

    assert resp.status_code == 201, resp.text
    assert resp.json()["enabled"] is False


async def test_create_message_binding_rejects_unknown_instance_target(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_message_instance(client, auth_headers, config=_message_instance_config())

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"providers": [{"provider": "pushover", "target": "missing"}]},
        },
        headers=auth_headers,
    )

    assert resp.status_code == 422
    assert "MESSAGE target not configured" in resp.text


async def test_create_message_binding_uses_parsed_provider_enabled_flag(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_message_instance(
        client,
        auth_headers,
        config={
            "providers": {
                "pushover": {
                    "enabled": "false",
                    "api_token": "app-token",
                    "targets": {"default": {"user_key": "user-key"}},
                }
            }
        },
    )

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"providers": [{"provider": "pushover", "target": "default"}]},
        },
        headers=auth_headers,
    )

    assert resp.status_code == 422
    assert "MESSAGE provider is disabled" in resp.text


async def test_create_message_binding_rejects_blank_message_body(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_message_instance(client, auth_headers, config=_message_instance_config())

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {
                "message": "   ",
                "providers": [{"provider": "pushover", "target": "default"}],
            },
        },
        headers=auth_headers,
    )

    assert resp.status_code == 422
    assert "message must not be empty" in resp.text


async def test_create_binding_invalid_formula_returns_422(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {},
            "value_formula": "x *** invalid $$",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# PATCH /{dp_id}/bindings/{binding_id}
# ---------------------------------------------------------------------------


async def test_update_binding_requires_auth(client):
    resp = await client.patch(
        f"/api/v1/datapoints/{_MISSING_ID}/bindings/{_MISSING_ID}",
        json={"enabled": False},
    )
    assert resp.status_code == 401


async def test_update_binding_non_admin_forbidden(client, auth_headers):
    username, user_headers = await _create_non_admin_headers(client, auth_headers)
    try:
        resp = await client.patch(
            f"/api/v1/datapoints/{_MISSING_ID}/bindings/{_MISSING_ID}",
            json={"enabled": False},
            headers=user_headers,
        )
        assert resp.status_code == 403
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


async def test_update_binding_404_for_unknown(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    resp = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{_MISSING_ID}",
        json={"enabled": False},
        headers=auth_headers,
    )
    assert resp.status_code == 404


async def test_update_binding_success(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)

    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )
    binding_id = create_resp.json()["id"]

    resp = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}",
        json={"enabled": False, "direction": "BOTH"},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["enabled"] is False
    assert body["direction"] == "BOTH"


async def test_update_disabled_message_binding_allows_no_targets(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_message_instance(client, auth_headers, config=_message_instance_config())
    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"providers": [{"provider": "pushover", "target": "default"}]},
        },
        headers=auth_headers,
    )
    assert create_resp.status_code == 201, create_resp.text

    resp = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{create_resp.json()['id']}",
        json={"enabled": False, "config": {"providers": []}},
        headers=auth_headers,
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is False
    assert resp.json()["config"] == {"providers": []}


async def test_update_binding_formula(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)

    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )
    binding_id = create_resp.json()["id"]

    resp = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}",
        json={"value_formula": "x / 10"},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["value_formula"] == "x / 10"


async def test_update_binding_invalid_formula_returns_422(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)

    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )
    binding_id = create_resp.json()["id"]

    resp = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}",
        json={"value_formula": "x *** invalid $$"},
        headers=auth_headers,
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# DELETE /{dp_id}/bindings/{binding_id}
# ---------------------------------------------------------------------------


async def test_delete_binding_requires_auth(client):
    resp = await client.delete(f"/api/v1/datapoints/{_MISSING_ID}/bindings/{_MISSING_ID}")
    assert resp.status_code == 401


async def test_delete_binding_non_admin_forbidden(client, auth_headers):
    username, user_headers = await _create_non_admin_headers(client, auth_headers)
    try:
        resp = await client.delete(
            f"/api/v1/datapoints/{_MISSING_ID}/bindings/{_MISSING_ID}",
            headers=user_headers,
        )
        assert resp.status_code == 403
    finally:
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)


async def test_delete_binding_404_for_unknown(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    resp = await client.delete(
        f"/api/v1/datapoints/{dp['id']}/bindings/{_MISSING_ID}",
        headers=auth_headers,
    )
    assert resp.status_code == 404


async def test_delete_binding_success(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)

    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )
    binding_id = create_resp.json()["id"]

    resp = await client.delete(
        f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}",
        headers=auth_headers,
    )
    assert resp.status_code == 204

    list_resp = await client.get(f"/api/v1/datapoints/{dp['id']}/bindings", headers=auth_headers)
    ids = [b["id"] for b in list_resp.json()]
    assert binding_id not in ids


# ---------------------------------------------------------------------------
# external_write_enabled must not silently reactivate after a binding that
# cleared it is later removed (Codex review, issue #1169 follow-up)
# ---------------------------------------------------------------------------


async def test_create_binding_clears_stale_external_write_enabled(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    patch_resp = await client.patch(
        f"/api/v1/datapoints/{dp['id']}",
        json={"external_write_enabled": True},
        headers=auth_headers,
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert patch_resp.json()["external_write_enabled"] is True

    inst = await _create_instance(client, auth_headers)
    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )
    assert create_resp.status_code == 201, create_resp.text
    binding_id = create_resp.json()["id"]

    get_resp = await client.get(f"/api/v1/datapoints/{dp['id']}", headers=auth_headers)
    assert get_resp.json()["external_write_enabled"] is False

    delete_resp = await client.delete(
        f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}",
        headers=auth_headers,
    )
    assert delete_resp.status_code == 204

    get_after_delete_resp = await client.get(f"/api/v1/datapoints/{dp['id']}", headers=auth_headers)
    assert get_after_delete_resp.json()["external_write_enabled"] is False


async def test_update_binding_enabling_clears_stale_external_write_enabled(client, auth_headers):
    dp = await _create_dp(client, auth_headers)
    inst = await _create_instance(client, auth_headers)
    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {}, "enabled": False},
        headers=auth_headers,
    )
    assert create_resp.status_code == 201, create_resp.text
    binding_id = create_resp.json()["id"]

    patch_resp = await client.patch(
        f"/api/v1/datapoints/{dp['id']}",
        json={"external_write_enabled": True},
        headers=auth_headers,
    )
    assert patch_resp.status_code == 200, patch_resp.text

    update_resp = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}",
        json={"enabled": True},
        headers=auth_headers,
    )
    assert update_resp.status_code == 200, update_resp.text

    get_resp = await client.get(f"/api/v1/datapoints/{dp['id']}", headers=auth_headers)
    assert get_resp.json()["external_write_enabled"] is False


# ---------------------------------------------------------------------------
# Zeitschaltuhr switching value validation (issue #1008)
# ---------------------------------------------------------------------------


async def _create_typed_dp(client, auth_headers, data_type: str) -> dict:
    resp = await client.post(
        "/api/v1/datapoints/",
        json={"name": f"ZsuValue-{data_type}-{uuid.uuid4().hex[:8]}", "data_type": data_type},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_zsu_instance(client, auth_headers) -> dict:
    resp = await client.post(
        "/api/v1/adapters/instances",
        json={
            "adapter_type": "ZEITSCHALTUHR",
            "name": f"ZsuBindTest-{uuid.uuid4().hex[:6]}",
            "config": {},
            "enabled": False,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.parametrize(
    ("data_type", "value"),
    [
        ("FLOAT", "50"),
        ("FLOAT", "0"),
        ("INTEGER", "1"),
        ("STRING", "on"),
        ("BOOLEAN", "ein"),
        ("DATE", "2026-12-24"),
        ("TIME", "08:00:00"),
        ("DATETIME", "2026-12-24T08:00:00"),
    ],
)
async def test_create_timer_binding_accepts_typed_value(client, auth_headers, data_type, value):
    dp = await _create_typed_dp(client, auth_headers, data_type)
    inst = await _create_zsu_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"timer_type": "daily", "hour": 8, "minute": 0, "value": value},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["config"]["value"] == value


@pytest.mark.parametrize(
    ("data_type", "value"),
    [("BOOLEAN", "50"), ("INTEGER", "abc"), ("FLOAT", "abc"), ("DATE", "1"), ("TIME", "morgens")],
)
async def test_create_timer_binding_rejects_incompatible_value(client, auth_headers, data_type, value):
    dp = await _create_typed_dp(client, auth_headers, data_type)
    inst = await _create_zsu_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"timer_type": "daily", "value": value},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 422, resp.text
    assert data_type in resp.json()["detail"]


async def test_create_timer_binding_without_value_is_accepted(client, auth_headers):
    """The 'add schedule point' flow may post an empty config on an untyped object.

    On a DATE/TIME/DATETIME object it may not any more — the adapter's default "1"
    would be stored and dropped at every firing, so the Visu seeds a type-appropriate
    value instead, see `timerValueDefault()` and the temporal case below.
    """
    dp = await _create_typed_dp(client, auth_headers, "UNKNOWN")
    inst = await _create_zsu_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {}},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text


async def test_create_timer_meta_binding_skips_value_validation(client, auth_headers):
    dp = await _create_typed_dp(client, auth_headers, "BOOLEAN")
    inst = await _create_zsu_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"timer_type": "meta", "meta_type": "holiday_today", "value": "50"},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text


async def test_update_timer_binding_rejects_incompatible_value(client, auth_headers):
    dp = await _create_typed_dp(client, auth_headers, "FLOAT")
    inst = await _create_zsu_instance(client, auth_headers)

    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"timer_type": "daily", "value": "50"},
        },
        headers=auth_headers,
    )
    assert create_resp.status_code == 201, create_resp.text
    binding_id = create_resp.json()["id"]

    bad = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}",
        json={"config": {"timer_type": "daily", "value": "abc"}},
        headers=auth_headers,
    )
    assert bad.status_code == 422, bad.text

    ok = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}",
        json={"config": {"timer_type": "daily", "value": "0"}},
        headers=auth_headers,
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["config"]["value"] == "0"


async def test_update_timer_binding_without_config_skips_value_validation(client, auth_headers):
    dp = await _create_typed_dp(client, auth_headers, "FLOAT")
    inst = await _create_zsu_instance(client, auth_headers)

    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"timer_type": "daily", "value": "50"},
        },
        headers=auth_headers,
    )
    binding_id = create_resp.json()["id"]

    resp = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{binding_id}",
        json={"enabled": False},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("data_type", ["DATE", "TIME", "DATETIME"])
async def test_create_timer_binding_rejects_an_omitted_value_on_a_temporal_object(client, auth_headers, data_type):
    """Codex review on PR #1155 — the adapter's default has to hold too.

    An API client that omits `value` gets the adapter's default "1" at fire time, which
    no temporal object can hold: the schedule point would be accepted here and silently
    dropped whenever it fires.
    """
    dp = await _create_typed_dp(client, auth_headers, data_type)
    inst = await _create_zsu_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"timer_type": "daily"},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 422, resp.text
    assert data_type in resp.json()["detail"]


async def test_create_timer_binding_accepts_an_omitted_value_on_a_numeric_object(client, auth_headers):
    """The default is a valid FLOAT literal, so omitting it stays legal there."""
    dp = await _create_typed_dp(client, auth_headers, "FLOAT")
    inst = await _create_zsu_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"timer_type": "daily"},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text


async def test_update_timer_binding_rejects_dropping_the_value_on_a_temporal_object(client, auth_headers):
    """A config update replaces the stored config, so losing `value` re-applies the default."""
    dp = await _create_typed_dp(client, auth_headers, "DATE")
    inst = await _create_zsu_instance(client, auth_headers)

    create_resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={
            "adapter_instance_id": inst["id"],
            "direction": "SOURCE",
            "config": {"timer_type": "daily", "value": "2026-12-24"},
        },
        headers=auth_headers,
    )
    assert create_resp.status_code == 201, create_resp.text

    resp = await client.patch(
        f"/api/v1/datapoints/{dp['id']}/bindings/{create_resp.json()['id']}",
        json={"config": {"timer_type": "daily"}},
        headers=auth_headers,
    )
    assert resp.status_code == 422, resp.text


async def test_non_timer_binding_value_is_not_validated(client, auth_headers):
    """The value key on a non-ZEITSCHALTUHR adapter must not be type-checked."""
    dp = await _create_typed_dp(client, auth_headers, "BOOLEAN")
    inst = await _create_instance(client, auth_headers)

    resp = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": {"value": "50"}},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text


# ---------------------------------------------------------------------------
# MQTT alias read by an MQTT binding (issue #1556)
# ---------------------------------------------------------------------------


async def _create_mqtt_instance(client, auth_headers, port: int, enabled: bool = False) -> dict:
    """An MQTT adapter instance; on the system broker OBS publishes aliases to with its port."""
    resp = await client.post(
        "/api/v1/adapters/instances",
        json={
            "adapter_type": "MQTT",
            "name": f"AliasLoop-{uuid.uuid4().hex[:6]}",
            "config": {"host": "127.0.0.1", "port": port},
            "enabled": enabled,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _mqtt_binding(client, auth_headers, dp_id, inst_id, topic: str, direction: str = "SOURCE"):
    return await client.post(
        f"/api/v1/datapoints/{dp_id}/bindings",
        json={"adapter_instance_id": inst_id, "direction": direction, "config": {"topic": topic}},
        headers=auth_headers,
    )


def _assert_alias_conflict(resp, alias: str, topic: str, dp: dict) -> None:
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "mqttAliasReadTopic"
    assert (detail["alias"], detail["topic"], detail["datapoint_id"]) == (alias, topic, dp["id"])


async def test_alias_read_by_an_mqtt_binding_is_rejected(client, auth_headers, mosquitto_port):
    topic = f"alias-loop/{uuid.uuid4().hex[:8]}/status"
    reader = await _create_typed_dp(client, auth_headers, "STRING")
    inst = await _create_mqtt_instance(client, auth_headers, mosquitto_port)
    assert (await _mqtt_binding(client, auth_headers, reader["id"], inst["id"], topic)).status_code == 201

    # Own alias = own read topic: the loop of the issue.
    own = await client.patch(f"/api/v1/datapoints/{reader['id']}", json={"mqtt_alias": topic}, headers=auth_headers)
    _assert_alias_conflict(own, topic, topic, reader)

    # Another DataPoint's alias on the read topic overwrites its source.
    created = await client.post(
        "/api/v1/datapoints/",
        json={"name": f"AliasLoop-{uuid.uuid4().hex[:6]}", "data_type": "FLOAT", "mqtt_alias": topic},
        headers=auth_headers,
    )
    _assert_alias_conflict(created, topic, topic, reader)


async def test_alias_on_a_free_topic_is_saved_and_kept(client, auth_headers):
    dp = await _create_typed_dp(client, auth_headers, "STRING")
    alias = f"alias-loop/{uuid.uuid4().hex[:8]}/free"

    first = await client.patch(f"/api/v1/datapoints/{dp['id']}", json={"mqtt_alias": alias}, headers=auth_headers)
    again = await client.patch(f"/api/v1/datapoints/{dp['id']}", json={"mqtt_alias": alias, "unit": "x"}, headers=auth_headers)

    assert first.status_code == 200, first.text
    assert again.status_code == 200, again.text
    assert again.json()["mqtt_alias"] == alias


async def test_mqtt_binding_reading_an_alias_is_rejected(client, auth_headers, mosquitto_port):
    base = f"alias-loop/{uuid.uuid4().hex[:8]}"
    alias = f"{base}/status"
    dp = await _create_typed_dp(client, auth_headers, "STRING")
    assert (await client.patch(f"/api/v1/datapoints/{dp['id']}", json={"mqtt_alias": alias}, headers=auth_headers)).status_code == 200
    inst = await _create_mqtt_instance(client, auth_headers, mosquitto_port)

    _assert_alias_conflict(await _mqtt_binding(client, auth_headers, dp["id"], inst["id"], f"{base}/#"), alias, f"{base}/#", dp)

    # Writing to the alias topic reads nothing back.
    dest = await _mqtt_binding(client, auth_headers, dp["id"], inst["id"], alias, direction="DEST")
    assert dest.status_code == 201, dest.text
    url = f"/api/v1/datapoints/{dp['id']}/bindings/{dest.json()['id']}"
    _assert_alias_conflict(await client.patch(url, json={"direction": "BOTH"}, headers=auth_headers), alias, alias, dp)

    source = await _mqtt_binding(client, auth_headers, dp["id"], inst["id"], f"{base}/other")
    assert source.status_code == 201, source.text
    url = f"/api/v1/datapoints/{dp['id']}/bindings/{source.json()['id']}"
    _assert_alias_conflict(await client.patch(url, json={"config": {"topic": alias}}, headers=auth_headers), alias, alias, dp)
    unrelated = await client.patch(url, json={"enabled": False}, headers=auth_headers)
    assert unrelated.status_code == 200, unrelated.text


async def test_conflicting_mqtt_binding_can_be_disabled_and_is_checked_when_enabled(client, auth_headers, mosquitto_port):
    """Review on PR #1558: the GUI's disable PATCH carries direction and config unchanged."""
    alias = f"alias-loop/{uuid.uuid4().hex[:8]}/status"
    dp = await _create_typed_dp(client, auth_headers, "STRING")
    assert (await client.patch(f"/api/v1/datapoints/{dp['id']}", json={"mqtt_alias": alias}, headers=auth_headers)).status_code == 200
    inst = await _create_mqtt_instance(client, auth_headers, mosquitto_port)
    config = {"topic": alias}

    # A disabled binding reads nothing, so it may be created; the alias is now free to change too.
    created = await client.post(
        f"/api/v1/datapoints/{dp['id']}/bindings",
        json={"adapter_instance_id": inst["id"], "direction": "SOURCE", "config": config, "enabled": False},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    url = f"/api/v1/datapoints/{dp['id']}/bindings/{created.json()['id']}"
    other = f"{alias}/x"
    assert (await client.patch(f"/api/v1/datapoints/{dp['id']}", json={"mqtt_alias": other}, headers=auth_headers)).status_code == 200
    assert (await client.patch(f"/api/v1/datapoints/{dp['id']}", json={"mqtt_alias": alias}, headers=auth_headers)).status_code == 200

    _assert_alias_conflict(await client.patch(url, json={"enabled": True}, headers=auth_headers), alias, alias, dp)
    disabled = await client.patch(url, json={"direction": "SOURCE", "config": config, "enabled": False}, headers=auth_headers)
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["enabled"] is False
    # A change of another field leaves the check out, as long as nothing reads the alias.
    throttled = await client.patch(url, json={"send_throttle_ms": 100}, headers=auth_headers)
    assert throttled.status_code == 200, throttled.text


async def test_mqtt_binding_on_an_independent_broker_may_read_an_alias_topic(client, auth_headers, mosquitto_port):
    alias = f"alias-loop/{uuid.uuid4().hex[:8]}/status"
    dp = await _create_typed_dp(client, auth_headers, "STRING")
    assert (await client.patch(f"/api/v1/datapoints/{dp['id']}", json={"mqtt_alias": alias}, headers=auth_headers)).status_code == 200
    inst = await _create_mqtt_instance(client, auth_headers, mosquitto_port + 1)

    created = await _mqtt_binding(client, auth_headers, dp["id"], inst["id"], alias)
    assert created.status_code == 201, created.text
    url = f"/api/v1/datapoints/{dp['id']}/bindings/{created.json()['id']}"
    edited = await client.patch(url, json={"direction": "SOURCE", "config": {"topic": alias}}, headers=auth_headers)
    assert edited.status_code == 200, edited.text
    other = await client.post(
        "/api/v1/datapoints/",
        json={"name": f"AliasLoop-{uuid.uuid4().hex[:6]}", "data_type": "STRING", "mqtt_alias": alias},
        headers=auth_headers,
    )
    assert other.status_code == 201, other.text


@pytest.mark.asyncio(loop_scope="session")
async def test_alias_topic_on_an_independent_broker_still_delivers_values(client, auth_headers, mosquitto_port):
    """Review on PR #1558: a second Mosquitto carries a topic of the alias's name."""
    import asyncio
    from contextlib import contextmanager

    import aiomqtt

    from tests.integration.conftest import mosquitto_port as broker_fixture

    with contextmanager(broker_fixture.__wrapped__)() as external_port:
        assert external_port != mosquitto_port
        topic = f"alias-loop/{uuid.uuid4().hex[:8]}/status"
        dp = await _create_typed_dp(client, auth_headers, "STRING")
        inst = await _create_mqtt_instance(client, auth_headers, external_port, enabled=True)
        created = await _mqtt_binding(client, auth_headers, dp["id"], inst["id"], topic)
        assert created.status_code == 201, created.text
        alias = await client.patch(f"/api/v1/datapoints/{dp['id']}", json={"mqtt_alias": topic}, headers=auth_headers)
        assert alias.status_code == 200, alias.text

        async with aiomqtt.Client("127.0.0.1", port=external_port) as source:
            await source.publish(topic, "online", retain=True)
            for _ in range(50):
                response = await client.get(f"/api/v1/datapoints/{dp['id']}", headers=auth_headers)
                assert response.status_code == 200, response.text
                if response.json()["value"] == "online":
                    break
                await asyncio.sleep(0.1)
        assert response.json()["value"] == "online", response.text
        await client.delete(f"/api/v1/adapters/instances/{inst['id']}", headers=auth_headers)


async def test_mqtt_instance_moved_to_the_system_broker_is_checked_against_aliases(client, auth_headers, mosquitto_port):
    """Review on PR #1558: a reading binding of another broker must not become an alias read by a broker change."""
    topic = f"alias-loop/{uuid.uuid4().hex[:8]}/status"
    source = await _create_typed_dp(client, auth_headers, "STRING")
    owner = await _create_typed_dp(client, auth_headers, "STRING")
    alias = await client.patch(f"/api/v1/datapoints/{owner['id']}", json={"mqtt_alias": topic}, headers=auth_headers)
    assert alias.status_code == 200, alias.text
    instance = await _create_mqtt_instance(client, auth_headers, mosquitto_port + 1)
    binding = await _mqtt_binding(client, auth_headers, source["id"], instance["id"], topic)
    assert binding.status_code == 201, binding.text
    url = f"/api/v1/adapters/instances/{instance['id']}"
    system = {"host": "127.0.0.1", "port": mosquitto_port}

    _assert_alias_conflict(await client.patch(url, json={"config": system, "enabled": True}, headers=auth_headers), topic, topic, owner)
    _assert_alias_conflict(await client.patch(url, json={"config": system}, headers=auth_headers), topic, topic, owner)
    stored = await client.get(url, headers=auth_headers)
    assert stored.json()["config"]["port"] == mosquitto_port + 1

    # Still on the other broker: renaming and enabling stay possible.
    renamed = await client.patch(url, json={"name": f"AliasLoop-{uuid.uuid4().hex[:6]}", "enabled": True}, headers=auth_headers)
    assert renamed.status_code == 200, renamed.text
    disabled = await client.patch(url, json={"enabled": False}, headers=auth_headers)
    assert disabled.status_code == 200, disabled.text

    # Without an enabled reading binding on the alias the move goes through.
    off = await client.patch(f"/api/v1/datapoints/{source['id']}/bindings/{binding.json()['id']}", json={"enabled": False}, headers=auth_headers)
    assert off.status_code == 200, off.text
    moved = await client.patch(url, json={"config": system}, headers=auth_headers)
    assert moved.status_code == 200, moved.text


async def test_api_keeps_an_acyclic_value_with_a_reused_container(client, auth_headers):
    """Review on PR #1558: [item, item] is served as it is, not as null."""
    from obs.core.event_bus import DataValueEvent
    from obs.core.registry import get_registry

    dp = await _create_typed_dp(client, auth_headers, "UNKNOWN")
    item = {"label": "online"}
    await get_registry().handle_value_event(
        DataValueEvent(datapoint_id=uuid.UUID(dp["id"]), value=[item, item], quality="good", source_adapter="logic")
    )

    response = await client.get(f"/api/v1/datapoints/{dp['id']}", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json()["value"] == [item, item]


async def _create_alias_and_reader(client, auth_headers):
    topic = f"alias-loop/{uuid.uuid4().hex[:8]}/status"
    source = await _create_typed_dp(client, auth_headers, "STRING")
    owner = await _create_typed_dp(client, auth_headers, "STRING")
    alias = await client.patch(f"/api/v1/datapoints/{owner['id']}", json={"mqtt_alias": topic}, headers=auth_headers)
    assert alias.status_code == 200, alias.text
    return topic, source, owner


async def test_gui_can_disable_a_conflicting_mqtt_instance(client, auth_headers, mosquitto_port):
    """Review on PR #1558: the form sends the unchanged broker config along with enabled=false."""
    topic, source, owner = await _create_alias_and_reader(client, auth_headers)
    instance = await _create_mqtt_instance(client, auth_headers, mosquitto_port, enabled=True)
    imported = await client.post(
        "/api/v1/config/import",
        json={
            "obs_version": "5",
            "exported_at": "2026-01-01T00:00:00",
            "datapoints": [],
            "bindings": [
                {
                    "id": str(uuid.uuid4()),
                    "datapoint_id": source["id"],
                    "adapter_type": "MQTT",
                    "adapter_instance_id": instance["id"],
                    "direction": "SOURCE",
                    "config": {"topic": topic},
                    "enabled": True,
                }
            ],
        },
        headers=auth_headers,
    )
    assert imported.status_code == 200 and imported.json()["bindings_created"] == 1, imported.text
    url = f"/api/v1/adapters/instances/{instance['id']}"

    stopped = await client.patch(url, json={"name": instance["name"], "config": instance["config"], "enabled": False}, headers=auth_headers)

    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["enabled"] is False
    # Switching it on again is checked.
    started = await client.patch(url, json={"config": instance["config"], "enabled": True}, headers=auth_headers)
    _assert_alias_conflict(started, topic, topic, owner)


@pytest.mark.asyncio(loop_scope="session")  # the registry lock is bound to the app's loop
async def test_broker_change_and_binding_create_are_serialized(client, auth_headers, mosquitto_port, monkeypatch):
    """Review on PR #1558: a binding created during a broker move is checked against the new broker."""
    import asyncio

    from obs.api.v1 import mqtt_alias

    topic, source, owner = await _create_alias_and_reader(client, auth_headers)
    instance = await _create_mqtt_instance(client, auth_headers, mosquitto_port + 1)
    checked = asyncio.Event()
    resume = asyncio.Event()
    original = mqtt_alias.find_alias_read_by_instance

    async def pause_after_check(db, instance_id, config):
        result = await original(db, instance_id, config)
        checked.set()
        await resume.wait()
        return result

    monkeypatch.setattr(mqtt_alias, "find_alias_read_by_instance", pause_after_check)
    move = asyncio.create_task(
        client.patch(
            f"/api/v1/adapters/instances/{instance['id']}",
            json={"config": {"host": "127.0.0.1", "port": mosquitto_port}},
            headers=auth_headers,
        )
    )
    create = None
    try:
        await asyncio.wait_for(checked.wait(), timeout=3)
        create = asyncio.create_task(_mqtt_binding(client, auth_headers, source["id"], instance["id"], topic))
        done, _ = await asyncio.wait({create}, timeout=0.5)
        # The binding create waits for the lock the broker move holds.
        assert not done
    finally:
        resume.set()
        moved = await move

    created = await create
    assert moved.status_code == 200, moved.text
    _assert_alias_conflict(created, topic, topic, owner)

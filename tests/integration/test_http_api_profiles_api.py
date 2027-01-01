"""Sharing HTTP_API profiles through the API (#1617): export, import, objects, updates, rights."""

from __future__ import annotations

import asyncio
import copy
import sqlite3
import uuid

import pytest

from obs.api.auth import create_access_token
from obs.db.database import get_db

pytestmark = pytest.mark.integration

SECRET = "shelly-token-4711"
BASE = "/api/v1/adapters/instances"


def _profile(**changes) -> dict:
    profile = {
        "schema": 1,
        "name": "Shelly Pro 2",
        "version": "1.0",
        "author": "Beispiel",
        "instance_fields": {"token": {"secret": True}},
        "auth": {"type": "bearer", "token": "${instance.token}"},
        "binding_fields": {"relay": {"type": "integer", "options": [0, 1], "default": 0}},
        "capabilities": {
            "power": {
                "kind": "poll",
                "request": {"path": "/rpc/Switch.GetStatus", "query": {"id": "${binding.relay}"}},
                "value": "apower",
                "interval_s": 60,
            },
            "switch": {
                "kind": "command",
                "request": {"method": "POST", "path": "/rpc/Switch.Set", "body": {"id": "${binding.relay}", "on": "${value}"}},
            },
        },
        "objects": {
            "power_0": {
                "capability": "power",
                "name": "Leistung Kanal 1",
                "data_type": "FLOAT",
                "unit": "W",
                "params": {"relay": 0},
                "value_formula": "x / 1",
            },
            "switch_0": {"capability": "switch", "name": "Relais Kanal 1", "data_type": "BOOLEAN", "params": {"relay": 0}},
        },
    }
    profile.update(changes)
    return profile


async def _instance(client, auth_headers, profile=None, values=None) -> str:
    resp = await client.post(
        f"{BASE}",
        json={
            "adapter_type": "HTTP_API",
            "name": f"Shelly {uuid.uuid4().hex[:8]}",
            "config": {
                "base_url": "https://shelly.example",
                "profile": profile or _profile(),
                "values": {"token": SECRET} if values is None else values,
            },
            "enabled": False,
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _bindings(client, auth_headers, instance_id) -> list[dict]:
    """The instance's bindings in full (direction, formula), sorted by capability."""
    resp = await client.get(f"{BASE}/{instance_id}/bindings", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    full = []
    for entry in resp.json():
        of_dp = await client.get(f"/api/v1/datapoints/{entry['datapoint_id']}/bindings", headers=auth_headers)
        full.append(next(item for item in of_dp.json() if item["id"] == entry["binding_id"]))
    return sorted(full, key=lambda item: item["config"]["capability"])


async def _create_objects(client, headers, instance_id, **body) -> dict:
    resp = await client.post(f"{BASE}/{instance_id}/http-api/objects", json=body, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _status(objects) -> dict:
    return {item["object_id"]: item["status"] for item in objects}


# ── export ───────────────────────────────────────────────────────────────


async def test_the_export_carries_the_profile_and_no_instance_data(client, auth_headers):
    instance_id = await _instance(client, auth_headers)
    resp = await client.get(f"{BASE}/{instance_id}/http-api/profile", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == _profile()
    assert SECRET not in resp.text and "shelly.example" not in resp.text


async def test_the_export_refuses_an_embedded_secret(client, auth_headers):
    instance_id = await _instance(client, auth_headers, profile=_profile(description=f"mein Token ist {SECRET}"))
    resp = await client.get(f"{BASE}/{instance_id}/http-api/profile", headers=auth_headers)
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "secretInProfile"
    assert resp.json()["detail"]["params"] == {"where": "description"}
    assert SECRET not in resp.text


async def test_the_routes_are_only_for_http_api_instances(client, auth_headers):
    resp = await client.post(
        f"{BASE}",
        json={"adapter_type": "WEBHOOK", "name": f"Hook {uuid.uuid4().hex[:8]}", "config": {}, "enabled": False},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    other = resp.json()["id"]
    assert (await client.get(f"{BASE}/{other}/http-api/profile", headers=auth_headers)).status_code == 400
    assert (await client.post(f"{BASE}/{other}/http-api/objects-preview", json={}, headers=auth_headers)).status_code == 400
    missing = str(uuid.uuid4())
    assert (await client.post(f"{BASE}/{missing}/http-api/profile-preview", json={"profile": _profile()}, headers=auth_headers)).status_code == 404


# ── objects ──────────────────────────────────────────────────────────────


async def test_objects_are_created_once_and_a_deleted_one_only_comes_back_on_request(client, auth_headers):
    instance_id = await _instance(client, auth_headers)
    preview = await client.post(f"{BASE}/{instance_id}/http-api/objects-preview", json={}, headers=auth_headers)
    assert preview.status_code == 200, preview.text
    assert [(item["object_id"], item["status"], item["proposed"]) for item in preview.json()["objects"]] == [
        ("power_0", "new", True),
        ("switch_0", "new", True),
    ]

    created = await _create_objects(client, auth_headers, instance_id)
    assert created["created"] == 2 and created["errors"] == []
    assert _status(created["objects"]) == {"power_0": "exists", "switch_0": "exists"}
    bindings = {item["config"]["capability"]: item for item in await _bindings(client, auth_headers, instance_id)}
    assert bindings["power"]["direction"] == "SOURCE" and bindings["power"]["value_formula"] == "x / 1"
    assert bindings["switch"]["direction"] == "DEST"

    # Renamed, disabled, deleted: a new import leaves all of it as the user made it.
    power_dp = bindings["power"]["datapoint_id"]
    assert (await client.patch(f"/api/v1/datapoints/{power_dp}", json={"name": "Mein Zähler"}, headers=auth_headers)).status_code == 200
    switch = bindings["switch"]
    assert (
        await client.patch(f"/api/v1/datapoints/{switch['datapoint_id']}/bindings/{switch['id']}", json={"enabled": False}, headers=auth_headers)
    ).status_code == 200
    assert (await client.delete(f"/api/v1/datapoints/{power_dp}", headers=auth_headers)).status_code == 204

    again = await _create_objects(client, auth_headers, instance_id, objects=["power_0", "switch_0"])
    assert again["created"] == 0
    assert _status(again["objects"]) == {"power_0": "deleted", "switch_0": "exists"}
    remaining = await _bindings(client, auth_headers, instance_id)
    assert [(item["config"]["capability"], item["enabled"]) for item in remaining] == [("switch", False)]

    restored = await _create_objects(client, auth_headers, instance_id, restore_missing=True)
    assert restored["created"] == 1
    assert _status(restored["objects"]) == {"power_0": "exists", "switch_0": "exists"}
    names = {item["config"]["capability"]: item for item in await _bindings(client, auth_headers, instance_id)}
    dp = await client.get(f"/api/v1/datapoints/{names['power']['datapoint_id']}", headers=auth_headers)
    assert dp.json()["name"] == "Leistung Kanal 1"


async def test_restoring_an_object_whose_binding_alone_was_deleted_binds_the_same_datapoint(client, auth_headers):
    """Review #1620: logic and Visu reference the DataPoint, so a restore must not make a second one."""
    instance_id = await _instance(client, auth_headers)
    await _create_objects(client, auth_headers, instance_id, objects=["power_0"])
    (power,) = await _bindings(client, auth_headers, instance_id)
    deleted = await client.delete(f"/api/v1/datapoints/{power['datapoint_id']}/bindings/{power['id']}", headers=auth_headers)
    assert deleted.status_code == 204, deleted.text

    plan = (await client.post(f"{BASE}/{instance_id}/http-api/objects-preview", json={}, headers=auth_headers)).json()
    candidate = next(item for item in plan["objects"] if item["object_id"] == "power_0")
    assert (candidate["status"], candidate["datapoint_id"]) == ("deleted", power["datapoint_id"])

    async def datapoint_count():
        return (await client.get("/api/v1/datapoints/?page_size=1", headers=auth_headers)).json()["total"]

    before = await datapoint_count()
    restored = await _create_objects(client, auth_headers, instance_id, objects=[], restore_missing=True)
    assert restored["created"] == 1 and restored["errors"] == []
    assert await datapoint_count() == before
    (again,) = await _bindings(client, auth_headers, instance_id)
    assert again["datapoint_id"] == power["datapoint_id"]
    assert again["config"] == power["config"] and again["value_formula"] == "x / 1"


async def test_a_restore_onto_a_datapoint_the_binding_refuses_leaves_the_datapoint(client, auth_headers, monkeypatch):
    instance_id = await _instance(client, auth_headers)
    await _create_objects(client, auth_headers, instance_id, objects=["power_0"])
    (power,) = await _bindings(client, auth_headers, instance_id)
    await client.delete(f"/api/v1/datapoints/{power['datapoint_id']}/bindings/{power['id']}", headers=auth_headers)

    from obs.api.v1 import bindings as bindings_api

    async def refuse(*_args, **_kw):
        raise RuntimeError("refused")

    monkeypatch.setattr(bindings_api, "create_binding", refuse)
    restored = await _create_objects(client, auth_headers, instance_id, restore_missing=True)
    assert restored["created"] == 0 and restored["errors"] == ["power_0: refused"]
    assert (await client.get(f"/api/v1/datapoints/{power['datapoint_id']}", headers=auth_headers)).status_code == 200


async def test_parallel_imports_create_every_object_once(client, auth_headers):
    instance_id = await _instance(client, auth_headers)
    results = await asyncio.gather(*(client.post(f"{BASE}/{instance_id}/http-api/objects", json={}, headers=auth_headers) for _ in range(3)))
    assert sorted(result.json()["created"] for result in results) == [0, 0, 2]
    assert len(await _bindings(client, auth_headers, instance_id)) == 2


async def test_a_binding_failure_leaves_no_object_behind(client, auth_headers, monkeypatch):
    from obs.api.v1 import bindings as bindings_api

    instance_id = await _instance(client, auth_headers)

    async def refuse(*args, **kwargs):
        raise RuntimeError("binding refused")

    monkeypatch.setattr(bindings_api, "create_binding", refuse)
    result = await _create_objects(client, auth_headers, instance_id, objects=["power_0"])
    assert result["created"] == 0 and result["errors"] == ["power_0: binding refused"]
    assert _status(result["objects"])["power_0"] == "new"


async def test_an_instance_with_a_broken_profile_has_no_objects(client, auth_headers):
    from obs.db.database import get_db

    instance_id = await _instance(client, auth_headers)
    await get_db().execute_and_commit("UPDATE adapter_instances SET config=? WHERE id=?", ('{"profile": {"schema": 2}}', instance_id))
    resp = await client.post(f"{BASE}/{instance_id}/http-api/objects-preview", json={}, headers=auth_headers)
    assert resp.status_code == 422
    assert (await client.get(f"{BASE}/{instance_id}/http-api/profile", headers=auth_headers)).json()["detail"]["code"] == "invalidProfile"


# ── rights ───────────────────────────────────────────────────────────────


async def _delegate(client, auth_headers, instance_id) -> dict:
    username = f"http-api-{uuid.uuid4().hex[:8]}"
    resp = await client.post("/api/v1/auth/users", json={"username": username, "password": "TestPass123!", "is_admin": False}, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    state = await client.get(f"/api/v1/authz/principals/user/{username}/grants", headers=auth_headers)
    granted = await client.put(
        f"/api/v1/authz/principals/user/{username}/grants",
        json={"grants": [{"node_type": "adapter_instance", "node_id": instance_id, "role": "operator", "effect": "allow"}]},
        headers={**auth_headers, "If-Match": state.headers["etag"]},
    )
    assert granted.status_code == 200, granted.text
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def test_a_delegated_user_creates_objects_but_cannot_change_the_profile(client, auth_headers):
    instance_id = await _instance(client, auth_headers)
    delegate = await _delegate(client, auth_headers, instance_id)
    created = await _create_objects(client, delegate, instance_id)
    assert created["created"] == 2
    exported = await client.get(f"{BASE}/{instance_id}/http-api/profile", headers=delegate)
    assert exported.status_code == 200 and SECRET not in exported.text
    for path, body in (("profile-preview", {"profile": _profile()}), ("profile", {"profile": _profile()})):
        resp = await client.post(f"{BASE}/{instance_id}/http-api/{path}", json=body, headers=delegate)
        assert resp.status_code == 403, resp.text


async def test_a_user_without_a_grant_gets_nothing(client, auth_headers):
    instance_id = await _instance(client, auth_headers)
    other = await _instance(client, auth_headers)
    stranger = await _delegate(client, auth_headers, other)
    assert (await client.post(f"{BASE}/{instance_id}/http-api/objects", json={}, headers=stranger)).status_code == 403
    assert (await client.get(f"{BASE}/{instance_id}/http-api/profile", headers=stranger)).status_code == 404


# ── import and update ────────────────────────────────────────────────────


async def test_importing_a_profile_into_an_instance(client, auth_headers):
    minimal = {
        "schema": 1,
        "name": "Leer",
        "version": "0",
        "capabilities": {"x": {"kind": "poll", "request": {"path": "/x"}, "interval_s": 60}},
    }
    instance_id = await _instance(client, auth_headers, profile=minimal, values={})
    preview = await client.post(f"{BASE}/{instance_id}/http-api/profile-preview", json={"profile": _profile()}, headers=auth_headers)
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["missing_values"] == ["token"]
    assert {item["id"]: item["change"] for item in body["capabilities"]} == {"power": "new", "switch": "new", "x": "removed"}

    without_token = await client.post(f"{BASE}/{instance_id}/http-api/profile", json={"profile": _profile()}, headers=auth_headers)
    assert without_token.status_code == 422 and "token is required" in without_token.text
    # The instance has a profile already: its objects are offered, none is preselected (review #1620)
    assert [(item["object_id"], item["proposed"]) for item in body["objects"]] == [("power_0", False), ("switch_0", False)]
    applied = await client.post(
        f"{BASE}/{instance_id}/http-api/profile",
        json={"profile": _profile(), "values": {"token": SECRET}, "objects": ["power_0", "switch_0"]},
        headers=auth_headers,
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["created"] == 2
    stored = await client.get(f"{BASE}/{instance_id}", headers=auth_headers)
    assert stored.json()["config"]["profile"]["name"] == "Shelly Pro 2"
    assert stored.json()["config"]["values"] == {"token": SECRET}


async def test_an_invalid_profile_is_refused_on_preview_and_import(client, auth_headers):
    instance_id = await _instance(client, auth_headers)
    evil = _profile(capabilities={"x": {"kind": "command", "request": {"path": "https://evil.example/"}}}, objects={})
    for path in ("profile-preview", "profile"):
        resp = await client.post(f"{BASE}/{instance_id}/http-api/{path}", json={"profile": evil}, headers=auth_headers)
        assert resp.status_code == 422 and "starts with '/'" in resp.text


async def test_an_update_offers_new_objects_and_guards_used_capabilities(client, auth_headers):
    instance_id = await _instance(client, auth_headers)
    await _create_objects(client, auth_headers, instance_id)
    update = copy.deepcopy(_profile(version="2.0"))
    del update["capabilities"]["switch"]
    del update["objects"]["switch_0"]
    update["capabilities"]["energy"] = {"kind": "poll", "request": {"path": "/rpc/Switch.GetEnergy"}, "value": "total", "interval_s": 300}
    update["objects"]["energy"] = {"capability": "energy", "name": "Energie", "data_type": "FLOAT"}

    preview = (await client.post(f"{BASE}/{instance_id}/http-api/profile-preview", json={"profile": update}, headers=auth_headers)).json()
    assert preview["previous_version"] == "1.0"
    assert [item["capability"] for item in preview["affected_bindings"]] == ["switch"]
    assert [(item["object_id"], item["status"], item["proposed"]) for item in preview["objects"]] == [
        ("power_0", "exists", False),
        ("energy", "new", False),
    ]

    refused = await client.post(f"{BASE}/{instance_id}/http-api/profile", json={"profile": update}, headers=auth_headers)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "capabilitiesInUse"
    assert [item["capability"] for item in refused.json()["detail"]["bindings"]] == ["switch"]

    applied = await client.post(
        f"{BASE}/{instance_id}/http-api/profile", json={"profile": update, "confirm_removed_capabilities": True}, headers=auth_headers
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["created"] == 0  # new objects are offered, not created
    capabilities = sorted(item["config"]["capability"] for item in await _bindings(client, auth_headers, instance_id))
    assert capabilities == ["power", "switch"]  # the binding on the removed capability stays

    offered = await _create_objects(client, auth_headers, instance_id, objects=["energy"])
    assert offered["created"] == 1


async def test_an_update_without_object_links_creates_nothing_unchosen(client, auth_headers):
    """Review #1620: no object was ever created from version 1; the update to 2 must not create one on its own."""
    instance_id = await _instance(client, auth_headers, profile=_profile(objects={}))
    preview = (
        await client.post(f"{BASE}/{instance_id}/http-api/profile-preview", json={"profile": _profile(version="2.0")}, headers=auth_headers)
    ).json()
    assert [item["proposed"] for item in preview["objects"]] == [False, False]
    applied = await client.post(f"{BASE}/{instance_id}/http-api/profile", json={"profile": _profile(version="2.0")}, headers=auth_headers)
    assert applied.status_code == 200, applied.text
    assert applied.json()["created"] == 0
    assert await _bindings(client, auth_headers, instance_id) == []


async def test_an_update_that_refuses_a_binding_s_parameters_needs_a_confirmation(client, auth_headers):
    """Review #1620: the capability stays, but relay=0 drops out of the options."""
    instance_id = await _instance(client, auth_headers)
    await _create_objects(client, auth_headers, instance_id, objects=["power_0"])
    update = _profile(version="2.0", binding_fields={"relay": {"type": "integer", "options": [1], "default": 1}}, objects={})

    preview = (await client.post(f"{BASE}/{instance_id}/http-api/profile-preview", json={"profile": update}, headers=auth_headers)).json()
    assert [(item["capability"], item["reason"]) for item in preview["affected_bindings"]] == [("power", "params.relay: not one of the options")]
    assert preview["capabilities"][0]["change"] == "unchanged"

    refused = await client.post(f"{BASE}/{instance_id}/http-api/profile", json={"profile": update}, headers=auth_headers)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "capabilitiesInUse"
    applied = await client.post(
        f"{BASE}/{instance_id}/http-api/profile", json={"profile": update, "confirm_removed_capabilities": True}, headers=auth_headers
    )
    assert applied.status_code == 200, applied.text


def _poll_turned_command() -> dict:
    """An update in which ``power`` becomes a command and offers an object to set it."""
    update = _profile(version="2.0")
    update["capabilities"]["power"] = update["capabilities"]["switch"]
    update["objects"] = {"set_power": {"name": "Set power", "capability": "power", "params": {"relay": 0}}}
    return update


async def test_a_source_binding_kept_after_a_direction_change_does_not_block_the_new_object(client, auth_headers):
    """Review #1620: the kept SOURCE binding of the old poll counted as the new DEST object."""
    instance_id = await _instance(client, auth_headers)
    await _create_objects(client, auth_headers, instance_id, objects=["power_0"])
    route = f"{BASE}/{instance_id}/http-api"
    update = _poll_turned_command()

    preview = (await client.post(f"{route}/profile-preview", json={"profile": update}, headers=auth_headers)).json()
    assert [item["capability"] for item in preview["affected_bindings"]] == ["power"]
    assert _status(preview["objects"]) == {"set_power": "new"}
    applied = await client.post(
        f"{route}/profile", json={"profile": update, "confirm_removed_capabilities": True, "objects": ["set_power"]}, headers=auth_headers
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["created"] == 1
    assert sorted(binding["direction"] for binding in await _bindings(client, auth_headers, instance_id)) == ["DEST", "SOURCE"]


async def test_after_a_direction_change_the_objects_route_offers_and_creates_the_new_object(client, auth_headers):
    """The same check where the objects of the stored profile are listed and created later."""
    instance_id = await _instance(client, auth_headers)
    await _create_objects(client, auth_headers, instance_id, objects=["power_0"])
    route = f"{BASE}/{instance_id}/http-api"
    applied = await client.post(
        f"{route}/profile", json={"profile": _poll_turned_command(), "confirm_removed_capabilities": True}, headers=auth_headers
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["created"] == 0  # an update creates nothing unchosen

    plan = (await client.post(f"{route}/objects-preview", json={}, headers=auth_headers)).json()
    assert _status(plan["objects"]) == {"set_power": "new"}
    created = await _create_objects(client, auth_headers, instance_id, objects=["set_power"])
    assert created["created"] == 1
    assert _status(created["objects"]) == {"set_power": "exists"}


async def test_an_enabled_instance_restarts_with_the_new_profile(client, auth_headers):
    instance_id = await _instance(client, auth_headers)
    assert (await client.patch(f"{BASE}/{instance_id}", json={"enabled": True}, headers=auth_headers)).status_code == 200
    applied = await client.post(
        f"{BASE}/{instance_id}/http-api/profile", json={"profile": _profile(version="1.1"), "objects": []}, headers=auth_headers
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["created"] == 0
    from obs.adapters import registry

    instance = registry.get_instance_by_id(instance_id)
    assert instance is not None and instance._cfg.parsed_profile.version == "1.1"
    assert (await client.patch(f"{BASE}/{instance_id}", json={"enabled": False}, headers=auth_headers)).status_code == 200


async def test_round_trip_export_import_on_a_second_instance(client, auth_headers):
    first = await _instance(client, auth_headers)
    await _create_objects(client, auth_headers, first)
    exported = (await client.get(f"{BASE}/{first}/http-api/profile", headers=auth_headers)).json()

    minimal = {"schema": 1, "name": "Neu", "version": "0", "capabilities": {"x": {"kind": "poll", "request": {"path": "/x"}, "interval_s": 60}}}
    second = await _instance(client, auth_headers, profile=minimal, values={})
    applied = await client.post(
        f"{BASE}/{second}/http-api/profile",
        json={"profile": exported, "values": {"token": "other-token"}, "objects": ["power_0", "switch_0"]},
        headers=auth_headers,
    )
    assert applied.status_code == 200, applied.text

    def shape(bindings):
        return sorted((item["config"]["capability"], item["config"]["params"], item["direction"], item["value_formula"]) for item in bindings)

    assert shape(await _bindings(client, auth_headers, second)) == shape(await _bindings(client, auth_headers, first))
    again = (await client.get(f"{BASE}/{second}/http-api/profile", headers=auth_headers)).json()
    assert again == exported


# ── review #1620, round 4 ─────────────────────────────────────────────────


async def test_two_objects_on_one_request_can_be_created_one_after_the_other(client, auth_headers):
    """Once W was created, its binding counted as kW too, and kW could not be created any more."""
    profile = _profile()
    power = profile["objects"]["power_0"]
    profile["objects"] = {
        "watts": {**power, "name": "Leistung W", "unit": "W", "value_formula": "x"},
        "kilowatts": {**power, "name": "Leistung kW", "unit": "kW", "value_formula": "x / 1000"},
    }
    instance_id = await _instance(client, auth_headers, profile=profile)
    first = await _create_objects(client, auth_headers, instance_id, objects=["watts"])
    status = {item["object_id"]: item["status"] for item in first["objects"]}
    second = await _create_objects(client, auth_headers, instance_id, objects=["kilowatts"])
    assert (first["created"], status["kilowatts"], second["created"]) == (1, "new", 1)
    assert len(await _bindings(client, auth_headers, instance_id)) == 2


async def test_an_object_whose_link_cannot_be_stored_is_not_counted(client, auth_headers, monkeypatch):
    instance_id = await _instance(client, auth_headers)
    db = get_db()
    execute = db.execute_and_commit

    async def write(sql, parameters=()):
        if sql.lstrip().startswith("INSERT INTO http_api_profile_objects"):
            raise sqlite3.OperationalError("simulated write failure")
        return await execute(sql, parameters)

    with monkeypatch.context() as patch:
        patch.setattr(db, "execute_and_commit", write)
        result = await _create_objects(client, auth_headers, instance_id, objects=["power_0"])
    assert (result["created"], result["errors"]) == (0, ["power_0: simulated write failure"])
    assert await _bindings(client, auth_headers, instance_id) == []


async def test_a_restore_whose_link_cannot_be_stored_takes_its_binding_back(client, auth_headers, monkeypatch):
    instance_id = await _instance(client, auth_headers)
    await _create_objects(client, auth_headers, instance_id, objects=["power_0"])
    (power,) = await _bindings(client, auth_headers, instance_id)
    deleted = await client.delete(f"/api/v1/datapoints/{power['datapoint_id']}/bindings/{power['id']}", headers=auth_headers)
    assert deleted.status_code == 204, deleted.text
    db = get_db()
    execute = db.execute_and_commit

    async def write(sql, parameters=()):
        if sql.lstrip().startswith("INSERT INTO http_api_profile_objects"):
            raise sqlite3.OperationalError("simulated write failure")
        return await execute(sql, parameters)

    with monkeypatch.context() as patch:
        patch.setattr(db, "execute_and_commit", write)
        result = await _create_objects(client, auth_headers, instance_id, objects=[], restore_missing=True)
    assert (result["created"], result["errors"]) == (0, ["power_0: simulated write failure"])
    # The DataPoint was there before and stays; the binding the restore made goes again.
    assert await _bindings(client, auth_headers, instance_id) == []
    assert (await client.get(f"/api/v1/datapoints/{power['datapoint_id']}", headers=auth_headers)).status_code == 200


async def test_a_restore_that_cannot_take_its_binding_back_still_reports_the_error(client, auth_headers, monkeypatch, caplog):
    instance_id = await _instance(client, auth_headers)
    await _create_objects(client, auth_headers, instance_id, objects=["power_0"])
    (power,) = await _bindings(client, auth_headers, instance_id)
    await client.delete(f"/api/v1/datapoints/{power['datapoint_id']}/bindings/{power['id']}", headers=auth_headers)
    db = get_db()
    execute = db.execute_and_commit

    async def write(sql, parameters=()):
        if sql.lstrip().startswith(("INSERT INTO http_api_profile_objects", "DELETE FROM adapter_bindings")):
            raise sqlite3.OperationalError("simulated write failure")
        return await execute(sql, parameters)

    with monkeypatch.context() as patch:
        patch.setattr(db, "execute_and_commit", write)
        result = await _create_objects(client, auth_headers, instance_id, objects=[], restore_missing=True)
    assert (result["created"], result["errors"]) == (0, ["power_0: simulated write failure"])
    assert "konnte nicht entfernt werden" in caplog.text

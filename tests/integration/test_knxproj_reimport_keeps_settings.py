"""A repeated .knxproj import keeps what was set by hand (#1313).

- The binding config is merged: only ``group_address`` and ``dpt_id`` come from the project.
- ``direction`` applies to new bindings only, names are taken over only on request.
- Data type and unit follow only a changed DPT.
- A group address used only as the state GA of a binding gets no DataPoint of its own.
"""

from __future__ import annotations

import uuid

import pytest

from obs.adapters.knx.group_address import normalize_ga
from tests.knxproj_style_variants import knxproj_with_datapoint_types

pytestmark = pytest.mark.integration

DIMMER = 6401  # DPST-5-1 in the demo project
TEMPERATURE = 4353  # DPST-9-1
STATE_GA = "31/7/250"
HAND_CONFIG = {"state_group_address": STATE_GA, "respond_to_read": True, "read_interval_s": 600}


def _ga(raw: int) -> str:
    return normalize_ga(str(raw))


@pytest.fixture
async def knx_instance(client, auth_headers):
    resp = await client.post(
        "/api/v1/adapters/instances",
        json={"adapter_type": "KNX", "name": f"KnxReimport-{uuid.uuid4().hex[:8]}", "config": {}, "enabled": False},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    instance = resp.json()
    yield instance
    resp = await client.delete(f"/api/v1/adapters/instances/{instance['id']}", headers=auth_headers)
    assert resp.status_code == 204, resp.text


async def _import(client, auth_headers, instance: dict, datapoint_types: dict[int, str | None] | None = None, **params) -> dict:
    resp = await client.post(
        "/api/v1/knxproj/import",
        files={"file": ("demo.knxproj", knxproj_with_datapoint_types(datapoint_types or {}), "application/octet-stream")},
        params={"adapter_name": instance["name"], "direction": "SOURCE", **params},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _bindings(client, auth_headers, instance: dict) -> dict[str, dict]:
    resp = await client.get(f"/api/v1/adapters/instances/{instance['id']}/bindings", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    return {entry["config"]["group_address"]: entry for entry in resp.json()}


async def _binding(client, auth_headers, instance: dict, raw: int) -> dict:
    """The complete binding (direction, formula, ...), which the instance's list leaves out."""
    entry = (await _bindings(client, auth_headers, instance))[_ga(raw)]
    resp = await client.get(f"/api/v1/datapoints/{entry['datapoint_id']}/bindings", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    return next(binding for binding in resp.json() if binding["id"] == entry["binding_id"])


async def _datapoint(client, auth_headers, dp_id: str) -> dict:
    resp = await client.get(f"/api/v1/datapoints/{dp_id}", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _edit_by_hand(client, auth_headers, entry: dict, *, name: str = "By hand", unit: str = "hand", **binding) -> None:
    dp_id = entry["datapoint_id"]
    resp = await client.patch(f"/api/v1/datapoints/{dp_id}", json={"name": name, "unit": unit}, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    resp = await client.patch(
        f"/api/v1/datapoints/{dp_id}/bindings/{entry['binding_id']}",
        json={"config": {**entry["config"], **HAND_CONFIG}, "direction": "BOTH", **binding},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text


async def test_reimport_keeps_hand_made_settings(client, auth_headers, knx_instance):
    await _import(client, auth_headers, knx_instance)
    entry = (await _bindings(client, auth_headers, knx_instance))[_ga(DIMMER)]
    await _edit_by_hand(client, auth_headers, entry, value_formula="x * 2")
    before = await _binding(client, auth_headers, knx_instance, DIMMER)
    datapoint_before = await _datapoint(client, auth_headers, entry["datapoint_id"])

    result = await _import(client, auth_headers, knx_instance)

    assert result["created"] == 0
    after = await _binding(client, auth_headers, knx_instance, DIMMER)
    assert {**after, "updated_at": None} == {**before, "updated_at": None}
    assert after["value_formula"] == "x * 2"
    assert after["direction"] == "BOTH"
    assert HAND_CONFIG.items() <= after["config"].items()
    datapoint = await _datapoint(client, auth_headers, entry["datapoint_id"])
    assert (datapoint["name"], datapoint["unit"]) == ("By hand", "hand")
    assert datapoint["data_type"] == datapoint_before["data_type"]


async def test_reimport_takes_over_names_on_request_only(client, auth_headers, knx_instance):
    await _import(client, auth_headers, knx_instance)
    entry = (await _bindings(client, auth_headers, knx_instance))[_ga(DIMMER)]
    project_name = (await _datapoint(client, auth_headers, entry["datapoint_id"]))["name"]
    await _edit_by_hand(client, auth_headers, entry)

    await _import(client, auth_headers, knx_instance, update_names=True)

    datapoint = await _datapoint(client, auth_headers, entry["datapoint_id"])
    assert (datapoint["name"], datapoint["unit"]) == (project_name, "hand")


async def test_changed_dpt_updates_type_and_unit_but_nothing_else(client, auth_headers, knx_instance):
    await _import(client, auth_headers, knx_instance)
    entry = (await _bindings(client, auth_headers, knx_instance))[_ga(DIMMER)]
    await _edit_by_hand(client, auth_headers, entry)

    await _import(client, auth_headers, knx_instance, {DIMMER: "DPST-9-1"})

    after = await _binding(client, auth_headers, knx_instance, DIMMER)
    assert after["config"]["dpt_id"] == "DPT9.001"
    assert HAND_CONFIG.items() <= after["config"].items()
    assert after["direction"] == "BOTH"
    datapoint = await _datapoint(client, auth_headers, entry["datapoint_id"])
    assert (datapoint["name"], datapoint["data_type"], datapoint["unit"]) == ("By hand", "FLOAT", "°C")


async def test_project_without_dpt_keeps_the_stored_one(client, auth_headers, knx_instance):
    await _import(client, auth_headers, knx_instance)
    entry = (await _bindings(client, auth_headers, knx_instance))[_ga(TEMPERATURE)]

    await _import(client, auth_headers, knx_instance, {TEMPERATURE: None})

    after = (await _bindings(client, auth_headers, knx_instance))[_ga(TEMPERATURE)]
    assert after["config"]["dpt_id"] == "DPT9.001"
    datapoint = await _datapoint(client, auth_headers, entry["datapoint_id"])
    assert (datapoint["data_type"], datapoint["unit"]) == ("FLOAT", "°C")


async def test_direction_of_the_import_applies_to_new_bindings_only(client, auth_headers, knx_instance):
    await _import(client, auth_headers, knx_instance)
    bindings = await _bindings(client, auth_headers, knx_instance)
    resp = await client.delete(f"/api/v1/datapoints/{bindings[_ga(DIMMER)]['datapoint_id']}", headers=auth_headers)
    assert resp.status_code == 204, resp.text

    result = await _import(client, auth_headers, knx_instance, direction="DEST")

    assert result["created"] == 1
    assert (await _binding(client, auth_headers, knx_instance, DIMMER))["direction"] == "DEST"
    assert (await _binding(client, auth_headers, knx_instance, TEMPERATURE))["direction"] == "SOURCE"


async def test_reimport_does_not_recreate_the_datapoint_of_a_state_ga(client, auth_headers, knx_instance):
    await _import(client, auth_headers, knx_instance)
    bindings = await _bindings(client, auth_headers, knx_instance)
    main, feedback = bindings[_ga(DIMMER)], bindings[_ga(TEMPERATURE)]
    config = {**main["config"], "state_group_address": _ga(TEMPERATURE)}
    resp = await client.patch(
        f"/api/v1/datapoints/{main['datapoint_id']}/bindings/{main['binding_id']}",
        json={"config": config, "direction": "DEST"},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text

    # As long as the state GA has a DataPoint of its own, that one is updated as usual.
    result = await _import(client, auth_headers, knx_instance)
    assert (result["created"], result["skipped_state"]) == (0, 0)

    resp = await client.delete(f"/api/v1/datapoints/{feedback['datapoint_id']}", headers=auth_headers)
    assert resp.status_code == 204, resp.text
    result = await _import(client, auth_headers, knx_instance)

    assert (result["created"], result["skipped_state"]) == (0, 1)
    after = await _bindings(client, auth_headers, knx_instance)
    assert _ga(TEMPERATURE) not in after
    assert after[_ga(DIMMER)]["config"] == config


@pytest.mark.parametrize(("hand_unit", "unit"), [(None, "°C"), ("K", "K")])
async def test_reimport_fills_in_a_data_type_that_was_unknown(hand_unit, unit, client, auth_headers, knx_instance):
    """A DPT OBS did not know at the first import: the type is filled in, a unit set by hand stays."""
    from obs.api.v1.knxproj import get_db

    await _import(client, auth_headers, knx_instance)
    entry = (await _bindings(client, auth_headers, knx_instance))[_ga(TEMPERATURE)]
    await get_db().execute_and_commit(
        "UPDATE datapoints SET data_type='UNKNOWN', unit=? WHERE id=?",
        (hand_unit, entry["datapoint_id"]),
    )

    await _import(client, auth_headers, knx_instance)

    datapoint = await _datapoint(client, auth_headers, entry["datapoint_id"])
    assert (datapoint["data_type"], datapoint["unit"]) == ("FLOAT", unit)


@pytest.mark.parametrize(
    ("changed", "expected"),
    [(TEMPERATURE, ("BOOLEAN", None)), (DIMMER, ("FLOAT", "°C"))],
    ids=["main-binding", "other-binding"],
)
async def test_type_follows_the_binding_it_came_from(changed, expected, client, auth_headers, knx_instance):
    """Two GAs on one DataPoint (FLOAT, °C from the temperature): only the DPT of that one decides."""
    await _import(client, auth_headers, knx_instance)
    bindings = await _bindings(client, auth_headers, knx_instance)
    first, second = bindings[_ga(TEMPERATURE)], bindings[_ga(DIMMER)]
    resp = await client.delete(f"/api/v1/datapoints/{second['datapoint_id']}", headers=auth_headers)
    assert resp.status_code == 204, resp.text
    resp = await client.post(
        f"/api/v1/datapoints/{first['datapoint_id']}/bindings",
        json={"adapter_instance_id": knx_instance["id"], "direction": "SOURCE", "config": second["config"]},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text

    await _import(client, auth_headers, knx_instance, {changed: "DPST-1-1"})

    assert (await _bindings(client, auth_headers, knx_instance))[_ga(changed)]["config"]["dpt_id"] == "DPT1.001"
    datapoint = await _datapoint(client, auth_headers, first["datapoint_id"])
    assert (datapoint["data_type"], datapoint["unit"]) == expected


async def test_edits_saved_while_the_import_runs_survive(client, auth_headers, knx_instance, monkeypatch):
    from obs.db.database import Database

    await _import(client, auth_headers, knx_instance)
    entry = (await _bindings(client, auth_headers, knx_instance))[_ga(DIMMER)]
    fetchall = Database.fetchall
    edited = []

    async def edit_after_read(self, sql, params=()):
        rows = await fetchall(self, sql, params)
        if "LEFT JOIN datapoints dp" in sql and params == (knx_instance["id"],) and not edited:
            edited.append(True)
            await self.execute_and_commit("UPDATE datapoints SET name='Meanwhile' WHERE id=?", (entry["datapoint_id"],))
            await self.execute_and_commit(
                "UPDATE adapter_bindings SET config=json_set(config, '$.respond_to_read', json('true')) WHERE id=?",
                (entry["binding_id"],),
            )
        return rows

    monkeypatch.setattr(Database, "fetchall", edit_after_read)
    await _import(client, auth_headers, knx_instance, {DIMMER: "DPST-9-1"})

    assert edited
    config = (await _binding(client, auth_headers, knx_instance, DIMMER))["config"]
    assert (config["dpt_id"], config["respond_to_read"]) == ("DPT9.001", True)
    assert (await _datapoint(client, auth_headers, entry["datapoint_id"]))["name"] == "Meanwhile"


async def test_changed_dpt_reaches_every_binding_on_the_address(client, auth_headers, knx_instance):
    """Separate read and write bindings on one GA: both get the new DPT, the DataPoint its type."""
    await _import(client, auth_headers, knx_instance)
    first = (await _bindings(client, auth_headers, knx_instance))[_ga(TEMPERATURE)]
    url = f"/api/v1/datapoints/{first['datapoint_id']}/bindings"
    resp = await client.post(
        url,
        json={"adapter_instance_id": knx_instance["id"], "direction": "DEST", "config": first["config"]},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text

    await _import(client, auth_headers, knx_instance, {TEMPERATURE: "DPST-1-1"})

    bindings = (await client.get(url, headers=auth_headers)).json()
    assert {(b["direction"], b["config"]["dpt_id"]) for b in bindings} == {("SOURCE", "DPT1.001"), ("DEST", "DPT1.001")}
    datapoint = await _datapoint(client, auth_headers, first["datapoint_id"])
    assert (datapoint["data_type"], datapoint["unit"]) == ("BOOLEAN", None)


async def test_reimport_keeps_a_deliberately_different_dpt_beside_the_one_of_the_project(client, auth_headers, knx_instance):
    """A second DataPoint reads the raw value of the same GA; one without a DPT still gets the project's."""
    await _import(client, auth_headers, knx_instance)
    config = (await _bindings(client, auth_headers, knx_instance))[_ga(DIMMER)]["config"]
    urls = {}
    for dpt in ("DPT5.010", None):
        resp = await client.post(
            "/api/v1/datapoints/",
            json={"name": f"Second-{uuid.uuid4().hex[:6]}", "data_type": "INTEGER"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        urls[dpt] = f"/api/v1/datapoints/{resp.json()['id']}"
        resp = await client.post(
            f"{urls[dpt]}/bindings",
            json={
                "adapter_instance_id": knx_instance["id"],
                "direction": "SOURCE",
                "config": {"group_address": config["group_address"], **({"dpt_id": dpt} if dpt else {})},
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text

    await _import(client, auth_headers, knx_instance)

    stored = {dpt: (await client.get(f"{url}/bindings", headers=auth_headers)).json()[0]["config"]["dpt_id"] for dpt, url in urls.items()}
    raw = (await client.get(urls["DPT5.010"], headers=auth_headers)).json()
    for url in urls.values():
        resp = await client.delete(url, headers=auth_headers)
        assert resp.status_code == 204, resp.text
    assert stored == {"DPT5.010": "DPT5.010", None: "DPT5.001"}
    assert (raw["data_type"], raw["unit"]) == ("INTEGER", None)


async def test_dpt_corrected_in_the_project_reaches_the_binding_beside_one_that_has_it(client, auth_headers, knx_instance):
    await _import(client, auth_headers, knx_instance)
    first = (await _bindings(client, auth_headers, knx_instance))[_ga(DIMMER)]
    url = f"/api/v1/datapoints/{first['datapoint_id']}/bindings"
    resp = await client.post(
        url,
        json={"adapter_instance_id": knx_instance["id"], "direction": "DEST", "config": {**first["config"], "dpt_id": "DPT5.010"}},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text

    await _import(client, auth_headers, knx_instance, {DIMMER: "DPST-5-10"})

    bindings = (await client.get(url, headers=auth_headers)).json()
    assert [binding["config"]["dpt_id"] for binding in bindings] == ["DPT5.010", "DPT5.010"]


async def test_catalog_import_in_between_does_not_count_as_the_previous_import(client, auth_headers, knx_instance):
    """Another DPT uploaded as catalog only: the unchanged project must not replace the DPT set by hand."""
    await _import(client, auth_headers, knx_instance)
    first = (await _bindings(client, auth_headers, knx_instance))[_ga(DIMMER)]
    url = f"/api/v1/datapoints/{first['datapoint_id']}/bindings"
    resp = await client.post(
        url,
        json={"adapter_instance_id": knx_instance["id"], "direction": "DEST", "config": {**first["config"], "dpt_id": "DPT5.010"}},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    resp = await client.post(
        "/api/v1/knxproj/import",
        files={"file": ("demo.knxproj", knxproj_with_datapoint_types({DIMMER: "DPST-5-10"}), "application/octet-stream")},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text

    await _import(client, auth_headers, knx_instance)

    bindings = (await client.get(url, headers=auth_headers)).json()
    assert {(b["direction"], b["config"]["dpt_id"]) for b in bindings} == {("SOURCE", "DPT5.001"), ("DEST", "DPT5.010")}

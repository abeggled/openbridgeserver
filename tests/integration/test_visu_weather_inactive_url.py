"""Integration — die gemerkte OpenWeatherMap-URL bleibt beim Editor (#982).

Ein Wetter-Widget auf Open-Meteo/MeteoSwiss speichert die frühere
OpenWeatherMap-URL samt API-Key in ``openweathermap_url``. Anzeige-Antworten
(öffentliche Seite, eingebettetes Widget, Export ohne Bearbeitungsrecht) enthalten
das Feld nicht; der Editor sieht es, und ein Speichern ohne das Feld behält es.
"""

from __future__ import annotations

import uuid

import pytest

pytestmark = pytest.mark.integration

OWM = "https://api.openweathermap.org/data/3.0/onecall?lat=47&lon=8&appid=DUMMYKEY"
METEO = "https://api.open-meteo.com/v1/forecast?latitude=47&longitude=8"


def _weather_widget(widget_id: str, *, name: str = "Weather", with_owm: bool = True) -> dict:
    config: dict = {"provider": "open-meteo", "url": METEO, "latitude": 47, "longitude": 8}
    if with_owm:
        config["openweathermap_url"] = OWM
    return {
        "id": widget_id,
        "name": name,
        "type": "Wetter",
        "datapoint_id": None,
        "status_datapoint_id": None,
        "x": 0,
        "y": 0,
        "w": 6,
        "h": 5,
        "config": config,
    }


async def _create_page(client, auth_headers, *, access: str, widgets: list[dict]) -> str:
    resp = await client.post(
        "/api/v1/visu/nodes",
        json={"name": f"weather-{uuid.uuid4().hex[:8]}", "type": "PAGE", "order": 999, "access": access},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    page_id = resp.json()["id"]
    save = await client.put(f"/api/v1/visu/pages/{page_id}", json={"widgets": widgets}, headers=auth_headers)
    assert save.status_code == 204, save.text
    return page_id


async def _non_admin_headers(client, auth_headers) -> dict:
    username = f"viewer-{uuid.uuid4().hex[:8]}"
    resp = await client.post(
        "/api/v1/auth/users",
        json={"username": username, "password": "Viewer-pass-1234", "is_admin": False, "mqtt_enabled": False},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    from obs.api.auth import create_access_token

    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def test_public_page_hides_the_inactive_url_and_editor_sees_it(client, auth_headers):
    widget_id = str(uuid.uuid4())
    page_id = await _create_page(client, auth_headers, access="public", widgets=[_weather_widget(widget_id)])
    try:
        public = await client.get(f"/api/v1/visu/pages/{page_id}")
        assert public.status_code == 200, public.text
        assert "DUMMYKEY" not in public.text
        assert public.json()["widgets"][0]["config"]["url"] == METEO

        viewer = await client.get(f"/api/v1/visu/pages/{page_id}", headers=await _non_admin_headers(client, auth_headers))
        assert viewer.status_code == 200, viewer.text
        assert "DUMMYKEY" not in viewer.text

        editor = await client.get(f"/api/v1/visu/pages/{page_id}", headers=auth_headers)
        assert editor.status_code == 200, editor.text
        assert editor.json()["widgets"][0]["config"]["openweathermap_url"] == OWM
    finally:
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)


async def test_saving_without_the_field_keeps_the_stored_url(client, auth_headers):
    widget_id = str(uuid.uuid4())
    page_id = await _create_page(client, auth_headers, access="public", widgets=[_weather_widget(widget_id)])
    try:
        save = await client.put(
            f"/api/v1/visu/pages/{page_id}",
            json={"widgets": [_weather_widget(widget_id, with_owm=False)]},
            headers=auth_headers,
        )
        assert save.status_code == 204, save.text

        editor = await client.get(f"/api/v1/visu/pages/{page_id}", headers=auth_headers)
        assert editor.json()["widgets"][0]["config"]["openweathermap_url"] == OWM
    finally:
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)


async def test_embedded_widget_hides_the_inactive_url(client, auth_headers):
    source_id = await _create_page(client, auth_headers, access="public", widgets=[_weather_widget(str(uuid.uuid4()), name="Outdoor")])
    try:
        for headers in ({}, auth_headers):
            resp = await client.get(f"/api/v1/visu/widget-ref/{source_id}", headers=headers)
            assert resp.status_code == 200, resp.text
            assert "DUMMYKEY" not in resp.text
            assert resp.json()[0]["config"]["url"] == METEO
    finally:
        await client.delete(f"/api/v1/visu/nodes/{source_id}", headers=auth_headers)


async def test_export_hides_the_inactive_url_from_readers_only(client, auth_headers):
    page_id = await _create_page(client, auth_headers, access="public", widgets=[_weather_widget(str(uuid.uuid4()))])
    try:
        reader = await client.get(f"/api/v1/visu/nodes/{page_id}/export", headers=await _non_admin_headers(client, auth_headers))
        assert reader.status_code == 200, reader.text
        assert "DUMMYKEY" not in reader.text

        admin = await client.get(f"/api/v1/visu/nodes/{page_id}/export", headers=auth_headers)
        assert admin.status_code == 200, admin.text
        assert "DUMMYKEY" in admin.text
    finally:
        await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)


async def _copy(client, headers, page_id: str, parent_id: str) -> dict:
    resp = await client.post(
        f"/api/v1/visu/nodes/{page_id}/copy",
        json={"target_parent_id": parent_id, "new_name": f"copy-{uuid.uuid4().hex[:8]}"},
        headers=headers,
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


async def test_delegated_copy_hides_the_inactive_url_from_readers_only(client, auth_headers):
    """Wer die Quellseite nur lesen darf, bekommt die gemerkte URL auch nicht über eine Kopie."""
    page_id = await _create_page(client, auth_headers, access="public", widgets=[_weather_widget(str(uuid.uuid4()))])
    target = await client.post(
        "/api/v1/visu/nodes",
        json={"name": f"target-{uuid.uuid4().hex[:8]}", "type": "LOCATION", "order": 999},
        headers=auth_headers,
    )
    assert target.status_code == 201, target.text
    target_id = target.json()["id"]
    username = f"copier-{uuid.uuid4().hex[:8]}"
    created = await client.post(
        "/api/v1/auth/users",
        json={"username": username, "password": "Copier-pass-1234", "is_admin": False, "mqtt_enabled": False},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    from obs.api.auth import create_access_token

    copier = {"Authorization": f"Bearer {create_access_token(username)}"}
    copies: list[str] = []
    try:
        current = await client.get(f"/api/v1/authz/principals/user/{username}/grants", headers=auth_headers)
        assert current.status_code == 200, current.text
        granted = await client.put(
            f"/api/v1/authz/principals/user/{username}/grants",
            json={"grants": [{"node_type": "visu_page", "node_id": target_id, "role": "operator"}]},
            headers={**auth_headers, "If-Match": current.headers["etag"]},
        )
        assert granted.status_code == 200, granted.text

        reader_copy = await _copy(client, copier, page_id, target_id)
        copies.append(reader_copy["id"])
        stored = await client.get(f"/api/v1/visu/pages/{reader_copy['id']}", headers=auth_headers)
        assert stored.status_code == 200, stored.text
        assert "DUMMYKEY" not in stored.text
        assert stored.json()["widgets"][0]["config"]["url"] == METEO

        admin_copy = await _copy(client, auth_headers, page_id, target_id)
        copies.append(admin_copy["id"])
        stored = await client.get(f"/api/v1/visu/pages/{admin_copy['id']}", headers=auth_headers)
        assert stored.json()["widgets"][0]["config"]["openweathermap_url"] == OWM
    finally:
        for node_id in [*copies, target_id, page_id]:
            await client.delete(f"/api/v1/visu/nodes/{node_id}", headers=auth_headers)
        await client.delete(f"/api/v1/auth/users/{username}", headers=auth_headers)

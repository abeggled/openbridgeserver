"""Managed e-ink settings through the actual admin and firmware routes."""

import asyncio
import io
import uuid

import pytest

from obs.db.database import get_db
from obs.eink import SETTINGS_KEY

pytestmark = pytest.mark.integration
URL = "/api/v1/system/eink-displays"
DEVICE = {"ID": "02:11:22:33:44:55"}


@pytest.fixture
async def clean_displays(client, auth_headers):
    yield
    await get_db().execute_and_commit("DELETE FROM app_settings WHERE key = ?", (SETTINGS_KEY,))


async def create_page(client, headers, access):
    result = await client.post("/api/v1/visu/nodes", json={"name": uuid.uuid4().hex, "type": "PAGE", "access": access}, headers=headers)
    assert result.status_code == 201, result.text
    return result.json()["id"]


async def test_managed_device_create_update_render_and_delete(client, auth_headers, monkeypatch, clean_displays):
    image_module = pytest.importorskip("PIL.Image")
    weather_calls = []

    async def weather(url):
        weather_calls.append(url)
        return {"current": {"temp": 21, "weather": [{"description": "Klar"}]}}

    monkeypatch.setattr("obs.api.v1.weather.fetch_weather_data", weather)

    assert (await client.get(URL)).status_code == 401
    assert (await client.put(URL, json={})).status_code == 401
    page_id = await create_page(client, auth_headers, "readonly")
    created = await client.post("/api/v1/datapoints/", headers=auth_headers, json={"name": "E-Ink Temperatur", "data_type": "FLOAT", "unit": "°C"})
    assert created.status_code == 201, created.text
    value_id = created.json()["id"]
    assert (await client.post(f"/api/v1/datapoints/{value_id}/value", headers=auth_headers, json={"value": 22.5})).status_code == 204
    weather_url = "https://api.example.com/weather"
    widgets = [
        {"id": "value", "type": "ValueDisplay", "x": 0, "y": 0, "w": 6, "h": 3, "datapoint_id": value_id, "config": {"label": "Temperatur"}},
        {"id": "info", "type": "Info", "x": 6, "y": 0, "w": 6, "h": 3, "datapoint_id": value_id, "config": {"label": "Innen"}},
        {"id": "text", "type": "Text", "x": 0, "y": 3, "w": 6, "h": 3, "config": {"content": "## OBS Visu", "chrome_variant": "flat"}},
        {"id": "weather", "type": "Wetter", "x": 6, "y": 3, "w": 6, "h": 3, "config": {"url": weather_url}},
        {"id": "line", "type": "Chart", "x": 0, "y": 6, "w": 4, "h": 3, "datapoint_id": value_id, "config": {"time_range": "last_1h"}},
        {"id": "bars", "type": "Chart", "x": 4, "y": 6, "w": 4, "h": 3, "datapoint_id": value_id, "config": {"chart_type": "bar"}},
        {"id": "history", "type": "ValueDisplay", "x": 8, "y": 6, "w": 4, "h": 3, "datapoint_id": value_id, "config": {"mode": "history"}},
    ]
    saved_page = await client.put(f"/api/v1/visu/pages/{page_id}", headers=auth_headers, json={"widgets": widgets})
    assert saved_page.status_code == 204, saved_page.text
    device = {"mac": DEVICE["ID"], "name": "Flur", "page_id": page_id, "aspect_ratio": "4:3", "refresh_rate": 120}
    config = {"base_url": "http://obs.lan:8080", "dev_visu_url": "http://127.0.0.1:5174", "devices": [device]}
    saved = await client.put(URL, json=config, headers=auth_headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["devices"][0]["mac"] == "021122334455"
    assert "dev_visu_url" not in saved.json()
    assert (await client.get(URL, headers=auth_headers)).json() == saved.json()
    assert (await client.get("/api/setup/", headers={"ID": "02:11:22:33:44:66"})).status_code == 403
    setup = await client.get("/api/setup/", headers=DEVICE, follow_redirects=False)
    assert setup.status_code == 200, setup.text
    device_headers = {**DEVICE, "Access-Token": setup.json()["api_key"]}
    wrong_width = await client.get("/api/display", headers={**device_headers, "Width": "801"})
    assert wrong_width.status_code == 503
    for _ in range(30):
        display = await client.get("/api/display", headers=device_headers)
        assert display.status_code == 200, display.text
        if display.json()["status"] == 0:
            break
        await asyncio.sleep(0.01)
    assert display.json()["refresh_rate"] == 120
    image_url = display.json()["image_url"]
    assert image_url.startswith("http://obs.lan:8080/api/trmnl/image?device=")
    assert (await client.get(image_url.removeprefix("http://obs.lan:8080"))).status_code == 200
    assert (await client.get("/api/trmnl/image", headers=DEVICE)).status_code == 403
    image = await client.get("/api/trmnl/image", headers=device_headers)
    assert image.headers["content-type"] == "image/bmp"
    with image_module.open(io.BytesIO(image.content)) as rendered:
        assert rendered.size == (800, 480) and rendered.mode == "1"
        assert rendered.getextrema() == (0, 255)
        assert rendered.crop((80, 0, 400, 180)).getextrema() == (0, 255)
        assert rendered.crop((80, 180, 400, 380)).getextrema() == (0, 255)
        assert rendered.crop((0, 0, 79, 480)).getextrema() == (255, 255)
    assert weather_calls == [weather_url]
    assert (await client.get("/api/setup/", headers=DEVICE)).json()["image_url"] == display.json()["image_url"]
    # A new interval must not withdraw the image that was just announced.
    device["refresh_rate"] = 600
    assert (await client.put(URL, json=config, headers=auth_headers)).status_code == 200
    assert (await client.get(image_url.removeprefix("http://obs.lan:8080"))).content == image.content
    assert (await client.get("/api/display", headers=device_headers)).json()["refresh_rate"] == 600
    device["name"] = "Eingang"
    assert (await client.put(URL, json=config, headers=auth_headers)).json()["devices"][0]["name"] == "Eingang"
    config["devices"] = []
    assert (await client.put(URL, json=config, headers=auth_headers)).status_code == 200
    assert (await client.get("/api/display", headers=device_headers)).status_code == 403


async def test_an_outdated_save_does_not_discard_devices_of_another_tab(client, auth_headers, clean_displays):
    page_id = await create_page(client, auth_headers, "readonly")

    async def load():
        return (await client.get(URL, headers=auth_headers)).json()

    # The revision also covers the first save, before any settings exist.
    first, second = await load(), await load()
    first.update(base_url="http://obs.lan:8080", devices=[{"mac": DEVICE["ID"], "name": "Flur", "page_id": page_id}])
    saved = await client.put(URL, json=first, headers=auth_headers)
    assert saved.status_code == 200, saved.text
    assert (await client.put(URL, json=second, headers=auth_headers)).status_code == 409
    assert await load() == saved.json()
    stored = await get_db().fetchone("SELECT value FROM app_settings WHERE key = ?", (SETTINGS_KEY,))
    assert "revision" not in stored["value"]

    # The revision in the response is good for the next save from the same tab.
    following = saved.json()
    following["devices"][0]["name"] = "Eingang"
    renamed = await client.put(URL, json=following, headers=auth_headers)
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["revision"] != saved.json()["revision"]
    assert (await client.put(URL, json=following, headers=auth_headers)).status_code == 409


async def test_managed_device_rejects_private_pages(client, auth_headers, clean_displays):
    page_id = await create_page(client, auth_headers, "user")
    invalid = {"base_url": "http://obs.lan:8080", "devices": [{"mac": DEVICE["ID"], "name": "Flur", "page_id": page_id}]}
    assert (await client.put(URL, json=invalid, headers=auth_headers)).status_code == 422


async def test_missing_or_removed_page_does_not_expose_a_screen(client, auth_headers, clean_displays):
    page_id = await create_page(client, auth_headers, "public")
    device = {"mac": DEVICE["ID"], "name": "Flur", "page_id": page_id}
    config = {"base_url": "http://obs.lan:8080", "devices": [device]}
    assert (await client.put(URL, json=config, headers=auth_headers)).status_code == 200
    assert (await client.delete(f"/api/v1/visu/nodes/{page_id}", headers=auth_headers)).status_code == 204
    assert (await client.get("/api/setup", headers=DEVICE)).status_code == 403
    assert (await client.put(URL, json=config, headers=auth_headers)).status_code == 422
    assert (await client.get("/api/trmnl/image", headers=DEVICE)).status_code == 403


async def test_display_shows_a_notice_until_the_page_can_be_rendered(client, auth_headers, monkeypatch, clean_displays):
    image_module = pytest.importorskip("PIL.Image")

    def broken(*_args):
        raise RuntimeError("broken page")

    page_id = await create_page(client, auth_headers, "public")
    config = {"base_url": "http://obs.lan:8080", "devices": [{"mac": DEVICE["ID"], "name": "Flur", "page_id": page_id}]}
    assert (await client.put(URL, json=config, headers=auth_headers)).status_code == 200
    with monkeypatch.context() as patch:
        patch.setattr("obs.eink_render.draw_page", broken)
        setup = await client.get("/api/setup", headers=DEVICE)
        assert setup.json()["image_url"] == ""
        device_headers = {**DEVICE, "Access-Token": setup.json()["api_key"]}
        # Nothing has been announced to the device yet.
        assert (await client.get("/api/trmnl/image", headers=device_headers)).status_code == 503
        display = await client.get("/api/display", headers=device_headers)
    # Status 202 would make the firmware show its registration screen.
    assert display.status_code == 200 and display.json()["status"] == 0
    assert display.json()["refresh_rate"] == 300
    image = await client.get("/api/trmnl/image", headers=device_headers)
    assert image.status_code == 200 and image.headers["content-type"] == "image/bmp"
    with image_module.open(io.BytesIO(image.content)) as notice:
        assert notice.size == (800, 480) and notice.getextrema() == (0, 255)


async def test_nothing_is_served_before_displays_are_saved(client, auth_headers, clean_displays):
    empty = (await client.get(URL, headers=auth_headers)).json()
    assert empty.pop("revision")
    assert empty == {"base_url": None, "devices": []}
    for path in ("/api/setup", "/api/display", "/api/trmnl/image"):
        assert (await client.get(path, headers=DEVICE)).status_code == 404


async def test_import_validates_and_restores_eink_settings(client, auth_headers, clean_displays):
    from json import dumps

    document = {
        "obs_version": "test",
        "exported_at": "2026-12-30T00:00:00+00:00",
        "datapoints": [],
        "bindings": [],
        "app_settings": [{"key": SETTINGS_KEY, "value": "invalid"}],
    }
    result = await client.post("/api/v1/config/import", headers=auth_headers, json=document)
    assert result.status_code == 200
    assert any(SETTINGS_KEY in error for error in result.json()["errors"])
    settings = {"base_url": "http://obs.lan:8080", "devices": []}
    document["app_settings"][0]["value"] = dumps(settings)
    result = await client.post("/api/v1/config/import", headers=auth_headers, json=document)
    assert result.status_code == 200 and result.json()["errors"] == []
    imported = (await client.get(URL, headers=auth_headers)).json()
    assert {key: imported[key] for key in settings} == settings
